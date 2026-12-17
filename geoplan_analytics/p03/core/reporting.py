# -*- coding: utf-8 -*-
import html, json, math, os
from collections import Counter
import numpy as np
from .constants import LC, LC_PALETTE, NEW_BUILT, NEW_BUILT_PALETTE, TRANS_GROUP, TRANS_PALETTE, EVIDENCE, AUTHOR, TOOL_NAME, TOOL_VERSION
from ..utils.io_utils import atomic_text, write_csv, utc_now


def raster_counts(path,valid_values=None):
    from osgeo import gdal
    ds=gdal.Open(path); b=ds.GetRasterBand(1); counts=Counter(); bx,by=b.GetBlockSize(); bx=max(128,bx); by=max(128,by)
    for y in range(0,ds.RasterYSize,by):
        h=min(by,ds.RasterYSize-y)
        for x in range(0,ds.RasterXSize,bx):
            w=min(bx,ds.RasterXSize-x); a=b.ReadAsArray(x,y,w,h); u,n=np.unique(a,return_counts=True)
            for k,v in zip(u,n):
                kk=int(k)
                if valid_values is None or kk in valid_values: counts[kk]+=int(v)
    px=abs(ds.GetGeoTransform()[1]*ds.GetGeoTransform()[5]); ds=None
    return counts,px


def summarize_classes(base_lc,target_lc):
    bc,px=raster_counts(base_lc,set(range(1,9))); tc,_=raster_counts(target_lc,set(range(1,9)))
    rows=[]
    for k in range(1,9): rows.append({'class_id':k,'class_name':LC[k],'base_ha':bc.get(k,0)*px/10000.0,'target_ha':tc.get(k,0)*px/10000.0,'delta_ha':(tc.get(k,0)-bc.get(k,0))*px/10000.0})
    return rows,bc,tc,px


def summarize_transitions(trans_path):
    c,px=raster_counts(trans_path)
    rows=[]
    for code,n in sorted(c.items()):
        if code<=0: continue
        b=code//100; t=code%100; rows.append({'transition_code':code,'base_class':LC.get(b,'UNKNOWN'),'target_class':LC.get(t,'UNKNOWN'),'pixel_n':n,'area_ha':n*px/10000.0})
    return rows


def summary_metrics(base,target,change,patch_rows,comparability,run_id):
    class_rows,bc,tc,px=summarize_classes(base['LAND_COVER'],target['LAND_COVER'])
    tr=summarize_transitions(change['TRANSITION_CODE']); valid=sum(r['pixel_n'] for r in tr); stable=sum(r['pixel_n'] for r in tr if r['base_class']==r['target_class']); change_n=valid-stable
    nb_counts,_=raster_counts(change['NEW_BUILT_EVIDENCE'])
    analytic=[r for r in patch_rows if r['new_class'] in (1,2) and not r['small']]
    exp=Counter(); dire=Counter()
    for r in analytic: exp[r['exp_type']]+=r['area_ha']; dire[r['direction']]+=r['area_ha']
    built_base_n=sum(r['pixel_n'] for r in tr if int(r['transition_code'])//100==2)
    built_target_n=sum(r['pixel_n'] for r in tr if int(r['transition_code'])%100==2)
    raw_new_n=sum(r['pixel_n'] for r in tr if int(r['transition_code'])%100==2 and int(r['transition_code'])//100!=2)
    loss_n=sum(r['pixel_n'] for r in tr if int(r['transition_code'])//100==2 and int(r['transition_code'])%100!=2)
    built_base=built_base_n*px/10000.0; built_target=built_target_n*px/10000.0; raw_new=raw_new_n*px/10000.0; analytic_new=sum(r['area_ha'] for r in analytic); loss=loss_n*px/10000.0
    return {
      'run_id':run_id,'valid_area_ha':valid*px/10000.0,'stable_area_ha':stable*px/10000.0,'change_area_ha':change_n*px/10000.0,
      'built_base_ha':built_base,'built_target_ha':built_target,'raw_new_built_ha':raw_new,'analytic_new_built_ha':analytic_new,'built_loss_ha':loss,'net_built_change_ha':built_target-built_base,
      'infill_ha':exp.get('INFILLING',0.0),'edge_ha':exp.get('EDGE_EXPANSION',0.0),'outlying_ha':exp.get('OUTLYING',0.0),'dominant_expansion_type':exp.most_common(1)[0][0] if exp else '',
      'dominant_direction':dire.most_common(1)[0][0] if dire else '', 'review_patch_count':sum(1 for r in patch_rows if r['review']),
      'comparability_grade':comparability['grade'],'month_match_ratio':comparability['month_match_ratio'],'aoi_overlap_ratio':comparability['aoi_overlap_ratio'],
      'ub1_pixels':nb_counts.get(1,0),'ub2_pixels':nb_counts.get(2,0),'ub3_pixels':nb_counts.get(3,0),'ub4_pixels':nb_counts.get(4,0)
    },class_rows,tr


def bar_svg(path,title,rows,label_key,value_key,unit=' ha',max_rows=12):
    rows=list(rows or [])[:max_rows]; width=1000; left=300; top=80; rh=38; height=max(260,top+rh*len(rows)+70); maxv=max([float(r.get(value_key) or 0) for r in rows] or [1]); plot=width-left-130; parts=[f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}"><rect width="100%" height="100%" fill="white"/><text x="35" y="40" font-family="Arial" font-size="23" font-weight="700">{html.escape(title)}</text>']
    for i,r in enumerate(rows):
        y=top+i*rh; val=float(r.get(value_key) or 0); bw=plot*val/maxv if maxv else 0; lab=str(r.get(label_key,'')); parts.append(f'<text x="35" y="{y+21}" font-family="Arial" font-size="14">{html.escape(lab[:38])}</text><rect x="{left}" y="{y+4}" width="{bw:.1f}" height="22" fill="#547a9a"/><text x="{left+bw+8:.1f}" y="{y+21}" font-family="Arial" font-size="13">{val:.2f}{html.escape(unit)}</text>')
    parts.append('</svg>'); atomic_text(path,''.join(parts)); return path


class MapWriter:
    def categorical(self,path,out,title,palette,labels):
        from osgeo import gdal
        from qgis.PyQt.QtCore import QRect
        from qgis.PyQt.QtGui import QColor,QFont,QImage,QPainter,QPen,QBrush
        ds=gdal.Open(path); maxw,maxh=1050,700; ratio=ds.RasterXSize/max(1,ds.RasterYSize); dw=maxw; dh=min(maxh,max(1,int(dw/max(ratio,0.01)))); arr=ds.GetRasterBand(1).ReadAsArray(buf_xsize=dw,buf_ysize=dh)
        canvas=QImage(1450,950,QImage.Format_RGB32); canvas.fill(QColor('white')); p=QPainter(canvas); p.setFont(QFont('Times New Roman',17,QFont.Bold)); p.drawText(45,40,title); img=QImage(dw,dh,QImage.Format_RGB32)
        for y in range(dh):
            for x in range(dw): img.setPixelColor(x,y,QColor(palette.get(int(arr[y,x]),'#eeeeee')))
        mx,my=45,75; p.drawImage(QRect(mx,my,dw,dh),img); p.setPen(QPen(QColor('#333333'),1)); p.drawRect(mx,my,dw,dh); lx=min(1180,mx+dw+30); p.setFont(QFont('Times New Roman',10))
        for i,(v,lab) in enumerate(labels.items()): yy=100+i*24; p.fillRect(lx,yy-14,18,18,QBrush(QColor(palette.get(int(v),'#eeeeee')))); p.drawRect(lx,yy-14,18,18); p.drawText(lx+27,yy,str(lab)[:34])
        gt=ds.GetGeoTransform(); p.drawText(45,920,f'Pixel: {abs(gt[1]):.1f} m | Author: {AUTHOR}'); p.end(); os.makedirs(os.path.dirname(out),exist_ok=True); canvas.save(out,'PNG'); ds=None; return out
    def continuous(self,path,out,title,vmin=-0.5,vmax=0.5):
        from osgeo import gdal
        from qgis.PyQt.QtCore import QRect
        from qgis.PyQt.QtGui import QColor,QFont,QImage,QPainter,QPen
        ds=gdal.Open(path); maxw,maxh=1100,700; ratio=ds.RasterXSize/max(1,ds.RasterYSize); dw=maxw; dh=min(maxh,max(1,int(dw/max(ratio,0.01)))); b=ds.GetRasterBand(1); nd=b.GetNoDataValue(); arr=b.ReadAsArray(buf_xsize=dw,buf_ysize=dh).astype(np.float32); canvas=QImage(1400,930,QImage.Format_RGB32); canvas.fill(QColor('white')); p=QPainter(canvas); p.setFont(QFont('Times New Roman',17,QFont.Bold)); p.drawText(45,40,title); img=QImage(dw,dh,QImage.Format_RGB32)
        for y in range(dh):
            for x in range(dw):
                v=float(arr[y,x]); invalid=(not math.isfinite(v)) or (nd is not None and v==nd)
                if invalid: c=QColor('#eeeeee')
                else:
                    q=max(0,min(1,(v-vmin)/(vmax-vmin))); r=int(255*q); bl=int(255*(1-q)); g=int(245*(1-abs(q-0.5)*2)); c=QColor(r,g,bl)
                img.setPixelColor(x,y,c)
        p.drawImage(QRect(45,75,dw,dh),img); p.setPen(QPen(QColor('#333333'),1)); p.drawRect(45,75,dw,dh); p.setFont(QFont('Times New Roman',10)); p.drawText(45,900,f'Range shown: {vmin:.2f} to {vmax:.2f} | Author: {AUTHOR}'); p.end(); os.makedirs(os.path.dirname(out),exist_ok=True); canvas.save(out,'PNG'); ds=None; return out


def html_table(rows,limit=80):
    rows=list(rows or [])[:limit]
    if not rows: return '<p>No records.</p>'
    fields=list(rows[0].keys()); return '<div class="scroll"><table><tr>'+''.join(f'<th>{html.escape(str(f))}</th>' for f in fields)+'</tr>'+''.join('<tr>'+''.join(f'<td>{html.escape(str(r.get(f,"")))}</td>' for f in fields)+'</tr>' for r in rows)+'</table></div>'


def write_html(path,summary,class_rows,transition_rows,patch_summary,qa_rows,review_rows,maps,charts,base_pkg,target_pkg,comparability,config_hash):
    def rel(p): return os.path.relpath(p,os.path.dirname(path)).replace('\\','/')
    def gallery(ps):
        return ''.join(f'<figure><img src="{html.escape(rel(p))}"><figcaption>{html.escape(os.path.basename(p))}</figcaption></figure>' for p in ps if p and os.path.exists(p))
    css='body{font-family:Segoe UI,Arial,sans-serif;background:#f3f5f7;color:#1f2937;margin:0}.wrap{max-width:1250px;margin:auto;padding:28px}.card{background:#fff;border-radius:12px;padding:18px;margin:14px 0;box-shadow:0 1px 5px #ccd}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px}.metric{background:#eef3f7;padding:12px;border-radius:8px}.metric b{display:block;font-size:20px}.gallery{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:12px}.gallery img{max-width:100%}table{border-collapse:collapse;width:100%;font-size:12px}th,td{padding:6px;border-bottom:1px solid #ddd;text-align:left}.scroll{overflow:auto;max-height:520px}.note{border-left:5px solid #64748b;background:#f8fafc;padding:12px}'
    metrics=['valid_area_ha','change_area_ha','built_base_ha','built_target_ha','raw_new_built_ha','analytic_new_built_ha','built_loss_ha','net_built_change_ha','infill_ha','edge_ha','outlying_ha','review_patch_count']; mh=''.join(f'<div class="metric"><span>{k.replace("_"," ").title()}</span><b>{summary.get(k,"")}</b></div>' for k in metrics)
    source_rows=[{'period':'BASE','year':base_pkg.year,'sensor':base_pkg.sensor,'resolution_m':base_pkg.scale,'crs':base_pkg.crs,'composite':base_pkg.method,'months':','.join(map(str,base_pkg.months)),'run_id':base_pkg.run_id},{'period':'TARGET','year':target_pkg.year,'sensor':target_pkg.sensor,'resolution_m':target_pkg.scale,'crs':target_pkg.crs,'composite':target_pkg.method,'months':','.join(map(str,target_pkg.months)),'run_id':target_pkg.run_id}]
    txt=f'''<!doctype html><html><head><meta charset="utf-8"><title>P03 Report</title><style>{css}</style></head><body><div class="wrap"><h1>{TOOL_NAME}</h1><p>{html.escape(base_pkg.project)} | {base_pkg.year} → {target_pkg.year}</p><div class="card"><h2>1. Executive Summary</h2><div class="grid">{mh}</div><p><b>Comparability:</b> {comparability['grade']} | AOI overlap {comparability['aoi_overlap_ratio']*100:.2f}% | month match {comparability['month_match_ratio']*100:.1f}%</p></div><div class="card"><h2>2. Source Audit</h2>{html_table(source_rows)}<div class="note">P03 does not download imagery. Both periods are read-only outputs from P01.</div></div><div class="card"><h2>3. Method</h2><p>Six harmonized bands (blue, green, red, NIR, SWIR1, SWIR2) are converted to NDVI, NDBI, MNDWI, SAVI, NDMI and BSI. Transparent harmonized spectral land-cover rules produce eight planning-support classes plus NoData. Change confidence combines spectral class confidence, P01 observation support and source comparability. NDMI is retained for interpretation but is not counted as independent built-up evidence because, with the same NIR/SWIR1 bands, it is the sign inverse of NDBI.</p><div class="note">Spectral land-cover class ≠ legal land use. Agricultural/herbaceous is a candidate spectral class, not ground truth for protected agricultural land or rice paddies. Detected change ≠ spatial violation.</div></div><div class="card"><h2>4. Land-Cover Base vs Target</h2>{html_table(class_rows)}</div><div class="card"><h2>5. Transition Matrix Detail</h2>{html_table(transition_rows,100)}</div><div class="card"><h2>6. New Built-up Evidence</h2>{html_table(patch_summary.get('source',[]))}</div><div class="card"><h2>7. Expansion Morphology</h2>{html_table(patch_summary.get('type',[]))}</div><div class="card"><h2>8. Direction</h2>{html_table(patch_summary.get('direction',[]))}</div><div class="card"><h2>9. QA / Review</h2>{html_table(qa_rows)}{html_table(review_rows,100)}</div><div class="card"><h2>10. Maps</h2><div class="gallery">{gallery(maps)}</div></div><div class="card"><h2>11. Charts</h2><div class="gallery">{gallery(charts)}</div></div><div class="card"><h2>12. Reproducibility</h2><p>Plugin {TOOL_VERSION}<br>Config hash: {html.escape(config_hash)}<br>Generated: {utc_now()}<br>Author: {AUTHOR}</p></div></div></body></html>'''
    atomic_text(path,txt); return path
