# -*- coding: utf-8 -*-
from .constants import COMPARABLE, COMPARABLE_CAUTION, NOT_COMPARABLE, NOT_ASSESSED
from .models import ComparisonResult

class ComparisonEngine:
    def __init__(self, config): self.config=config

    def _compare_pair(self, entity_type, entity_id, idx, a, b, from_year, to_year, source_a=None, source_b=None):
        if a is None or b is None:
            return ComparisonResult(entity_type,entity_id,idx,from_year,to_year,NOT_ASSESSED,[],None,None,None,None,None,None)
        codes=[]; status=COMPARABLE
        # Within one P02 run these are normally fixed, but keep explicit guards.
        if self.config.resolution_m <= 0: codes.append('RESOLUTION_CHANGED'); status=NOT_COMPARABLE
        if source_a is not None and source_b is not None:
            ra=set(source_a.review_codes); rb=set(source_b.review_codes)
            if 'SOURCE_LOW_VALID_COVERAGE' in ra or 'SOURCE_LOW_VALID_COVERAGE' in rb or 'INDEX_LOW_VALID_COVERAGE' in ra or 'INDEX_LOW_VALID_COVERAGE' in rb:
                codes.append('SOURCE_LOW_VALID_COVERAGE'); status=COMPARABLE_CAUTION
            if 'TEMPORAL_CONCENTRATION' in ra or 'TEMPORAL_CONCENTRATION' in rb:
                codes.append('TEMPORAL_CONCENTRATION'); status=COMPARABLE_CAUTION
            if 'INCOMPLETE_CALENDAR_YEAR' in ra or 'INCOMPLETE_CALENDAR_YEAR' in rb or 'INCOMPLETE_YEAR' in ra or 'INCOMPLETE_YEAR' in rb:
                codes.append('INCOMPLETE_YEAR'); status=COMPARABLE_CAUTION
            oa=getattr(source_a,'observation_stats',None); ob=getattr(source_b,'observation_stats',None)
            if oa and ob and oa.median is not None and ob.median is not None and abs(float(oa.median)-float(ob.median))>=2:
                codes.append('EVIDENCE_SUPPORT_CHANGED');
                if status!=NOT_COMPARABLE: status=COMPARABLE_CAUTION
        md=None if status==NOT_COMPARABLE else (None if a.mean is None or b.mean is None else float(b.mean)-float(a.mean))
        med=None if status==NOT_COMPARABLE else (None if a.median is None or b.median is None else float(b.median)-float(a.median))
        return ComparisonResult(entity_type,entity_id,idx,from_year,to_year,status,list(dict.fromkeys(codes)),a.mean,b.mean,md,a.median,b.median,med)

    def compare(self, selected_years, grid_results, zone_results, gradient_results):
        if len(selected_years)<2: return []
        y0=min(selected_years); y1=max(selected_years); out=[]
        gm={(r.source.grid_id,r.source.year):r for r in grid_results}
        ids=sorted({r.source.grid_id for r in grid_results})
        for gid in ids:
            a=gm.get((gid,y0)); b=gm.get((gid,y1))
            for idx in self.config.selected_indices():
                out.append(self._compare_pair('GRID',gid,idx,a.index_stats.get(idx) if a else None,b.index_stats.get(idx) if b else None,y0,y1,a,b))
        zm={(r.zone_id,r.year):r for r in zone_results}; zids=sorted({r.zone_id for r in zone_results})
        for zid in zids:
            a=zm.get((zid,y0)); b=zm.get((zid,y1))
            for idx in self.config.selected_indices(): out.append(self._compare_pair('ZONE',zid,idx,a.index_stats.get(idx) if a else None,b.index_stats.get(idx) if b else None,y0,y1,a,b))
        rm={(r.gradient_id,r.year):r for r in gradient_results}; rids=sorted({r.gradient_id for r in gradient_results})
        for rid in rids:
            a=rm.get((rid,y0)); b=rm.get((rid,y1))
            for idx in self.config.selected_indices(): out.append(self._compare_pair('GRADIENT',rid,idx,a.index_stats.get(idx) if a else None,b.index_stats.get(idx) if b else None,y0,y1,a,b))
        return out
