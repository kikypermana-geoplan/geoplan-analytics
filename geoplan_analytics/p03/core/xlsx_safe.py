# -*- coding: utf-8 -*-
import gc, json, math, os, re, zipfile
from html import escape as xml_escape
from ..utils.io_utils import atomic_replace_retry, ensure_dir

def _xml(value):
    text='' if value is None else str(value)
    text=''.join(ch for ch in text if ch in '\t\n\r' or ord(ch)>=32)
    return xml_escape(text, quote=False).replace(chr(34), "&quot;")

def _col(n):
    out=''; n=int(n)
    while n>0:
        n,rem=divmod(n-1,26); out=chr(65+rem)+out
    return out or 'A'

def _cell(row,col,value,style=0):
    ref=f'{_col(col)}{row}'; s=f' s="{int(style)}"' if style else ''
    if value is None: return f'<c r="{ref}"{s}/>'
    if isinstance(value,bool): return f'<c r="{ref}" t="b"{s}><v>{1 if value else 0}</v></c>'
    if isinstance(value,(int,float)) and not isinstance(value,bool):
        try:
            fv=float(value)
            if math.isfinite(fv): return f'<c r="{ref}"{s}><v>{int(value) if isinstance(value,int) else repr(fv)}</v></c>'
        except Exception:
            value=str(value)
    if isinstance(value,(dict,list,tuple)): value=json.dumps(value,ensure_ascii=False,default=str)
    return f'<c r="{ref}" t="inlineStr"{s}><is><t xml:space="preserve">{_xml(value)}</t></is></c>'

def write_xlsx(path,sheets):
    ensure_dir(os.path.dirname(path)); tmp=path+'.partial.xlsx'
    if os.path.exists(tmp): os.remove(tmp)
    normalized=[]; used=set()
    for raw_name,raw_rows in (sheets or {}).items():
        name=re.sub(r'[\\/*?:\[\]]','_',str(raw_name or 'Sheet'))[:31] or 'Sheet'; base=name; i=2
        while name.lower() in used:
            suffix=f'_{i}'; name=base[:31-len(suffix)]+suffix; i+=1
        used.add(name.lower()); normalized.append((name,list(raw_rows or [])))
    if not normalized: normalized=[('README',[{'message':'No records'}])]
    main='http://schemas.openxmlformats.org/spreadsheetml/2006/main'; rel='http://schemas.openxmlformats.org/officeDocument/2006/relationships'; pkg='http://schemas.openxmlformats.org/package/2006/relationships'
    overrides=['<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>','<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>']
    for i in range(1,len(normalized)+1): overrides.append(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>')
    content='<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'+''.join(overrides)+'</Types>'
    rootrels=f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{pkg}"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>'
    ws=[]; wr=[]
    for i,(name,_) in enumerate(normalized,1):
        ws.append(f'<sheet name="{_xml(name)}" sheetId="{i}" r:id="rId{i}"/>'); wr.append(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>')
    wr.append(f'<Relationship Id="rId{len(normalized)+1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>')
    workbook=f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="{main}" xmlns:r="{rel}"><sheets>{"".join(ws)}</sheets></workbook>'
    workbookrels=f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{pkg}">{"".join(wr)}</Relationships>'
    styles=f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><styleSheet xmlns="{main}"><fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts><fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FFD9EAF7"/><bgColor indexed="64"/></patternFill></fill></fills><borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="0" fontId="1" fillId="1" borderId="0" xfId="0" applyFont="1" applyFill="1"/></cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>'
    with zipfile.ZipFile(tmp,'w',compression=zipfile.ZIP_DEFLATED,allowZip64=True) as zf:
        zf.writestr('[Content_Types].xml',content); zf.writestr('_rels/.rels',rootrels); zf.writestr('xl/workbook.xml',workbook); zf.writestr('xl/_rels/workbook.xml.rels',workbookrels); zf.writestr('xl/styles.xml',styles)
        for idx,(sheet_name,rows) in enumerate(normalized,1):
            if not rows: rows=[{'message':'No records'}]
            fields=[]; seen=set()
            for r in rows:
                record=r if isinstance(r,dict) else {'value':r}
                for k in record.keys():
                    if str(k).startswith('_') or k in seen: continue
                    fields.append(k); seen.add(k)
            if not fields: fields=['message']; rows=[{'message':'No records'}]
            with zf.open(f'xl/worksheets/sheet{idx}.xml','w') as xf:
                def w(txt): xf.write(txt.encode('utf-8'))
                w(f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="{main}"><sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews><cols>')
                for ci,field in enumerate(fields,1): w(f'<col min="{ci}" max="{ci}" width="{min(45,max(12,len(str(field))+2))}" customWidth="1"/>')
                w('</cols><sheetData><row r="1">')
                for ci,field in enumerate(fields,1): w(_cell(1,ci,field,1))
                w('</row>')
                for ri,record in enumerate(rows,2):
                    if not isinstance(record,dict): record={'value':record}
                    w(f'<row r="{ri}">')
                    for ci,field in enumerate(fields,1): w(_cell(ri,ci,record.get(field),0))
                    w('</row>')
                w(f'</sheetData><autoFilter ref="A1:{_col(len(fields))}{len(rows)+1}"/></worksheet>')
    gc.collect(); atomic_replace_retry(tmp,path); return path
