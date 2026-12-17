# -*- coding: utf-8 -*-
"""P04 Quick front-end for QGIS 3.40, delegates execution to Processing."""
import os
from qgis.PyQt.QtWidgets import (QDialog, QVBoxLayout, QFormLayout, QHBoxLayout,
    QComboBox, QSpinBox, QLineEdit, QPushButton, QLabel, QGroupBox, QDoubleSpinBox,
    QFileDialog, QCheckBox, QMessageBox, QWidget)
from qgis.core import (QgsProject, QgsWkbTypes, QgsGeometry, QgsCoordinateTransform,
                       QgsCoordinateReferenceSystem, QgsVectorLayer, QgsProcessing)


def auto_utm(layer):
    """AOI extent midpoint -> WGS84 -> suitable UTM; fallback to equal-area."""
    if not layer.crs().isValid():
        raise ValueError('The AOI CRS is unknown. Assign the correct CRS to the layer first.')
    pt = layer.extent().center()
    transform = QgsCoordinateTransform(layer.crs(), QgsCoordinateReferenceSystem('EPSG:4326'), QgsProject.instance())
    pt = transform.transform(pt)
    lon, lat = pt.x(), pt.y()
    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
        raise ValueError('AOI coordinates are outside the valid latitude/longitude range.')
    if lat > 84 or lat < -80:
        return 'EPSG:6933'
    zone = max(1, min(60, int((lon + 180) // 6) + 1))
    return 'EPSG:%d' % ((32600 if lat >= 0 else 32700) + zone)


class P04QuickDialog(QDialog):
    def __init__(self, iface, parent=None):
        super().__init__(parent or iface.mainWindow())
        self.iface = iface
        self.setWindowTitle('GeoPlan Analytics 1.1.1 — P04 Quick Analysis')
        self.resize(620, 450)
        layout = QVBoxLayout(self)
        title = QLabel('<b>P04 — Commodity Evidence Screening</b><br/>Quick Analysis · Proxy evidence, not an official commodity inventory')
        title.setWordWrap(True)
        layout.addWidget(title)
        form = QFormLayout()
        self.aoi = QComboBox()
        self.layers = []
        for layer in QgsProject.instance().mapLayers().values():
            if isinstance(layer, QgsVectorLayer) and layer.isValid() and layer.geometryType() == QgsWkbTypes.PolygonGeometry:
                self.layers.append(layer)
                self.aoi.addItem(layer.name(), layer.id())
        active = iface.activeLayer()
        if active in self.layers:
            self.aoi.setCurrentIndex(self.layers.index(active))
        self.aoi.currentIndexChanged.connect(self.inspect_aoi)
        form.addRow('1. AOI boundary', self.aoi)
        self.year = QSpinBox(); self.year.setRange(2018, 2100); self.year.setValue(2025)
        form.addRow('2. Analysis year', self.year)
        self.eeproject = QLineEdit()
        self.eeproject.setPlaceholderText('Your Google Cloud project ID')
        form.addRow('3. Earth Engine Project', self.eeproject)
        out_widget = QWidget(); out_box = QHBoxLayout(out_widget); out_box.setContentsMargins(0,0,0,0)
        self.folder = QLineEdit()
        self.folder.setPlaceholderText('Select a writable output folder')
        browse = QPushButton('Browse…'); browse.clicked.connect(self.browse)
        out_box.addWidget(self.folder); out_box.addWidget(browse)
        form.addRow('4. Output folder', out_widget)
        layout.addLayout(form)
        self.status = QLabel(''); self.status.setWordWrap(True); layout.addWidget(self.status)
        self.advanced = QGroupBox('Advanced Settings (optional)')
        self.advanced.setCheckable(True); self.advanced.setChecked(False)
        advanced = QFormLayout(self.advanced)
        self.fdp = QComboBox(); self.fdp.addItems(['2018','2020','2022','2024']); self.fdp.setCurrentIndex(3)
        advanced.addRow('FDP proxy year', self.fdp)
        self.palm = QDoubleSpinBox(); self.palm.setRange(0,1); self.palm.setSingleStep(.05); self.palm.setValue(.6)
        advanced.addRow('Palm probability threshold', self.palm)
        self.rubber = QDoubleSpinBox(); self.rubber.setRange(0,1); self.rubber.setSingleStep(.05); self.rubber.setValue(.6)
        advanced.addRow('Rubber probability threshold', self.rubber)
        self.wc = QDoubleSpinBox(); self.wc.setRange(0,100); self.wc.setValue(80)
        advanced.addRow('WorldCereal confidence threshold', self.wc)
        self.autoload = QCheckBox('Automatically load output raster'); self.autoload.setChecked(True)
        advanced.addRow(self.autoload)
        self.advanced.toggled.connect(self.toggle_advanced)
        layout.addWidget(self.advanced)
        self.toggle_advanced(False)
        self.note = QLabel('Reference sample validation and zonal statistics are available in the full Processing dialog.')
        self.note.setWordWrap(True); layout.addWidget(self.note)
        row=QHBoxLayout(); row.addStretch(1)
        btn = QPushButton('Open Processing Dialog'); btn.clicked.connect(self.run)
        row.addWidget(btn)
        close = QPushButton('Close'); close.clicked.connect(self.reject); row.addWidget(close)
        layout.addLayout(row)
        self.inspect_aoi()

    def toggle_advanced(self, visible):
        for widget in self.advanced.findChildren(QWidget):
            if widget is not self.advanced:
                widget.setVisible(visible)

    def browse(self):
        d = QFileDialog.getExistingDirectory(self, 'Select output folder', self.folder.text())
        if d: self.folder.setText(d)

    def inspect_aoi(self):
        if not self.layers or self.aoi.currentIndex() < 0:
            self.status.setText('No polygon layer is available. Add an AOI to the QGIS project.')
            return
        layer = self.layers[self.aoi.currentIndex()]
        try:
            crs = auto_utm(layer)
            invalid = 0; empty = 0; count = 0
            for feat in layer.getFeatures():
                count += 1
                geom = feat.geometry()
                if not geom or geom.isEmpty(): empty += 1
                elif not geom.isGeosValid(): invalid += 1
            self.status.setText('AOI: %s features | %s invalid geometries | %s empty geometries | automatic output CRS: %s' % (count, invalid, empty, crs))
        except Exception as e:
            self.status.setText('⚠ ' + str(e))

    def run(self):
        if not self.layers or self.aoi.currentIndex() < 0:
            QMessageBox.warning(self, 'P04', 'Select a polygon AOI layer first.'); return
        layer = self.layers[self.aoi.currentIndex()]
        try:
            crs = auto_utm(layer)
            if layer.featureCount() < 1: raise ValueError('The AOI contains no polygon features.')
            if not self.folder.text().strip(): raise ValueError('Select an output folder.')
            if not self.eeproject.text().strip(): raise ValueError('Enter the Earth Engine project ID.')
        except Exception as exc:
            QMessageBox.warning(self, 'P04 - Validation', str(exc)); return
        import processing
        params = {
            'AOI': layer,
            'PROJECT_NAME': 'P04_COMMODITY_EVIDENCE',
            'ANALYSIS_YEAR': self.year.value(),
            'EE_CLOUD_PROJECT': self.eeproject.text().strip(),
            'OUTPUT_FOLDER': self.folder.text().strip(),
            'OUTPUT_CRS': QgsCoordinateReferenceSystem(crs),
            'FDP_PROXY_YEAR': self.fdp.currentIndex(),
            'PALM_PROBABILITY_THRESHOLD': self.palm.value(),
            'RUBBER_PROBABILITY_THRESHOLD': self.rubber.value(),
            'WORLDCEREAL_CONFIDENCE_THRESHOLD': self.wc.value(),
            'AUTO_LOAD': self.autoload.isChecked(),
        }
        self.accept()
        # Use QGIS' native Processing runner to retain progress, logs and cancellation.
        processing.execAlgorithmDialog('geoplananalytics:p04_agricultural_commodity_evidence', params)
