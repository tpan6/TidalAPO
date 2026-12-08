"""EQ panel: preset library, import, bypass, editable preamp, headroom/clip display."""

from __future__ import annotations

import math

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QGroupBox,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from tidalapo.audio.engine import EngineStatus
from tidalapo.eq import EqPreset, WidthType, analyse
from tidalapo.eq.model import GAIN_KINDS

from .level_meter import LevelMeter
from .widgets import FlowLayout

_OK = "color: #3fb950;"
_WARN = "color: #d29922; font-weight: bold;"
_BAD = "color: #f85149; font-weight: bold;"
NONE_LABEL = "(no preset)"


class EqPanel(QGroupBox):
    presetSelected = Signal(object)        # str | None
    importRequested = Signal()
    saveRequested = Signal()
    deleteRequested = Signal(str)
    bypassToggled = Signal(bool)
    preampChanged = Signal(float)
    filterToggled = Signal(int, bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("Equalizer (Equalizer APO compatible parametric EQ - processed inside the player)", parent)
        self._updating = False
        self._preset: EqPreset | None = None
        self._rate = 44100
        self._volume = 100.0

        self.combo = QComboBox()
        self.combo.setMinimumWidth(220)
        self.combo.currentIndexChanged.connect(self._combo_changed)
        self.import_btn = QPushButton("Import APO preset...")
        self.import_btn.clicked.connect(self.importRequested.emit)
        self.save_btn = QPushButton("Save as...")
        self.save_btn.clicked.connect(self.saveRequested.emit)
        self.delete_btn = QPushButton("Delete")
        self.delete_btn.clicked.connect(lambda: self._preset and self.deleteRequested.emit(self._preset.name))
        self.bypass = QCheckBox("Bypass EQ")
        self.bypass.toggled.connect(lambda v: None if self._updating else self.bypassToggled.emit(v))

        self.preamp = QDoubleSpinBox()
        self.preamp.setRange(-60.0, 20.0)
        self.preamp.setSingleStep(0.1)
        self.preamp.setDecimals(2)
        self.preamp.setSuffix(" dB")
        self.preamp.setKeyboardTracking(False)
        self.preamp.valueChanged.connect(lambda v: None if self._updating else self.preampChanged.emit(v))
        self.suggest_btn = QPushButton("Use suggested preamp")
        self.suggest_btn.clicked.connect(self._use_suggested)

        self.headroom = QLabel("-")
        self.headroom.setWordWrap(True)
        self.peak = QLabel("Post-EQ peak: -")
        self.peak.setWordWrap(True)
        self.meter = LevelMeter()

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["On", "Type", "Fc (Hz)", "Gain (dB)", "Width", "Notes"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.table.itemChanged.connect(self._item_changed)

        # rows wrap in narrow windows instead of running past the edge
        row1 = FlowLayout()
        row1.addWidget(QLabel("Preset:"))
        self.combo.setMinimumWidth(260)
        row1.addWidget(self.combo)
        row1.addWidget(self.import_btn)
        row1.addWidget(self.save_btn)
        row1.addWidget(self.delete_btn)
        row2 = FlowLayout()
        row2.addWidget(self.bypass)
        row2.addWidget(QLabel("Preamp:"))
        row2.addWidget(self.preamp)
        row2.addWidget(self.suggest_btn)
        lay = QVBoxLayout(self)
        lay.addLayout(row1)
        lay.addLayout(row2)
        lay.addWidget(self.headroom)
        lay.addWidget(self.peak)
        lay.addWidget(self.meter)
        lay.addWidget(self.table, 1)
        note = QLabel("Supported: Preamp, PK/PEQ/Modal, LS/LSC/HS/HSC (incl. 6/12 dB and x dB slopes), LP/HP/BP/NO/AP. "
                      "GraphicEQ, Convolution, Include, Copy/Channel routing, Delay, If/Eval are rejected at import - "
                      "this is not full Equalizer APO compatibility. Your Equalizer APO installation is never modified.")
        note.setWordWrap(True)
        note.setStyleSheet("color: gray;")
        lay.addWidget(note)

    # ---------------------------------------------------------------- inputs
    def set_presets(self, names: list[str], current: str | None) -> None:
        self._updating = True
        try:
            self.combo.clear()
            self.combo.addItem(NONE_LABEL, None)
            for n in names:
                self.combo.addItem(n, n)
            idx = self.combo.findData(current) if current else 0
            self.combo.setCurrentIndex(max(0, idx))
        finally:
            self._updating = False

    def set_preset(self, preset: EqPreset | None, enabled: bool) -> None:
        self._preset = preset
        self._updating = True
        try:
            self.bypass.setChecked(not enabled and preset is not None)
            self.bypass.setEnabled(preset is not None)
            self.preamp.setEnabled(preset is not None)
            self.suggest_btn.setEnabled(preset is not None)
            self.save_btn.setEnabled(preset is not None)
            self.delete_btn.setEnabled(preset is not None)
            self.preamp.setValue(preset.preamp_db if preset else 0.0)
            if preset is not None:
                idx = self.combo.findData(preset.name)
                if idx >= 0:
                    self.combo.setCurrentIndex(idx)
            self._fill_table()
        finally:
            self._updating = False
        self._refresh_headroom()

    def update_status(self, st: EngineStatus) -> None:
        self.meter.update_status(st)
        rate = st.eq_processing_rate or st.source.samplerate
        self._volume = st.volume
        if rate and rate != self._rate:
            self._rate = rate
            self._refresh_headroom()
        if st.eq_enabled and st.post_eq_peak_dbfs is not None and math.isfinite(st.post_eq_peak_dbfs):
            vol_db = 60.0 * math.log10(st.volume / 100.0) if st.volume > 0 else -math.inf
            tp = st.true_peak_dbfs
            if tp is not None and math.isfinite(tp):     # (the DAC also has to make the peaks between samples)
                worst, unit = max(tp, st.post_eq_peak_dbfs), "dBTP"
                text = (f"Post-EQ peak this track: {st.post_eq_peak_dbfs:+.2f} dBFS, true peak {tp:+.2f} dBTP "
                        f"(before volume); at output with volume {st.volume:.0f}%: {worst + vol_db:+.2f} {unit}")
            else:
                worst, unit = st.post_eq_peak_dbfs, "dBFS"
                text = (f"Post-EQ peak this track: {st.post_eq_peak_dbfs:+.2f} dBFS (before volume); "
                        f"at output with volume {st.volume:.0f}%: {worst + vol_db:+.2f} {unit}")
            at_out = worst + vol_db
            if at_out > 0.0:
                self.peak.setText(text + "  -> CLIPPING")
                self.peak.setStyleSheet(_BAD)
            elif at_out > -0.5:
                self.peak.setText(text + "  -> near full scale")
                self.peak.setStyleSheet(_WARN)
            else:
                self.peak.setText(text)
                self.peak.setStyleSheet(_OK)
        elif not st.eq_enabled:
            self.peak.setText("Post-EQ peak: EQ bypassed / no preset")
            self.peak.setStyleSheet("")

    # -------------------------------------------------------------- internals
    def _combo_changed(self, index: int) -> None:
        if not self._updating:
            self.presetSelected.emit(self.combo.itemData(index))

    def _fill_table(self) -> None:
        flts = self._preset.filters if self._preset else ()
        self.table.setRowCount(len(flts))
        for row, f in enumerate(flts):
            on = QTableWidgetItem()
            on.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            on.setCheckState(Qt.CheckState.Checked if f.enabled else Qt.CheckState.Unchecked)
            width = {WidthType.Q: f"Q {f.width:.4g}", WidthType.BW_OCT: f"BW {f.width:.4g} oct",
                     WidthType.SLOPE: f"S {f.width:.4g} ({f.width * 12:.3g} dB)"}[f.width_type]
            notes = []
            if f.corner_freq:
                notes.append(f"corner freq; designed at {f.design_freq_hz:.1f} Hz")
            cells = [on, QTableWidgetItem(f.apo_type or f.kind.value), QTableWidgetItem(f"{f.freq_hz:.6g}"),
                     QTableWidgetItem(f"{f.gain_db:+.2f}" if f.kind in GAIN_KINDS else "-"),
                     QTableWidgetItem(width), QTableWidgetItem("; ".join(notes))]
            for col, item in enumerate(cells):
                self.table.setItem(row, col, item)
        self.table.resizeColumnsToContents()

    def _item_changed(self, item: QTableWidgetItem) -> None:
        if self._updating or item.column() != 0:
            return
        self.filterToggled.emit(item.row(), item.checkState() == Qt.CheckState.Checked)

    def _refresh_headroom(self) -> None:
        if self._preset is None:
            self.headroom.setText("No EQ preset selected.")
            self.headroom.setStyleSheet("")
            return
        rep = analyse(self._preset, self._rate)
        text = rep.summary()
        for inactive in rep.inactive:
            text += f"\n  - {inactive.description}: {inactive.reason}"
        self.headroom.setText(text)
        self.headroom.setStyleSheet(_BAD if rep.clipping_risk else _OK)
        self._suggested = rep.suggested_preamp_db

    def _use_suggested(self) -> None:
        if self._preset is not None:
            rep = analyse(self._preset, self._rate)
            self.preamp.setValue(min(self._preset.preamp_db, rep.suggested_preamp_db))
