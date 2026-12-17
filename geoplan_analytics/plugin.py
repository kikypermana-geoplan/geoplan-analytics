# -*- coding: utf-8 -*-
"""Registers the unified GeoPlan Analytics Processing provider."""
from qgis.core import QgsApplication
from qgis.PyQt.QtWidgets import QAction
from .provider import GeoPlanAnalyticsProvider


class GeoPlanAnalyticsPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.provider = None
        self.quick_action = None

    def initProcessing(self):
        if self.provider is None:
            self.provider = GeoPlanAnalyticsProvider()
            QgsApplication.processingRegistry().addProvider(self.provider)

    def initGui(self):
        self.initProcessing()
        self.quick_action = QAction('P04 — Quick Commodity Analysis', self.iface.mainWindow())
        self.quick_action.triggered.connect(self.open_p04_quick)
        self.iface.addPluginToMenu('GeoPlan Analytics', self.quick_action)

    def open_p04_quick(self):
        from .p04.quick_dialog import P04QuickDialog
        dialog = P04QuickDialog(self.iface)
        dialog.exec_()

    def unload(self):
        if self.quick_action is not None:
            self.iface.removePluginMenu('GeoPlan Analytics', self.quick_action)
            self.quick_action.deleteLater()
            self.quick_action = None
        if self.provider is not None:
            try:
                QgsApplication.processingRegistry().removeProvider(self.provider)
            finally:
                self.provider = None
