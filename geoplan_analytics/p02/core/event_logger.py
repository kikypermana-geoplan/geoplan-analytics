# -*- coding: utf-8 -*-
import csv, os
from ..utils.io_utils import utc_now_iso, ensure_dir

class EventLogger:
    FIELDS=('timestamp_utc','p02_run_id','year','grid_id','zone_id','index_name','stage','severity','event_code','message')
    def __init__(self, workspace, run_id, feedback=None):
        self.workspace=workspace; self.run_id=run_id; self.feedback=feedback
        ensure_dir(os.path.dirname(workspace.event_log))
        if not os.path.exists(workspace.event_log):
            with open(workspace.event_log,'w',encoding='utf-8-sig',newline='') as f: csv.DictWriter(f,fieldnames=self.FIELDS).writeheader()
    def _write(self,severity,stage,code,message,year='',grid_id='',zone_id='',index_name=''):
        row={'timestamp_utc':utc_now_iso(),'p02_run_id':self.run_id,'year':year,'grid_id':grid_id,'zone_id':zone_id,'index_name':index_name,'stage':stage,'severity':severity,'event_code':code,'message':str(message).replace('\n',' ')[:4000]}
        with open(self.workspace.event_log,'a',encoding='utf-8-sig',newline='') as f: csv.DictWriter(f,fieldnames=self.FIELDS).writerow(row)
        with open(self.workspace.processing_log,'a',encoding='utf-8') as f: f.write(f"[{row['timestamp_utc']}] [{severity}] [{stage}] [{grid_id or zone_id or '-'}] {code}: {row['message']}\n")
        if self.feedback:
            if severity=='ERROR': self.feedback.reportError(row['message'],fatalError=False)
            elif severity=='WARNING': self.feedback.pushWarning(row['message'])
            else: self.feedback.pushInfo(row['message'])
    def info(self,stage,code,message,**kw): self._write('INFO',stage,code,message,**kw)
    def warning(self,stage,code,message,**kw): self._write('WARNING',stage,code,message,**kw)
    def error(self,stage,code,message,**kw): self._write('ERROR',stage,code,message,**kw)
