# -*- coding: utf-8 -*-
"""QGIS entry point for GeoPlan Analytics."""

def classFactory(iface):
    from .plugin import GeoPlanAnalyticsPlugin
    return GeoPlanAnalyticsPlugin(iface)
