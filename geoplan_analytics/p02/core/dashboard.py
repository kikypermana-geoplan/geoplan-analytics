# -*- coding: utf-8 -*-
import html, os

class DashboardManager:
    def __init__(self, workspace, config): self.w=workspace; self.config=config
    @staticmethod
    def _v(x): return '' if x is None else str(x)
    @staticmethod
    def _table(headers, rows, limit=300):
        h='<table><thead><tr>'+''.join(f'<th>{html.escape(str(x))}</th>' for x in headers)+'</tr></thead><tbody>'
        for row in rows[:limit]: h+='<tr>'+''.join(f'<td>{html.escape(DashboardManager._v(x))}</td>' for x in row)+'</tr>'
        h+='</tbody></table>'
        if len(rows)>limit: h+=f'<p class="note">Showing {limit} of {len(rows)} rows. See the CSV for the complete data.</p>'
        return h
    def write(self, summary, grid_results, zone_results, gradient_results, comparisons, source_rows=None):
        css='''body{font-family:Arial,sans-serif;margin:24px;color:#202124}h1,h2{color:#183153} .cards{display:flex;flex-wrap:wrap;gap:10px}.card{border:1px solid #ccd3da;border-radius:8px;padding:10px 14px;min-width:150px}.k{font-size:12px;color:#667}.v{font-size:20px;font-weight:700}table{border-collapse:collapse;width:100%;margin:10px 0 24px 0;font-size:12px}th,td{border:1px solid #d9dfe5;padding:6px;text-align:left}th{background:#eef3f7;position:sticky;top:0}.warn{background:#fff4d6;border-left:4px solid #d28b00;padding:12px}.note{font-size:12px;color:#667}.ok{color:#176b2c}.bad{color:#a12622}'''
        cards=[('Run status',summary.get('run_status')),('P02 Run',summary.get('p02_run_id')),('Source mode',getattr(self.config,'source_mode','P01_RUN_FOLDER')),('Source run',summary.get('p01_run_id')),('Sensor',self.config.sensor),('Resolution',f'{self.config.resolution_m:g} m'),('Years',', '.join(map(str,self.config.selected_years))),('Grid jobs',summary.get('completed_grid_year_jobs')),('Failed',summary.get('failed_jobs'))]
        body=f'<h1>PWK-GEE Regional &amp; Urban Spatial Analytics</h1><p><b>Version:</b> 1.0.0-RC2</p><div class="cards">'+''.join(f'<div class="card"><div class="k">{html.escape(str(k))}</div><div class="v">{html.escape(self._v(v))}</div></div>' for k,v in cards)+'</div>'
        body+='<div class="warn"><b>Interpretation note.</b> Spectral indicators measure surface conditions from imagery and do not automatically establish land-use classification, zoning status, or normative planning judgments.</div>'
        if getattr(self.config,'observation_support_mode','TRUE_OBSERVATION_COUNT')=='BINARY_VALIDITY_PROXY':
            body+='<div class="warn"><b>Observation support.</b> The support raster is a binary validity proxy (0/1), not an acquisition or observation count. Support statistics indicate only the availability of raster evidence.</div>'
        body+='<h2>1. Source integrity and grid results</h2>'
        grows=[]
        for r in grid_results:
            vals=[r.source.grid_id,r.source.year,r.source.source_status,r.analysis_status]
            for idx in ('NDVI','NDBI','MNDWI','SAVI'):
                st=r.index_stats.get(idx); vals.append('' if not st else round(st.median,6) if st.median is not None else '')
            vals += ['' if not r.observation_stats else r.observation_stats.median,';'.join(r.review_codes)]
            grows.append(vals)
        body+=self._table(['Grid','Year','Source status','Analysis status','NDVI median','NDBI median','MNDWI median','SAVI median','Obs/support median','Review'],grows)
        if zone_results:
            body+='<h2>2. Zonal analysis</h2>'; rows=[]
            for r in zone_results:
                rows.append([r.zone_id,r.zone_name,r.year,round(r.common_valid_pct,3)]+[round(r.index_stats[i].median,6) if i in r.index_stats and r.index_stats[i].median is not None else '' for i in ('NDVI','NDBI','MNDWI','SAVI')]+[r.status,';'.join(r.review_codes)])
            body+=self._table(['Zone ID','Name','Year','Valid %','NDVI med','NDBI med','MNDWI med','SAVI med','Status','Review'],rows)
        if gradient_results:
            body+='<h2>3. Urban–regional gradient</h2>'; rows=[]
            for r in gradient_results:
                rows.append([r.gradient_id,r.gradient_type,r.distance_from_m,r.distance_to_m,r.year,round(r.common_valid_pct,3)]+[round(r.index_stats[i].median,6) if i in r.index_stats and r.index_stats[i].median is not None else '' for i in ('NDVI','NDBI','MNDWI','SAVI')]+[r.status])
            body+=self._table(['ID','Type','From m','To m','Year','Valid %','NDVI med','NDBI med','MNDWI med','SAVI med','Status'],rows)
        if comparisons:
            body+='<h2>4. Interannual comparison</h2>'; rows=[]
            for c in comparisons:
                rows.append([c.entity_type,c.entity_id,c.index_name,c.from_year,c.to_year,c.comparability_status,';'.join(c.comparability_codes),c.median_from,c.median_to,c.median_difference])
            body+=self._table(['Entity','ID','Index','From','To','Comparability','Codes','Median from','Median to','Difference'],rows)
        body+='<h2>5. Konfigurasi analitis</h2>'
        cfg=[('Source mode',getattr(self.config,'source_mode','P01_RUN_FOLDER')),('Source config hash',self.config.p01_config_hash),('Observation support mode',getattr(self.config,'observation_support_mode','TRUE_OBSERVATION_COUNT')),('Validity mode',self.config.validity_mode),('SAVI L',self.config.savi_l),('Zone pixel rule',self.config.zone_pixel_rule),('Indices',', '.join(self.config.selected_indices()))]
        body+=self._table(['Parameter','Value'],cfg,100)
        body+='<h2>6. Rumus</h2><ul><li>NDVI = (NIR − RED)/(NIR + RED)</li><li>NDBI = (SWIR1 − NIR)/(SWIR1 + NIR)</li><li>MNDWI = (GREEN − SWIR1)/(GREEN + SWIR1)</li><li>SAVI = (1 + L)(NIR − RED)/(NIR + RED + L)</li></ul>'
        page=f'<!doctype html><html><head><meta charset="utf-8"><title>PWK-GEE P02 Dashboard</title><style>{css}</style></head><body>{body}</body></html>'
        os.makedirs(os.path.dirname(self.w.dashboard),exist_ok=True)
        with open(self.w.dashboard,'w',encoding='utf-8') as f:f.write(page)
        return self.w.dashboard
