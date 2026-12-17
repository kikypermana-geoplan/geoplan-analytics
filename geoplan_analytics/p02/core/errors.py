# -*- coding: utf-8 -*-
class PWKGEEP02Error(Exception):
    pass
class ConfigurationError(PWKGEEP02Error):
    pass
class P01SourceError(PWKGEEP02Error):
    pass
class RasterValidationError(PWKGEEP02Error):
    pass
class IndexCalculationError(PWKGEEP02Error):
    pass
class OutputWriteError(PWKGEEP02Error):
    pass
