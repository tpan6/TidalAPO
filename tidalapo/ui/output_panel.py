"""Output device selection and requested-vs-confirmed output status."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from tidalapo.audio.engine import AudioDevice, DeviceState, EngineStatus, ExclusiveState, RateVerdict

_OK = "color: #3fb950; font-weight: bold;"
_WARN = "color: #d29922; font-weight: bold;"
_BAD = "color: #f85149; font-weight: bold;"


def _khz(rate: int | None) -> str:
    return f"{rate / 1000:g} kHz" if rate else "-"


class OutputPanel(QGroupBox):
    deviceSelected = Signal(str)
    exclusiveToggled = Signal(bool)
    resamplingToggled = Signal(bool)
    probeRequested = Signal()

    def __init__(self, ao: str, parent: QWidget | None = None) -> None:
        super().__init__("Output", parent)
        self.ao = ao
        self._updating = False
        self.device_combo = QComboBox()
        self.device_combo.setMinimumWidth(260)
        self.device_combo.currentIndexChanged.connect(self._device_changed)
        self.exclusive_box = QCheckBox("Exclusive mode (CoreAudio hog mode - the DAC follows each track's rate)"
                                       if ao == "coreaudio" else "WASAPI exclusive mode")
        self.exclusive_box.toggled.connect(lambda v: None if self._updating else self.exclusiveToggled.emit(v))
        self.resample_box = QCheckBox("Allow resampling fallback (output is then labelled RESAMPLED)")
        self.resample_box.setToolTip("Off (default): a track whose rate the DAC rejects in exclusive mode is stopped "
                                     "with an error.\nOn: mpv resamples it to a rate the DAC accepts; the status shows "
                                     "RESAMPLED.")
        self.resample_box.toggled.connect(lambda v: None if self._updating else self.resamplingToggled.emit(v))
        self.probe_btn = QPushButton("Device capabilities...")
        self.probe_btn.setToolTip("Ask Windows (IsFormatSupported, exclusive mode) which rates/formats each device accepts.")
        self.probe_btn.clicked.connect(self.probeRequested.emit)
        self.probe_btn.setEnabled(ao == "wasapi")

        top = QHBoxLayout()
        top.addWidget(QLabel("Device:"))
        top.addWidget(self.device_combo, 1)
        top.addWidget(self.probe_btn)

        self.lbl_requested = QLabel("-")
        self.lbl_stream = QLabel("-")
        self.lbl_source = QLabel("-")
        self.lbl_output = QLabel("-")
        self.lbl_exclusive = QLabel("-")
        self.lbl_rate = QLabel("-")
        self.lbl_processing = QLabel("-")
        self.lbl_device = QLabel("-")
        for lbl in (self.lbl_requested, self.lbl_stream, self.lbl_source, self.lbl_output, self.lbl_exclusive,
                    self.lbl_rate, self.lbl_processing, self.lbl_device):
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            lbl.setWordWrap(True)
        form = QFormLayout()
        form.addRow("Requested:", self.lbl_requested)
        form.addRow("Stream (provider):", self.lbl_stream)
        form.addRow("Source (decoded):", self.lbl_source)
        form.addRow("Output (negotiated):", self.lbl_output)
        form.addRow("Exclusive mode:", self.lbl_exclusive)
        form.addRow("Sample-rate check:", self.lbl_rate)
        form.addRow("Signal processing:", self.lbl_processing)
        form.addRow("Device:", self.lbl_device)

        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(self.exclusive_box)
        lay.addWidget(self.resample_box)
        lay.addLayout(form)
        if ao not in ("wasapi", "coreaudio"):
            dev = QLabel(f"Development mode: audio output '{ao}' - this is NOT WASAPI; exclusive mode cannot be confirmed.")
            dev.setStyleSheet(_WARN)
            dev.setWordWrap(True)
            lay.addWidget(dev)

    def _device_changed(self, index: int) -> None:
        if self._updating or index < 0:
            return
        self.deviceSelected.emit(self.device_combo.itemData(index))

    def set_devices(self, devices: list[AudioDevice], selected: str) -> None:
        self._updating = True
        try:
            self.device_combo.clear()
            names = [d.name for d in devices]
            if selected not in names:
                self.device_combo.addItem(f"(not connected) {selected}", selected)
            for d in devices:
                label = "System default device" if d.name == "auto" else d.description
                self.device_combo.addItem(label, d.name)
                self.device_combo.setItemData(self.device_combo.count() - 1, d.name, Qt.ItemDataRole.ToolTipRole)
            idx = self.device_combo.findData(selected)
            self.device_combo.setCurrentIndex(max(0, idx))
        finally:
            self._updating = False

    def set_requested(self, exclusive: bool, allow_resampling: bool) -> None:
        self._updating = True
        self.exclusive_box.setChecked(exclusive)
        self.resample_box.setChecked(allow_resampling)
        self._updating = False

    def update_status(self, st: EngineStatus) -> None:
        req = st.requested
        dev = self.device_combo.currentText() or req.device
        self.lbl_requested.setText(f"{dev} | exclusive {'ON' if req.exclusive else 'OFF'} | "
                                   f"resampling fallback {'ON' if req.allow_resampling else 'OFF'} | gapless {req.gapless}")
        info = st.stream_info
        self.lbl_stream.setText((f"{info.describe()} [{info.origin}{', ' + info.delivery if info.delivery else ''}]")
                                if info else "-")
        self.lbl_source.setText(st.source.describe())
        out = st.output.describe()
        if st.current_ao:
            out += f"  via {st.current_ao}"
        self.lbl_output.setText(out)

        ex_text, ex_style = {
            ExclusiveState.NOT_REQUESTED: ("not requested - SHARED mode: the Windows mixer resamples to the device's "
                                           "mix format and any system APO on this device (e.g. Equalizer APO) "
                                           "processes the signal in addition to TidalAPO's EQ", _WARN),
            ExclusiveState.REQUESTED: ("requested - output not open yet" if st.loaded else "requested (device is released while idle)", ""),
            ExclusiveState.CONFIRMED: ("CONFIRMED by WASAPI", _OK),
            ExclusiveState.UNCONFIRMED: ("requested, but not confirmed by the audio output", _WARN),
            ExclusiveState.SHARED: ("FAILED - WASAPI opened shared mode", _BAD),
            ExclusiveState.FAILED: ("FAILED - output could not be opened", _BAD),
        }[st.exclusive]
        self.lbl_exclusive.setText(ex_text + (f"\n{st.negotiation}" if st.negotiation else ""))
        self.lbl_exclusive.setStyleSheet(ex_style)

        src, outr = st.source.samplerate, st.output.samplerate
        rate_text, rate_style = {
            RateVerdict.PENDING: ("waiting for the output to open" if st.loaded else "idle - nothing playing", ""),
            RateVerdict.MATCHED: (f"MATCHED - output {_khz(outr)} = source {_khz(src)}", _OK),
            RateVerdict.RESAMPLED: (f"RESAMPLED {_khz(src)} -> {_khz(outr)} (fallback enabled)", _WARN),
            RateVerdict.BLOCKED: (f"BLOCKED - device offered {_khz(outr)} for a {_khz(src)} track", _BAD),
        }[st.rate]
        self.lbl_rate.setText(rate_text)
        self.lbl_rate.setStyleSheet(rate_style)

        proc = st.processing_summary if st.loaded else ("EQ armed (applies to the next track)" if st.eq_enabled else "-")
        if st.loaded and st.eq_enabled and st.eq_processing_rate:
            proc += f" - EQ coefficients computed for {_khz(st.eq_processing_rate)}"
        self.lbl_processing.setText(proc)

        dev_text = "OK" if st.device_state is DeviceState.OK else st.device_state.value.replace("_", " ").upper()
        self.lbl_device.setText(dev_text + (f" - {st.error}" if st.error else ""))
        self.lbl_device.setStyleSheet("" if not st.error else (_BAD if st.device_state is not DeviceState.OK
                                                               or st.rate is RateVerdict.BLOCKED else _WARN))


class TextDialog(QDialog):
    def __init__(self, title: str, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(820, 520)
        edit = QPlainTextEdit(text)
        edit.setReadOnly(True)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(edit)
        lay.addWidget(buttons)


def format_device_caps(devices) -> str:
    from tidalapo.audio.wasapi_probe import PROBE_RATES

    if not devices:
        return "No active playback devices reported by Windows."
    lines = ["Exclusive-mode formats reported by Windows (IAudioClient::IsFormatSupported).",
             "Read-only query: nothing was opened or changed.", ""]
    for d in devices:
        lines.append(d.friendly_name)
        lines.append(f"  mpv device: {d.mpv_name}")
        lines.append(f"  shared-mode mix format: {d.mix_format}")
        for r in PROBE_RATES:
            fmts = d.exclusive_formats.get(r, [])
            lines.append(f"  {r / 1000:>6g} kHz: {', '.join(fmts) if fmts else '- not supported -'}")
        lines += [f"  note: {e}" for e in d.errors]
        lines.append("")
    return "\n".join(lines)
