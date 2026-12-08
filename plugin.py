# -*- coding: utf-8 -*-
"""Natmaaien Editor – één venster voor geometrie en kenmerken van slootdelen."""
import os
import re

from qgis.PyQt.QtCore import Qt, QVariant
from qgis.PyQt.QtGui import QIcon, QColor
from qgis.PyQt.QtWidgets import (
    QAction, QDockWidget, QWidget, QVBoxLayout, QGridLayout,
    QGroupBox, QLabel, QPushButton, QComboBox, QLineEdit, QPlainTextEdit,
    QMessageBox, QScrollArea, QInputDialog, QSpinBox, QHBoxLayout
)
from qgis.core import (
    QgsProject, QgsMapLayerProxyModel, QgsWkbTypes, QgsGeometry, QgsFeature,
    QgsFeatureRequest, QgsPointXY, QgsRectangle,
    QgsVectorLayer, QgsMessageLog, Qgis
)
from qgis.gui import QgsMapLayerComboBox, QgsMapTool, QgsRubberBand

KEEP = '— niet wijzigen —'
OPTIONS = {
    'maaimethode': ['Rijdend vanaf de kant', 'Varend', 'Handmatig'],
    'bereikbaar': ['Via openbaar terrein', 'Via particulier terrein', 'Nader bepalen', 'n.v.t. (varend)'],
    'afvoer': ['Ja', 'Nee'],
    'afspraak': ['Ja', 'Nee', 'In overleg'],
    'maaizijde': ['Noordzijde', 'Noordoostzijde', 'Oostzijde', 'Zuidoostzijde', 'Zuidzijde',
                  'Zuidwestzijde', 'Westzijde', 'Noordwestzijde', 'Beide zijden', 'Vanaf het water'],
}
LABELS = {
    'maaimethode': 'Maaimethode', 'bereikbaar': 'Bereikbaarheid', 'afvoer': 'Afvoer',
    'afspraak': 'Afspraak particulier', 'maaizijde': 'Maaizijde',
}
NR = 'Nr'
LEN = 'lengte_m'


# ---------------------------------------------------------------- helpers
def merged_line(geom):
    """Return one QgsGeometry line; multi-part lines are joined end to end."""
    g = QgsGeometry(geom)
    if g.isMultipart():
        m = g.mergeLines()
        if not m.isEmpty():
            g = m
    if not g.isMultipart():
        return g
    parts = [list(p) for p in g.asMultiPolyline()]
    chain = parts.pop(0)
    while parts:
        best = None
        for i, p in enumerate(parts):
            for rev_p in (False, True):
                q = p[::-1] if rev_p else p
                for at_end in (True, False):
                    a = chain[-1] if at_end else chain[0]
                    b = q[0] if at_end else q[-1]
                    d = a.distance(b)
                    if best is None or d < best[0]:
                        best = (d, i, q, at_end)
        _, i, q, at_end = best
        chain = chain + q if at_end else q + chain
        parts.pop(i)
    return QgsGeometry.fromPolylineXY(chain)


def as_layer_geom(layer, geom):
    """Make the geometry match the layer type (multi or single)."""
    g = QgsGeometry(geom)
    if QgsWkbTypes.isMultiType(layer.wkbType()) and not g.isMultipart():
        g.convertToMultiType()
    elif not QgsWkbTypes.isMultiType(layer.wkbType()) and g.isMultipart():
        g = merged_line(g)
    return g


def substring(line_geom, start, end):
    curve = line_geom.constGet()
    if hasattr(curve, 'curveSubstring'):
        return QgsGeometry(curve.curveSubstring(start, end))
    # fallback for very old versions: walk vertices
    pts = line_geom.asPolyline()
    out, run = [], 0.0
    for a, b in zip(pts[:-1], pts[1:]):
        seg = a.distance(b)
        s0, s1 = run, run + seg
        if s1 >= start and s0 <= end and seg > 0:
            t0 = max(0.0, (start - s0) / seg)
            t1 = min(1.0, (end - s0) / seg)
            p0 = QgsPointXY(a.x() + t0 * (b.x() - a.x()), a.y() + t0 * (b.y() - a.y()))
            p1 = QgsPointXY(a.x() + t1 * (b.x() - a.x()), a.y() + t1 * (b.y() - a.y()))
            if not out:
                out.append(p0)
            out.append(p1)
        run = s1
    return QgsGeometry.fromPolylineXY(out)


def val(v):
    if v is None:
        return ''
    if isinstance(v, QVariant) and v.isNull():
        return ''
    return '' if str(v) == 'NULL' else v


def nr_base(nr):
    m = re.match(r'^(S\d+)([a-z]*)$', str(nr or ''))
    return (m.group(1), m.group(2)) if m else (str(nr or ''), '')


# ---------------------------------------------------------------- map tools
class PickTool(QgsMapTool):
    """Clicks on the map, hands back the map point."""

    def __init__(self, canvas, callback, cursor=Qt.CursorShape.CrossCursor):
        super().__init__(canvas)
        self.cb = callback
        self.setCursor(cursor)

    def canvasReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.cb(self.toMapCoordinates(e.pos()))


class SelectTool(QgsMapTool):
    """Click = select one, drag = select everything in the rectangle.
    Shift adds to the selection, Ctrl adds or removes (toggle)."""

    def __init__(self, canvas, click_cb, rect_cb):
        super().__init__(canvas)
        self.click_cb, self.rect_cb = click_cb, rect_cb
        self.start = None
        self.dragging = False
        self.rb = QgsRubberBand(canvas, QgsWkbTypes.GeometryType.PolygonGeometry)
        self.rb.setColor(QColor(200, 55, 30, 50))
        self.rb.setStrokeColor(QColor(200, 55, 30, 220))
        self.rb.setWidth(2)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def canvasPressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.start = e.pos()
            self.dragging = False

    def canvasMoveEvent(self, e):
        if self.start is None:
            return
        if (e.pos() - self.start).manhattanLength() > 5:
            self.dragging = True
            a = self.toMapCoordinates(self.start)
            b = self.toMapCoordinates(e.pos())
            self.rb.setToGeometry(QgsGeometry.fromRect(QgsRectangle(a, b)), None)

    def canvasReleaseEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton or self.start is None:
            return
        mods = e.modifiers()
        if self.dragging:
            rect = QgsRectangle(self.toMapCoordinates(self.start), self.toMapCoordinates(e.pos()))
            self.rb.reset(QgsWkbTypes.GeometryType.PolygonGeometry)
            self.rect_cb(rect, mods)
        else:
            self.click_cb(self.toMapCoordinates(e.pos()), mods)
        self.start = None
        self.dragging = False

    def deactivate(self):
        self.rb.reset(QgsWkbTypes.GeometryType.PolygonGeometry)
        super().deactivate()


class DrawTool(QgsMapTool):
    """Left click adds a point, right click or Enter finishes, Esc cancels, Backspace removes."""

    def __init__(self, canvas, snap_fn, finish_fn, cancel_fn):
        super().__init__(canvas)
        self.snap_fn, self.finish_fn, self.cancel_fn = snap_fn, finish_fn, cancel_fn
        self.pts = []
        self.rb = QgsRubberBand(canvas, QgsWkbTypes.GeometryType.LineGeometry)
        self.rb.setColor(QColor(255, 210, 0, 230))
        self.rb.setWidth(3)
        self.setCursor(Qt.CursorShape.CrossCursor)

    def _redraw(self, extra=None):
        pts = self.pts + ([extra] if extra else [])
        self.rb.setToGeometry(QgsGeometry.fromPolylineXY(pts) if len(pts) > 1 else QgsGeometry(), None)

    def canvasMoveEvent(self, e):
        if self.pts:
            self._redraw(self.snap_fn(self.toMapCoordinates(e.pos())))

    def canvasReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.pts.append(self.snap_fn(self.toMapCoordinates(e.pos())))
            self._redraw()
        elif e.button() == Qt.MouseButton.RightButton:
            self._finish()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._finish()
        elif e.key() == Qt.Key.Key_Escape:
            self.reset()
            self.cancel_fn()
        elif e.key() == Qt.Key.Key_Backspace and self.pts:
            self.pts.pop()
            self._redraw()

    def _finish(self):
        pts = list(self.pts)
        self.reset()
        self.finish_fn(pts)

    def reset(self):
        self.pts = []
        self.rb.reset(QgsWkbTypes.GeometryType.LineGeometry)

    def deactivate(self):
        self.reset()
        super().deactivate()


# ---------------------------------------------------------------- the dock
class EditorDock(QDockWidget):
    def __init__(self, iface):
        super().__init__('Natmaaien Editor')
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self.layer = None
        self.tool = None
        self.marker = None
        self.setObjectName('NatmaaienEditorDock')

        body = QWidget()
        lay = QVBoxLayout(body)

        # layer + editing
        g0 = QGroupBox('Laag')
        l0 = QGridLayout(g0)
        self.cbLayer = QgsMapLayerComboBox()
        self.cbLayer.setFilters(QgsMapLayerProxyModel.Filter.LineLayer)
        l0.addWidget(self.cbLayer, 0, 0, 1, 4)
        self.btEdit = QPushButton('Bewerken aan')
        self.btEdit.setCheckable(True)
        self.btSave = QPushButton('Opslaan')
        self.btUndo = QPushButton('↶')
        self.btRedo = QPushButton('↷')
        self.btUndo.setToolTip('Ongedaan maken (Ctrl+Z)')
        self.btRedo.setToolTip('Opnieuw (Ctrl+Shift+Z)')
        l0.addWidget(self.btEdit, 1, 0)
        l0.addWidget(self.btSave, 1, 1)
        l0.addWidget(self.btUndo, 1, 2)
        l0.addWidget(self.btRedo, 1, 3)
        self.edFind = QLineEdit()
        self.edFind.setPlaceholderText('Zoek Nr: S012, of meer: S012, S020-S030')
        self.btFind = QPushButton('Zoek')
        l0.addWidget(self.edFind, 2, 0, 1, 3)
        l0.addWidget(self.btFind, 2, 3)
        lay.addWidget(g0)

        # selection
        self.lbSel = QLabel('Niets geselecteerd.')
        self.lbSel.setWordWrap(True)
        self.lbSel.setStyleSheet('padding:4px;background:#f2efe9;border-radius:4px')
        lay.addWidget(self.lbSel)

        # selection tools
        gS = QGroupBox('Selecteren')
        lS = QGridLayout(gS)
        self.btSelect = QPushButton('Selecteren op kaart')
        self.btSelect.setCheckable(True)
        self.btSelect.setToolTip('Klik = één sloot. Sleep een rechthoek = alle sloten erin.\n'
                                 'Shift = toevoegen, Ctrl = toevoegen of weghalen.')
        self.btSelect.setStyleSheet('font-weight:bold')
        lS.addWidget(self.btSelect, 0, 0, 1, 2)
        sel_actions = [
            ('Alles in beeld', self.select_in_view, 'Selecteer alle slootdelen die nu op de kaart te zien zijn.'),
            ('Aansluitende erbij', self.select_connected, 'Voeg de slootdelen toe die aan de selectie vastzitten. Klik vaker om verder te groeien.'),
            ('Zelfde maaimethode', lambda: self.select_same('maaimethode'), 'Selecteer alle slootdelen met dezelfde maaimethode als de selectie.'),
            ('Zelfde bereikbaarheid', lambda: self.select_same('bereikbaar'), 'Selecteer alle slootdelen met dezelfde bereikbaarheid als de selectie.'),
            ('Selectie omkeren', self.invert_selection, 'Alles wat niet geselecteerd is wordt geselecteerd, en andersom.'),
            ('Selectie wissen', self.clear_selection, 'Niets meer geselecteerd.'),
            ('Zoom naar selectie', self.zoom_selection, 'Zoom de kaart naar de geselecteerde slootdelen.'),
            ('Selectie in tabel', self.open_table, 'Open de attributentabel met alleen de geselecteerde slootdelen.'),
        ]
        for i, (txt, fn, tip) in enumerate(sel_actions):
            b = QPushButton(txt)
            b.setToolTip(tip)
            b.clicked.connect(lambda _=False, f=fn: f())
            lS.addWidget(b, 1 + i // 2, i % 2)
        rowGap = QHBoxLayout()
        rowGap.addWidget(QLabel('Aansluitend = gat tot'))
        self.spGap = QSpinBox()
        self.spGap.setRange(0, 100)
        self.spGap.setValue(10)
        self.spGap.setSuffix(' m')
        self.spGap.setToolTip('Sloten langs een weg worden vaak onderbroken door een duiker of inrit. '
                              'Tot deze afstand tellen ze nog als aansluitend.')
        rowGap.addWidget(self.spGap)
        rowGap.addStretch(1)
        lS.addLayout(rowGap, 1 + (len(sel_actions) + 1) // 2, 0, 1, 2)
        lay.addWidget(gS)

        # quick buttons
        g1 = QGroupBox('Snel invullen voor de selectie')
        l1 = QGridLayout(g1)
        quick = [
            ('Rijdend', {'maaimethode': 'Rijdend vanaf de kant'}, '#2fb36a'),
            ('Varend', {'maaimethode': 'Varend', 'bereikbaar': 'n.v.t. (varend)', 'maaizijde': 'Vanaf het water'}, '#2f6fe0'),
            ('Handmatig', {'maaimethode': 'Handmatig'}, '#f09a10'),
            ('Afvoer ja', {'afvoer': 'Ja'}, '#e21fd8'),
            ('Afvoer nee', {'afvoer': 'Nee'}, '#8c8c8c'),
            ('Particulier', {'bereikbaar': 'Via particulier terrein'}, '#803caa'),
            ('Openbaar', {'bereikbaar': 'Via openbaar terrein'}, '#444444'),
            ('Nader bepalen', {'bereikbaar': 'Nader bepalen'}, '#f0be00'),
            ('Afspraak ja', {'afspraak': 'Ja'}, '#1d6b3d'),
        ]
        for i, (txt, vals, col) in enumerate(quick):
            b = QPushButton(txt)
            b.setStyleSheet(f'QPushButton{{border-left:6px solid {col};padding:4px 8px;text-align:left}}')
            b.clicked.connect(lambda _=False, v=vals, t=txt: self.apply_values(v, t))
            l1.addWidget(b, i // 2, i % 2)
        lay.addWidget(g1)

        # attribute form
        g2 = QGroupBox('Kenmerken (voor alle geselecteerde slootdelen)')
        l2 = QGridLayout(g2)
        self.combos = {}
        r = 0
        for f in ['maaimethode', 'bereikbaar', 'afvoer', 'afspraak', 'maaizijde']:
            cb = QComboBox()
            cb.addItems([KEEP] + OPTIONS[f])
            l2.addWidget(QLabel(LABELS[f]), r, 0)
            l2.addWidget(cb, r, 1)
            self.combos[f] = cb
            r += 1
        self.edKenm = QLineEdit()
        self.edKenm.setPlaceholderText('leeg laten = niet wijzigen')
        l2.addWidget(QLabel('Kenmerk afspraak'), r, 0)
        l2.addWidget(self.edKenm, r, 1)
        r += 1
        self.edOpm = QPlainTextEdit()
        self.edOpm.setPlaceholderText('leeg laten = niet wijzigen')
        self.edOpm.setFixedHeight(60)
        l2.addWidget(QLabel('Opmerking'), r, 0)
        l2.addWidget(self.edOpm, r, 1)
        r += 1
        self.btApply = QPushButton('Toepassen op selectie')
        self.btApply.setStyleSheet('font-weight:bold;padding:6px')
        l2.addWidget(self.btApply, r, 0, 1, 2)
        lay.addWidget(g2)

        # geometry tools
        g3 = QGroupBox('Lijnen')
        l3 = QGridLayout(g3)
        self.btSplit = QPushButton('✂ Knippen')
        self.btSplit.setCheckable(True)
        self.btSplit.setToolTip('Klik op een slootlijn waar hij gesplitst moet worden.')
        self.btDraw = QPushButton('+ Nieuwe sloot tekenen')
        self.btDraw.setCheckable(True)
        self.btDraw.setToolTip('Linkerklik: punt. Rechterklik of Enter: klaar. Backspace: punt terug. Esc: stoppen.')
        l3.addWidget(self.btSplit, 0, 0)
        l3.addWidget(self.btDraw, 0, 1)
        self.cbKeep = QComboBox()
        self.cbKeep.setToolTip('Van welk slootdeel worden Nr en kenmerken overgenomen?')
        self.btMerge = QPushButton('Samenvoegen')
        l3.addWidget(QLabel('Gegevens van:'), 2, 0)
        l3.addWidget(self.cbKeep, 2, 1)
        l3.addWidget(self.btMerge, 3, 0, 1, 2)
        self.btRenum = QPushButton('Nr wijzigen…')
        self.btDelete = QPushButton('Verwijderen')
        l3.addWidget(self.btRenum, 4, 0)
        l3.addWidget(self.btDelete, 4, 1)
        lay.addWidget(g3)

        self.lbMsg = QLabel('')
        self.lbMsg.setWordWrap(True)
        self.lbMsg.setStyleSheet('color:#555')
        lay.addWidget(self.lbMsg)
        lay.addStretch(1)

        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setWidget(body)
        self.setWidget(sc)

        # signals
        self.cbLayer.layerChanged.connect(self.set_layer)
        self.btEdit.toggled.connect(self.toggle_edit)
        self.btSave.clicked.connect(self.save)
        self.btUndo.clicked.connect(lambda: self.layer and self.layer.undoStack().undo())
        self.btRedo.clicked.connect(lambda: self.layer and self.layer.undoStack().redo())
        self.btFind.clicked.connect(self.find)
        self.edFind.returnPressed.connect(self.find)
        self.btApply.clicked.connect(self.apply_form)
        self.btSplit.toggled.connect(lambda on: self.use_tool('split', on))
        self.btDraw.toggled.connect(lambda on: self.use_tool('draw', on))
        self.btSelect.toggled.connect(lambda on: self.use_tool('select', on))
        self.btMerge.clicked.connect(self.merge)
        self.btRenum.clicked.connect(self.renumber)
        self.btDelete.clicked.connect(self.delete)

        self.pick_default_layer()

    # ------------------------------------------------ layer handling
    def pick_default_layer(self):
        for lyr in QgsProject.instance().mapLayers().values():
            if isinstance(lyr, QgsVectorLayer) and lyr.geometryType() == QgsWkbTypes.GeometryType.LineGeometry \
                    and lyr.fields().indexOf(NR) >= 0 and not lyr.subsetString():
                self.cbLayer.setLayer(lyr)
                return
        self.set_layer(self.cbLayer.currentLayer())

    def set_layer(self, lyr):
        if self.layer is not None:
            for sig, slot in ((self.layer.selectionChanged, self.on_selection),
                              (self.layer.editingStarted, self.sync_edit),
                              (self.layer.editingStopped, self.sync_edit)):
                try:
                    sig.disconnect(slot)
                except (TypeError, RuntimeError) as err:
                    QgsMessageLog.logMessage(f'Signal was not connected: {err}', 'Natmaaien Editor', Qgis.MessageLevel.Info)
        self.layer = lyr if isinstance(lyr, QgsVectorLayer) else None
        if self.layer:
            self.layer.selectionChanged.connect(self.on_selection)
            self.layer.editingStarted.connect(self.sync_edit)
            self.layer.editingStopped.connect(self.sync_edit)
            if self.layer.subsetString():
                self.msg('Let op: deze laag heeft een filter. Kies bij voorkeur de laag zonder filter, '
                         'anders verdwijnt een sloot uit beeld zodra je de maaimethode wijzigt.')
        self.sync_edit()
        self.on_selection()

    def sync_edit(self):
        on = bool(self.layer and self.layer.isEditable())
        self.btEdit.blockSignals(True)
        self.btEdit.setChecked(on)
        self.btEdit.setText('Bewerken staat aan' if on else 'Bewerken aan')
        self.btEdit.blockSignals(False)

    def toggle_edit(self, on):
        if not self.layer:
            return
        if on and not self.layer.isEditable():
            self.layer.startEditing()
        elif not on and self.layer.isEditable():
            if self.layer.isModified():
                r = QMessageBox.question(self, 'Natmaaien Editor', 'Wijzigingen opslaan?',
                                         QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel)
                if r == QMessageBox.StandardButton.Cancel:
                    self.sync_edit()
                    return
                if r == QMessageBox.StandardButton.Save:
                    self.save()
                    return
                self.layer.rollBack()
            else:
                self.layer.commitChanges()
        self.sync_edit()

    def ensure_edit(self):
        if not self.layer:
            self.msg('Kies eerst een laag.')
            return False
        if not self.layer.isEditable():
            self.layer.startEditing()
        return True

    def save(self):
        if not self.layer:
            return
        if self.layer.isEditable():
            if not self.layer.commitChanges():
                QMessageBox.warning(self, 'Opslaan mislukt', '\n'.join(self.layer.commitErrors()))
                return
        self.refresh_siblings()
        self.msg('Opgeslagen.')
        self.sync_edit()

    def refresh_siblings(self):
        """Reload the other (filtered) layers that read the same file."""
        src = self.layer.source().split('|')[0]
        for lyr in QgsProject.instance().mapLayers().values():
            if lyr is not self.layer and isinstance(lyr, QgsVectorLayer) and lyr.source().split('|')[0] == src:
                lyr.dataProvider().reloadData()
                lyr.triggerRepaint()
        self.canvas.refresh()

    # ------------------------------------------------ selection
    def fidx(self, name):
        return self.layer.fields().indexOf(name) if self.layer else -1

    def selected(self):
        return list(self.layer.selectedFeatures()) if self.layer else []

    def on_selection(self, *a):
        feats = self.selected()
        self.cbKeep.clear()
        if not feats:
            self.lbSel.setText('Niets geselecteerd. Klik op "Selecteren op kaart" en klik of sleep op de kaart, of zoek Nrs.')
            return
        nrs = [str(f[NR]) if self.fidx(NR) >= 0 else str(f.id()) for f in feats]
        tot = sum(f.geometry().length() for f in feats)
        if len(feats) == 1:
            f = feats[0]
            parts = [f'<b>{nrs[0]}</b> · {tot:.0f} m']
            for k in ['maaimethode', 'bereikbaar', 'afvoer', 'afspraak']:
                if self.fidx(k) >= 0:
                    parts.append(f'{LABELS[k]}: {val(f[k]) or "–"}')
            if self.fidx('berm_m') >= 0:
                parts.append(f'Berm: {val(f["berm_m"]) or "–"} m')
            self.lbSel.setText('<br>'.join(parts))
        else:
            lines = [f'<b>{len(feats)} slootdelen</b> · {tot:.0f} m']
            for k in ['maaimethode', 'bereikbaar', 'afvoer']:
                if self.fidx(k) >= 0:
                    cnt = {}
                    for f in feats:
                        v = val(f[k]) or '–'
                        cnt[v] = cnt.get(v, 0) + 1
                    lines.append(f'{LABELS[k]}: ' + ', '.join(f'{v} ({n})' for v, n in sorted(cnt.items(), key=lambda t: -t[1])))
            lines.append(', '.join(sorted(nrs)[:40]) + (' …' if len(nrs) > 40 else ''))
            self.lbSel.setText('<br>'.join(lines))
        for f, n in sorted(zip(feats, nrs), key=lambda t: t[1]):
            self.cbKeep.addItem(n, f.id())

    def find(self):
        if not self.layer:
            return
        text = self.edFind.text().strip().upper()
        if not text:
            return
        wanted, ranges = set(), []
        for tok in re.split(r'[,;\s]+', text):
            if not tok:
                continue
            m = re.match(r'^S?(\d+)\s*-\s*S?(\d+)$', tok)
            if m:
                a, b = sorted((int(m.group(1)), int(m.group(2))))
                ranges.append((a, b))
                continue
            if re.match(r'^\d+[A-Z]?$', tok):
                tok = 'S' + tok.zfill(3 + (1 if tok[-1].isalpha() else 0))
            wanted.add(tok)
        ids = []
        for f in self.layer.getFeatures():
            nr = str(f[NR]).upper()
            hit = nr in wanted
            if not hit and ranges:
                m = re.match(r'^S(\d+)', nr)
                hit = bool(m) and any(a <= int(m.group(1)) <= b for a, b in ranges)
            if hit:
                ids.append(f.id())
        q = text
        if not ids:
            self.msg(f'{q} niet gevonden.')
            return
        self.layer.selectByIds(ids)
        self.canvas.zoomToSelected(self.layer)
        self.canvas.zoomScale(max(self.canvas.scale(), 1500))
        self.msg(f'{len(ids)} slootdeel/-delen geselecteerd.')

    # ------------------------------------------------ attributes
    def apply_values(self, vals, label=None):
        feats = self.selected()
        if not feats:
            self.msg('Selecteer eerst één of meer slootdelen.')
            return
        if not self.ensure_edit():
            return
        idx = {k: self.fidx(k) for k in vals}
        missing = [k for k, i in idx.items() if i < 0]
        if missing:
            self.msg('Deze laag mist het veld: ' + ', '.join(missing))
            return
        self.layer.beginEditCommand(label or 'Kenmerken')
        for f in feats:
            for k, v in vals.items():
                self.layer.changeAttributeValue(f.id(), idx[k], v)
        self.layer.endEditCommand()
        self.on_selection()
        self.canvas.refresh()
        self.msg(f'{label or "Kenmerken"}: {len(feats)} slootdeel/-delen bijgewerkt (nog niet opgeslagen).')

    def apply_form(self):
        vals = {}
        for k, cb in self.combos.items():
            if cb.currentText() != KEEP and self.fidx(k) >= 0:
                vals[k] = cb.currentText()
        if self.edKenm.text().strip() and self.fidx('afspr_kenm') >= 0:
            vals['afspr_kenm'] = self.edKenm.text().strip()
        if self.edOpm.toPlainText().strip() and self.fidx('opmerking') >= 0:
            vals['opmerking'] = self.edOpm.toPlainText().strip()
        if vals.get('maaimethode') == 'Varend' and 'bereikbaar' not in vals and self.fidx('bereikbaar') >= 0:
            vals['bereikbaar'] = 'n.v.t. (varend)'
        if not vals:
            self.msg('Niets gekozen om te wijzigen.')
            return
        self.apply_values(vals, 'Kenmerken')
        for cb in self.combos.values():
            cb.setCurrentIndex(0)
        self.edKenm.clear()
        self.edOpm.clear()

    # ------------------------------------------------ tools
    def use_tool(self, name, on):
        buttons = {'split': self.btSplit, 'draw': self.btDraw, 'select': self.btSelect}
        if not on:
            if self.tool and getattr(self.tool, '_name', None) == name:
                self.canvas.unsetMapTool(self.tool)
                self.tool = None
            return
        for n, b in buttons.items():
            if n != name and b.isChecked():
                b.blockSignals(True)
                b.setChecked(False)
                b.blockSignals(False)
        if name == 'split':
            self.tool = PickTool(self.canvas, self.split_at)
            self.msg('Knippen: klik op een slootlijn op de plek van de knip.')
        elif name == 'draw':
            self.tool = DrawTool(self.canvas, self.snap, self.finish_draw,
                                 lambda: self.btDraw.setChecked(False))
            self.msg('Tekenen: linkerklik = punt, rechterklik of Enter = klaar, Backspace = punt terug, Esc = stoppen. '
                     'Punten plakken aan bestaande lijnen.')
        else:
            self.tool = SelectTool(self.canvas, self.pick, self.pick_rect)
            self.msg('Selecteren: klik op een sloot of sleep een rechthoek. '
                     'Shift = toevoegen, Ctrl = toevoegen of weghalen.')
        self.tool._name = name
        self.tool.deactivated.connect(lambda b=buttons[name]: b.isChecked() and b.setChecked(False))
        self.canvas.setMapTool(self.tool)

    def tol(self):
        return self.canvas.mapUnitsPerPixel() * 12

    def nearest(self, pt):
        """Nearest feature to a map point (in layer CRS), within 12 pixels."""
        if not self.layer:
            return None, None
        p = self.to_layer(pt)
        t = self.tol()
        rect = QgsRectangle(p.x() - t, p.y() - t, p.x() + t, p.y() + t)
        best = None
        pg = QgsGeometry.fromPointXY(p)
        for f in self.layer.getFeatures(QgsFeatureRequest().setFilterRect(rect)):
            d = f.geometry().distance(pg)
            if d <= t and (best is None or d < best[0]):
                best = (d, f)
        return (best[1], p) if best else (None, p)

    def to_layer(self, pt):
        from qgis.core import QgsCoordinateTransform
        src = self.canvas.mapSettings().destinationCrs()
        if self.layer and src != self.layer.crs():
            tr = QgsCoordinateTransform(src, self.layer.crs(), QgsProject.instance())
            return tr.transform(pt)
        return QgsPointXY(pt)

    def to_canvas(self, pt):
        from qgis.core import QgsCoordinateTransform
        dst = self.canvas.mapSettings().destinationCrs()
        if self.layer and dst != self.layer.crs():
            tr = QgsCoordinateTransform(self.layer.crs(), dst, QgsProject.instance())
            return tr.transform(pt)
        return QgsPointXY(pt)

    def snap(self, pt):
        f, p = self.nearest(pt)
        if f is None:
            return pt
        g = f.geometry().nearestPoint(QgsGeometry.fromPointXY(p)).asPoint()
        return self.to_canvas(QgsPointXY(g))

    def _combine(self, ids, mods):
        """Apply new ids to the selection: replace, add (Shift) or toggle (Ctrl)."""
        cur = set(self.layer.selectedFeatureIds())
        ids = set(ids)
        if mods & Qt.KeyboardModifier.ControlModifier:
            cur.symmetric_difference_update(ids)
        elif mods & Qt.KeyboardModifier.ShiftModifier:
            cur |= ids
        else:
            cur = ids
        self.layer.selectByIds(list(cur))

    def pick(self, pt, mods=None):
        from qgis.PyQt.QtWidgets import QApplication
        if mods is None:
            mods = QApplication.keyboardModifiers()
        if not self.layer:
            return
        f, _ = self.nearest(pt)
        if f is None:
            if not (mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)):
                self.layer.removeSelection()
            return
        self._combine([f.id()], mods)

    def _ids_in_rect(self, rect):
        from qgis.core import QgsCoordinateTransform
        src = self.canvas.mapSettings().destinationCrs()
        if src != self.layer.crs():
            rect = QgsCoordinateTransform(src, self.layer.crs(), QgsProject.instance()).transformBoundingBox(rect)
        rg = QgsGeometry.fromRect(rect)
        return [f.id() for f in self.layer.getFeatures(QgsFeatureRequest().setFilterRect(rect)) if f.geometry().intersects(rg)]

    def pick_rect(self, rect, mods):
        if not self.layer:
            return
        ids = self._ids_in_rect(rect)
        self._combine(ids, mods)
        self.msg(f'{len(ids)} slootdeel/-delen in de rechthoek; {self.layer.selectedFeatureCount()} geselecteerd.')

    def select_in_view(self):
        if not self.layer:
            return
        ids = self._ids_in_rect(self.canvas.extent())
        self.layer.selectByIds(ids)
        self.msg(f'{len(ids)} slootdelen in beeld geselecteerd.')

    def select_connected(self):
        if not self.layer:
            return
        feats = self.selected()
        if not feats:
            self.msg('Selecteer eerst één sloot; daarna voegt deze knop de aansluitende sloten toe.')
            return
        tol = max(0.5, float(self.spGap.value()))
        cur = set(self.layer.selectedFeatureIds())
        geoms = [f.geometry() for f in feats]
        box = QgsRectangle(geoms[0].boundingBox())
        for g in geoms[1:]:
            box.combineExtentWith(g.boundingBox())
        box.grow(tol)
        union = QgsGeometry.unaryUnion(geoms).buffer(tol, 4)
        new = [f.id() for f in self.layer.getFeatures(QgsFeatureRequest().setFilterRect(box))
               if f.id() not in cur and f.geometry().intersects(union)]
        self.layer.selectByIds(list(cur | set(new)))
        self.msg(f'{len(new)} aansluitende slootdelen toegevoegd. Klik nog eens om verder te groeien.')

    def select_same(self, field):
        if not self.layer or self.fidx(field) < 0:
            self.msg(f'Deze laag heeft geen veld {field}.')
            return
        feats = self.selected()
        if not feats:
            self.msg('Selecteer eerst een sloot met de waarde die je zoekt.')
            return
        values = sorted({str(val(f[field])) for f in feats})
        ids = [f.id() for f in self.layer.getFeatures() if str(val(f[field])) in values]
        self.layer.selectByIds(ids)
        self.msg(f'{len(ids)} slootdelen met {LABELS.get(field, field).lower()} ' + ' / '.join(v or '(leeg)' for v in values) + '.')

    def invert_selection(self):
        if self.layer:
            self.layer.invertSelection()

    def clear_selection(self):
        if self.layer:
            self.layer.removeSelection()

    def zoom_selection(self):
        if self.layer and self.layer.selectedFeatureCount():
            self.canvas.zoomToSelected(self.layer)

    def open_table(self):
        if not self.layer:
            return
        ids = self.layer.selectedFeatureIds()
        expr = ('$id IN (' + ','.join(str(i) for i in ids) + ')') if ids else ''
        self.iface.showAttributeTable(self.layer, expr)
        self.msg('Attributentabel geopend' + (f' met {len(ids)} geselecteerde slootdelen.' if ids else '.'))

    # ------------------------------------------------ numbering
    def all_nrs(self):
        i = self.fidx(NR)
        if i < 0:
            return set()
        return {str(f[NR]) for f in self.layer.getFeatures(QgsFeatureRequest().setSubsetOfAttributes([i]))}

    def next_letter_nr(self, base, taken):
        for c in 'abcdefghijklmnopqrstuvwxyz':
            if base + c not in taken:
                return base + c
        return base + 'z' + str(len(taken))

    def next_free_nr(self):
        mx = 0
        for n in self.all_nrs():
            m = re.match(r'^S(\d+)', n)
            if m:
                mx = max(mx, int(m.group(1)))
        return 'S' + str(mx + 1).zfill(3)

    def new_feature_from(self, src_feat, geom):
        f = QgsFeature(self.layer.fields())
        f.setAttributes(list(src_feat.attributes()))
        for i in self.layer.dataProvider().pkAttributeIndexes():
            f.setAttribute(i, None)
        if self.fidx('fid') >= 0:
            f.setAttribute(self.fidx('fid'), None)
        f.setGeometry(as_layer_geom(self.layer, geom))
        return f

    def set_len(self, fid, geom):
        i = self.fidx(LEN)
        if i >= 0:
            self.layer.changeAttributeValue(fid, i, round(geom.length()))

    # ------------------------------------------------ split
    def split_at(self, pt):
        f, p = self.nearest(pt)
        if f is None:
            self.msg('Geen slootlijn op die plek. Zoom verder in of klik precies op de lijn.')
            return
        if not self.ensure_edit():
            return
        line = merged_line(f.geometry())
        L = line.length()
        c = line.lineLocatePoint(QgsGeometry.fromPointXY(p))
        if c < 1 or c > L - 1:
            self.msg('Te dicht bij het begin of eind van de lijn; daar valt niets te knippen.')
            return
        a = substring(line, 0, c)
        b = substring(line, c, L)
        taken = self.all_nrs()
        nr = str(f[NR]) if self.fidx(NR) >= 0 else ''
        base, suf = nr_base(nr)
        self.layer.beginEditCommand('Knippen ' + nr)
        new_a = nr if suf else self.next_letter_nr(base, taken)
        taken.add(new_a)
        new_b = self.next_letter_nr(base, taken)
        ga = as_layer_geom(self.layer, a)
        self.layer.changeGeometry(f.id(), ga)
        self.set_len(f.id(), a)
        if self.fidx(NR) >= 0:
            self.layer.changeAttributeValue(f.id(), self.fidx(NR), new_a)
        nf = self.new_feature_from(f, b)
        if self.fidx(NR) >= 0:
            nf.setAttribute(self.fidx(NR), new_b)
        if self.fidx(LEN) >= 0:
            nf.setAttribute(self.fidx(LEN), round(b.length()))
        self.layer.addFeature(nf)
        self.layer.endEditCommand()
        self.canvas.refresh()
        self.msg(f'{nr} geknipt in {new_a} ({a.length():.0f} m) en {new_b} ({b.length():.0f} m). Nog niet opgeslagen.')

    # ------------------------------------------------ merge
    def merge(self):
        feats = self.selected()
        if len(feats) < 2:
            self.msg('Selecteer minstens twee slootdelen om samen te voegen (Ctrl+klik).')
            return
        if not self.ensure_edit():
            return
        keep_id = self.cbKeep.currentData()
        keep = next((f for f in feats if f.id() == keep_id), feats[0])
        geom = QgsGeometry.unaryUnion([f.geometry() for f in feats])
        line = merged_line(geom)
        names = ', '.join(sorted(str(f[NR]) for f in feats)) if self.fidx(NR) >= 0 else ''
        gap = ''
        self.layer.beginEditCommand('Samenvoegen ' + names)
        self.layer.changeGeometry(keep.id(), as_layer_geom(self.layer, line))
        self.set_len(keep.id(), line)
        if self.fidx('opmerking') >= 0:
            old = str(val(keep['opmerking']))
            note = f'Samengevoegd: {names}'
            self.layer.changeAttributeValue(keep.id(), self.fidx('opmerking'), (old + '; ' if old else '') + note)
        for f in feats:
            if f.id() != keep.id():
                self.layer.deleteFeature(f.id())
        self.layer.endEditCommand()
        self.layer.selectByIds([keep.id()])
        self.canvas.refresh()
        self.msg(f'Samengevoegd tot {keep[NR] if self.fidx(NR) >= 0 else keep.id()} ({line.length():.0f} m), '
                 f'met de gegevens van dat slootdeel. Nog niet opgeslagen.{gap}')

    # ------------------------------------------------ draw
    def finish_draw(self, pts):
        if len(pts) < 2:
            self.msg('Klik minstens twee punten.')
            return
        if not self.ensure_edit():
            return
        lp = [self.to_layer(p) for p in pts]
        geom = QgsGeometry.fromPolylineXY(lp)
        nr = self.next_free_nr()
        f = QgsFeature(self.layer.fields())
        for i in self.layer.dataProvider().pkAttributeIndexes():
            f.setAttribute(i, None)
        f.setGeometry(as_layer_geom(self.layer, geom))
        defaults = {NR: nr, LEN: round(geom.length()), 'maaimethode': 'Rijdend vanaf de kant',
                    'afvoer': 'Nee', 'opmerking': 'Nieuwe sloot, zelf getekend', 'zekerheid': 'laag'}
        for k, v in defaults.items():
            if self.fidx(k) >= 0:
                f.setAttribute(self.fidx(k), v)
        self.layer.beginEditCommand('Nieuwe sloot ' + nr)
        ok = self.layer.addFeature(f)
        self.layer.endEditCommand()
        self.canvas.refresh()
        if ok:
            # select the new one (last added feature has a negative temporary id)
            ids = [x.id() for x in self.layer.getFeatures(QgsFeatureRequest().setFilterExpression(f'"{NR}" = \'{nr}\''))]
            if ids:
                self.layer.selectByIds(ids)
            self.msg(f'Nieuwe sloot {nr} ({geom.length():.0f} m) getekend. Vul de kenmerken in en sla op.')
        else:
            self.msg('Toevoegen mislukt.')

    # ------------------------------------------------ renumber / delete
    def renumber(self):
        feats = self.selected()
        if len(feats) != 1 or self.fidx(NR) < 0:
            self.msg('Selecteer precies één slootdeel om het Nr te wijzigen.')
            return
        f = feats[0]
        new, ok = QInputDialog.getText(self, 'Nr wijzigen', f'Nieuw Nr voor {f[NR]}:', text=str(f[NR]))
        new = (new or '').strip()
        if not ok or not new or new == str(f[NR]):
            return
        if new in self.all_nrs():
            if QMessageBox.question(self, 'Nr bestaat al', f'{new} bestaat al. Toch gebruiken?') != QMessageBox.StandardButton.Yes:
                return
        if not self.ensure_edit():
            return
        self.layer.beginEditCommand('Nr wijzigen')
        self.layer.changeAttributeValue(f.id(), self.fidx(NR), new)
        self.layer.endEditCommand()
        self.on_selection()
        self.msg(f'{f[NR]} heet nu {new}. Nog niet opgeslagen.')

    def delete(self):
        feats = self.selected()
        if not feats:
            self.msg('Selecteer eerst wat je wilt verwijderen.')
            return
        names = ', '.join(str(f[NR]) for f in feats) if self.fidx(NR) >= 0 else str(len(feats))
        question = f'Verwijderen: {names}?\n(Ongedaan maken kan tot je opslaat.)'
        if QMessageBox.question(self, 'Verwijderen', question) != QMessageBox.StandardButton.Yes:
            return
        if not self.ensure_edit():
            return
        self.layer.beginEditCommand('Verwijderen')
        for f in feats:
            self.layer.deleteFeature(f.id())
        self.layer.endEditCommand()
        self.canvas.refresh()
        self.msg(f'Verwijderd: {names}. Nog niet opgeslagen.')

    def msg(self, t):
        self.lbMsg.setText(t)

    def cleanup(self):
        if self.tool:
            self.canvas.unsetMapTool(self.tool)
            self.tool = None


class NatmaaienEditor:
    def __init__(self, iface):
        self.iface = iface
        self.dock = None
        self.action = None

    def initGui(self):
        icon = QIcon(os.path.join(os.path.dirname(__file__), 'icon.png'))
        self.action = QAction(icon, 'Natmaaien Editor', self.iface.mainWindow())
        self.action.setCheckable(True)
        self.action.toggled.connect(self.toggle)
        self.iface.addToolBarIcon(self.action)
        self.iface.addPluginToVectorMenu('Natmaaien', self.action)

    def toggle(self, on):
        if on:
            if self.dock is None:
                self.dock = EditorDock(self.iface)
                self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)
                self.dock.visibilityChanged.connect(lambda v: self.action.setChecked(v))
            self.dock.show()
            self.dock.pick_default_layer()
        elif self.dock:
            self.dock.hide()

    def unload(self):
        if self.dock:
            self.dock.cleanup()
            self.iface.removeDockWidget(self.dock)
            self.dock.deleteLater()
            self.dock = None
        if self.action:
            self.iface.removeToolBarIcon(self.action)
            self.iface.removePluginVectorMenu('Natmaaien', self.action)
