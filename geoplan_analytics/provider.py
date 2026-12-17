# -*- coding: utf-8 -*-
"""Unified QGIS Processing provider for the GeoPlan Analytics workflow."""
from qgis.core import QgsProcessingProvider

from .p01.pwk_gee_annual_grid_acquisition import PWKGEEAnnualGridAcquisition
from .p02.algorithms.p02_unified_regional_urban_analytics import PWKGEEUnifiedRegionalUrbanAnalytics
from .p03.algorithms.p03_land_change_urban_expansion import PWKGEELandChangeUrbanExpansion
from .p04.p04_commodity_evidence import PWKGEEAgriculturalCommodityEvidence


class GeoPlanAnalyticsProvider(QgsProcessingProvider):
    """One provider exposing P01–P04 as a reproducible planning-analytics workflow."""

    def loadAlgorithms(self):
        self.addAlgorithm(PWKGEEAnnualGridAcquisition())
        self.addAlgorithm(PWKGEEUnifiedRegionalUrbanAnalytics())
        self.addAlgorithm(PWKGEELandChangeUrbanExpansion())
        self.addAlgorithm(PWKGEEAgriculturalCommodityEvidence())

    def id(self):
        return 'geoplananalytics'

    def name(self):
        return 'GeoPlan Analytics'

    def longName(self):
        return 'GeoPlan Analytics'
