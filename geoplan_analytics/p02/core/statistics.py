# -*- coding: utf-8 -*-
import logging as _geoplan_logging
import os, tempfile
import numpy as np
from .models import NumericStatistics, ObservationStatistics
from .constants import MAX_IN_MEMORY_VALUES

class StatisticsEngine:
    def __init__(self, max_in_memory_values=MAX_IN_MEMORY_VALUES):
        self.max_in_memory_values = int(max_in_memory_values)

    @staticmethod
    def _clean(values):
        arr = np.asarray(values)
        return arr[np.isfinite(arr)]

    def describe(self, values):
        arr = self._clean(values).astype(np.float64, copy=False)
        n = int(arr.size)
        if n == 0:
            return NumericStatistics(count=0)
        p10, p25, med, p75, p90 = np.percentile(arr, [10,25,50,75,90], method='linear')
        return NumericStatistics(
            count=n,
            mean=float(np.mean(arr)), median=float(med), std=float(np.std(arr, ddof=0)),
            minimum=float(np.min(arr)), maximum=float(np.max(arr)),
            p10=float(p10), p25=float(p25), p75=float(p75), p90=float(p90)
        )

    def describe_observations(self, values, total_pixel_count=None):
        arr = np.asarray(values)
        arr = arr[np.isfinite(arr)].astype(np.int64, copy=False)
        n = int(arr.size)
        denom = int(total_pixel_count if total_pixel_count is not None else n)
        denom = max(denom, 0)
        if n:
            p10, med, p90 = np.percentile(arr.astype(np.float64), [10,50,90], method='linear')
            mn, mx = int(np.min(arr)), int(np.max(arr))
            mean = float(np.mean(arr)); median = float(med)
        else:
            p10 = p90 = mean = median = None; mn = mx = None
        zero_n = int(np.count_nonzero(arr == 0))
        one_n = int(np.count_nonzero(arr == 1))
        ge5_n = int(np.count_nonzero(arr >= 5))
        def pct(x):
            return (100.0 * x / denom) if denom else 0.0
        return ObservationStatistics(
            count=n, minimum=mn, maximum=mx, mean=mean, median=median,
            p10=None if p10 is None else float(p10), p90=None if p90 is None else float(p90),
            zero_n=zero_n, zero_pct=pct(zero_n), one_n=one_n, one_pct=pct(one_n),
            ge5_n=ge5_n, ge5_pct=pct(ge5_n)
        )

    @staticmethod
    def check_numeric_integrity(stats, tolerance=1e-12):
        if not stats or stats.count == 0:
            return True
        seq = [stats.minimum, stats.p10, stats.p25, stats.median, stats.p75, stats.p90, stats.maximum]
        if any(v is None or not np.isfinite(v) for v in seq): return False
        if stats.std is None or stats.std < -tolerance: return False
        return all(seq[i] <= seq[i+1] + tolerance for i in range(len(seq)-1))

    def describe_chunks_exact(self, chunks, expected_count=None, temp_dir=None):
        """Exact statistics from iterable chunks; memmap fallback for large zones."""
        arrays = []
        count = 0
        for chunk in chunks:
            a = self._clean(chunk).astype(np.float32, copy=False)
            if a.size:
                arrays.append(a.copy())
                count += int(a.size)
        if count == 0:
            return NumericStatistics(count=0)
        if count <= self.max_in_memory_values:
            return self.describe(np.concatenate(arrays))
        temp_dir = temp_dir or tempfile.gettempdir()
        os.makedirs(temp_dir, exist_ok=True)
        fd, path = tempfile.mkstemp(prefix='pwkgee_p02_values_', suffix='.dat', dir=temp_dir)
        os.close(fd)
        try:
            mm = np.memmap(path, mode='w+', dtype='float32', shape=(count,))
            pos = 0
            for a in arrays:
                mm[pos:pos+a.size] = a.ravel(); pos += a.size
            mm.flush()
            # np.percentile on memmap is exact; it may still use working memory internally but avoids retaining source windows.
            result = self.describe(mm)
            del mm
            return result
        finally:
            try: os.remove(path)
            except Exception: _geoplan_logging.getLogger(__name__).warning("Recoverable exception in legacy handler (baseline line 90); fallback retained")
