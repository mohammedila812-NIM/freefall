"""Settings dialog (7 tabs) mirroring FreefallApp/SettingsView.swift."""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import __version__, app_status
from ..app_notes import AppNotes, AppNotesError
from ..audio import local_speech
from ..capture.coord_calibrator import calibrated_coords_path, launch_calibrator, load_calibrated_points
from ..cli import _running_apps
from ..config import load_config
from . import autostart, speech
from .keystore import KEY_ACCOUNTS, KeyStore
from .settings_store import (
    PROVIDERS,
    GuiSettings,
    brain_log_path,
    gui_data_dir,
    provider_spec,
)
from .theme import INK_MUTED


class SettingsDialog(QDialog):
    """Multi-pane Windows settings window."""

    settings_changed = Signal()
    brain_settings_changed = Signal()
    shortcuts_changed = Signal(str, str)
    capture_changed = Signal()
    autostart_changed = Signal(bool)
    rerun_onboarding_requested = Signal()
    test_speech_requested = Signal()

    def __init__(self, settings: GuiSettings, keystore: KeyStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.keystore = keystore
        self.setWindowTitle("Freefall Settings")
        self.resize(720, 520)

        root = QHBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(12)

        self._nav = QListWidget()
        self._nav.setFixedWidth(156)
        for name in ("General", "Models & Keys", "Voice", "Safety", "Shortcuts", "Privacy", "About"):
            self._nav.addItem(name)

        self._stack = QStackedWidget()
        self._nav.currentRowChanged.connect(self._stack.setCurrentIndex)

        root.addWidget(self._nav)
        root.addWidget(self._stack, 1)

        self._build_general()
        self._build_models()
        self._build_voice()
        self._build_safety()
        self._build_shortcuts()
        self._build_privacy()
        self._build_about()

        self._nav.setCurrentRow(0)

    def _build_general(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)

        beh = QGroupBox("Behavior")
        form = QFormLayout(beh)
        self._mode_combo = QComboBox()
        for key, label in (("dry-run", "Dry-run"), ("background", "Background"), ("drive", "Drive"), ("guide", "Guide")):
            self._mode_combo.addItem(label, key)
        idx = max(0, self._mode_combo.findData(self.settings.mode))
        self._mode_combo.setCurrentIndex(idx)
        self._mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        form.addRow("Default mode:", self._mode_combo)

        self._autostart_chk = QCheckBox("Launch Freefall when signing in to Windows")
        self._autostart_chk.setChecked(autostart.is_enabled())
        self._autostart_chk.toggled.connect(self._on_autostart_toggled)
        form.addRow("Startup:", self._autostart_chk)

        self._autostart_status = QLabel("")
        self._autostart_status.setStyleSheet(f"color: {INK_MUTED}; font-size: 12px;")
        form.addRow("", self._autostart_status)
        lay.addWidget(beh)

        brain = QGroupBox("Brain")
        bform = QFormLayout(brain)
        self._auto_brain_chk = QCheckBox("Start the local brain automatically")
        self._auto_brain_chk.setChecked(self.settings.auto_start_brain)
        self._auto_brain_chk.toggled.connect(self._on_auto_brain_toggled)
        bform.addRow(self._auto_brain_chk)

        self._url_edit = QLineEdit(self.settings.brain_url)
        self._url_edit.editingFinished.connect(self._on_url_changed)
        bform.addRow("Brain URL:", self._url_edit)
        lay.addWidget(brain)

        ov_box = QGroupBox("Companion & Overlay")
        oform = QFormLayout(ov_box)
        self._buddy_chk = QCheckBox("Show floating Drop companion")
        self._buddy_chk.setChecked(self.settings.show_buddy)
        self._buddy_chk.toggled.connect(self._on_buddy_toggled)
        oform.addRow(self._buddy_chk)

        self._follow_chk = QCheckBox("Follow mouse pointer when idle")
        self._follow_chk.setChecked(self.settings.follow_cursor)
        self._follow_chk.toggled.connect(self._on_follow_toggled)
        oform.addRow(self._follow_chk)

        self._speed_combo = QComboBox()
        for sp_key, sp_lbl in (("slow", "Slow"), ("normal", "Normal"), ("fast", "Fast")):
            self._speed_combo.addItem(sp_lbl, sp_key)
        self._speed_combo.setCurrentIndex(max(0, self._speed_combo.findData(self.settings.buddy_speed)))
        self._speed_combo.currentIndexChanged.connect(self._on_speed_changed)
        oform.addRow("Glide speed:", self._speed_combo)

        self._draw_chk = QCheckBox("Allow on-screen drawings and annotations")
        self._draw_chk.setChecked(self.settings.drawing_on)
        self._draw_chk.toggled.connect(self._on_drawing_toggled)
        oform.addRow(self._draw_chk)

        self._draw_vis_chk = QCheckBox("Let the model see its own drawings in capture")
        self._draw_vis_chk.setChecked(self.settings.drawings_visible)
        self._draw_vis_chk.toggled.connect(self._on_drawings_vis_toggled)
        oform.addRow(self._draw_vis_chk)
        lay.addWidget(ov_box)

        setup_btn = QPushButton("Run onboarding again…")
        setup_btn.clicked.connect(self.rerun_onboarding_requested)
        lay.addWidget(setup_btn)
        lay.addStretch(1)
        self._stack.addWidget(page)

    def _build_models(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)

        model_box = QGroupBox("Planner Model")
        mform = QFormLayout(model_box)
        self._provider_combo = QComboBox()
        for p in PROVIDERS:
            self._provider_combo.addItem(p.name)
        self._provider_combo.setCurrentText(self.settings.provider)
        self._provider_combo.currentTextChanged.connect(self._on_provider_changed)
        mform.addRow("Provider:", self._provider_combo)

        self._model_edit = QLineEdit(self.settings.model)
        self._model_edit.editingFinished.connect(self._on_model_changed)
        mform.addRow("Model:", self._model_edit)
        lay.addWidget(model_box)

        keys_box = QGroupBox("API Keys (Windows Credential Manager)")
        kform = QFormLayout(keys_box)
        self._key_inputs: dict[str, QLineEdit] = {}
        self._key_badges: dict[str, QLabel] = {}
        for account in KEY_ACCOUNTS:
            row = QHBoxLayout()
            edit = QLineEdit()
            edit.setEchoMode(QLineEdit.EchoMode.Password)
            edit.setPlaceholderText("Paste new key…")
            badge = QLabel("Saved" if self.keystore.has(account) else "Not set")
            badge.setFixedWidth(64)
            badge.setStyleSheet(f"color: {INK_MUTED}; font-size: 12px;")
            save_b = QPushButton("Save")
            save_b.clicked.connect(lambda _=False, acc=account: self._save_key(acc))
            clr_b = QPushButton("Clear")
            clr_b.clicked.connect(lambda _=False, acc=account: self._clear_key(acc))
            row.addWidget(edit, 1)
            row.addWidget(badge)
            row.addWidget(save_b)
            row.addWidget(clr_b)
            self._key_inputs[account] = edit
            self._key_badges[account] = badge
            kform.addRow(account + ":", row)
        lay.addWidget(keys_box)
        lay.addStretch(1)
        self._stack.addWidget(page)

    def _build_voice(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)

        stt_box = QGroupBox("Speech-to-text")
        sform = QFormLayout(stt_box)

        self._voice_local_chk = QCheckBox("Use local Whisper server only (127.0.0.1)")
        self._voice_local_chk.setChecked(self.settings.voice_local)
        self._voice_local_chk.toggled.connect(self._on_voice_local_toggled)
        sform.addRow(self._voice_local_chk)

        self._speech_model_combo = QComboBox()
        self._speech_model_combo.addItem("None (use hosted or local Whisper server)", "")
        for spec in local_speech.MODELS:
            status = "installed" if local_speech.installed(spec) else "not downloaded"
            self._speech_model_combo.addItem(f"{spec} ({status})", spec)
        sidx = max(0, self._speech_model_combo.findData(self.settings.speech_model))
        self._speech_model_combo.setCurrentIndex(sidx)
        self._speech_model_combo.currentIndexChanged.connect(self._on_speech_model_changed)
        sform.addRow("On-device model:", self._speech_model_combo)

        self._lang_edit = QLineEdit(self.settings.voice_language)
        self._lang_edit.setPlaceholderText("auto (or en, fr, es, de, ar, ja…)")
        self._lang_edit.editingFinished.connect(self._on_lang_changed)
        sform.addRow("Spoken language:", self._lang_edit)
        lay.addWidget(stt_box)

        tts_box = QGroupBox("Spoken replies (Windows SAPI / OpenAI)")
        tform = QFormLayout(tts_box)
        self._tts_chk = QCheckBox("Speak answers aloud")
        self._tts_chk.setChecked(self.settings.voice_on)
        self._tts_chk.toggled.connect(self._on_tts_toggled)
        tform.addRow(self._tts_chk)

        self._voice_engine_combo = QComboBox()
        self._voice_engine_combo.addItem("On this PC (Windows SAPI)", "system")
        self._voice_engine_combo.addItem("OpenAI (cloud, gpt-4o-mini-tts)", "openai")
        eidx = max(0, self._voice_engine_combo.findData(self.settings.voice_engine))
        self._voice_engine_combo.setCurrentIndex(eidx)
        self._voice_engine_combo.currentIndexChanged.connect(self._on_voice_engine_changed)
        tform.addRow("Voice engine:", self._voice_engine_combo)

        self._voice_name_combo = QComboBox()
        self._populate_voice_names()
        self._voice_name_combo.currentIndexChanged.connect(self._on_voice_name_changed)
        tform.addRow("Voice:", self._voice_name_combo)

        self._rate_slider = QSlider(Qt.Orientation.Horizontal)
        self._rate_slider.setRange(0, 100)
        self._rate_slider.setValue(int(self.settings.voice_rate * 100))
        self._rate_slider.valueChanged.connect(self._on_rate_changed)
        tform.addRow("Speech rate:", self._rate_slider)

        self._test_tts_btn = QPushButton("Play a test reply")
        self._test_tts_btn.clicked.connect(self.test_speech_requested)
        tform.addRow("", self._test_tts_btn)
        self._sync_tts_controls()
        lay.addWidget(tts_box)
        lay.addStretch(1)
        self._stack.addWidget(page)

    def _build_safety(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)
        box = QGroupBox("Safety Controls")
        form = QFormLayout(box)

        self._confirm_chk = QCheckBox("Ask before sending, deleting, paying, or entering passwords")
        self._confirm_chk.setChecked(self.settings.confirm_risky)
        self._confirm_chk.toggled.connect(self._on_confirm_toggled)
        form.addRow(self._confirm_chk)

        self._countdown_spin = QSpinBox()
        self._countdown_spin.setRange(3, 60)
        self._countdown_spin.setSuffix(" s")
        self._countdown_spin.setValue(self.settings.countdown)
        self._countdown_spin.valueChanged.connect(self._on_countdown_changed)
        form.addRow("Confirmation timeout:", self._countdown_spin)

        self._turbo_chk = QCheckBox(
            "Turbo mode (decide autonomously; only guard deletes, payments & passwords)"
        )
        self._turbo_chk.setChecked(self.settings.turbo)
        self._turbo_chk.toggled.connect(self._on_turbo_toggled)
        form.addRow("Autonomy:", self._turbo_chk)

        self._drive_chk = QCheckBox("Allow Drive mode (controls real mouse and keyboard)")
        self._drive_chk.setChecked(self.settings.drive_consent)
        self._drive_chk.toggled.connect(self._on_drive_toggled)
        form.addRow(self._drive_chk)

        self._tol_combo = QComboBox()
        self._tol_combo.addItem("Standard", "standard")
        self._tol_combo.addItem("Assistive (tolerant of small pointer drift)", "assistive")
        tidx = max(0, self._tol_combo.findData(self.settings.pointer_tolerance))
        self._tol_combo.setCurrentIndex(tidx)
        self._tol_combo.currentIndexChanged.connect(self._on_tol_changed)
        form.addRow("Pointer tolerance:", self._tol_combo)

        form.addRow("Emergency stop:", QLabel("Esc twice within 1 second (always active)"))
        lay.addWidget(box)

        timing_box = QGroupBox("Timing, Visual Verification & Accuracy")
        tform = QFormLayout(timing_box)

        self._min_wait_spin = QSpinBox()
        self._min_wait_spin.setRange(0, 2000)
        self._min_wait_spin.setSingleStep(50)
        self._min_wait_spin.setSuffix(" ms")
        self._min_wait_spin.setValue(self.settings.min_click_wait_ms)
        self._min_wait_spin.valueChanged.connect(self._on_min_wait_changed)
        tform.addRow("Minimum wait per click:", self._min_wait_spin)

        self._app_waits_edit = QLineEdit(self.settings.custom_app_waits)
        self._app_waits_edit.setPlaceholderText("chrome.exe=400, msedge.exe=400, explorer.exe=300")
        self._app_waits_edit.editingFinished.connect(self._on_app_waits_changed)
        tform.addRow("Custom app/process waits:", self._app_waits_edit)

        self._visual_chk = QCheckBox("Verify clicks & completion visually (multimodal step check)")
        self._visual_chk.setChecked(self.settings.visual_checks)
        self._visual_chk.toggled.connect(self._on_visual_checks_toggled)
        tform.addRow(self._visual_chk)

        self._snap_chk = QCheckBox("Snap clicks to UI control center (Windows UIA)")
        self._snap_chk.setChecked(self.settings.uia_click_snap)
        self._snap_chk.toggled.connect(self._on_uia_snap_toggled)
        tform.addRow(self._snap_chk)

        self._edge_combo = QComboBox()
        self._edge_combo.addItem("1920 px (Native 1:1 sharpness)", 1920)
        self._edge_combo.addItem("1280 px (Fast)", 1280)
        eidx = max(0, self._edge_combo.findData(self.settings.capture_max_edge))
        self._edge_combo.setCurrentIndex(eidx)
        self._edge_combo.currentIndexChanged.connect(self._on_max_edge_changed)
        tform.addRow("Capture precision:", self._edge_combo)

        cal_row = QHBoxLayout()
        cal_btn = QPushButton("Calibrate Coordinates (screen-coord-tool)…")
        cal_btn.clicked.connect(self._on_calibrate_clicked)
        cal_pins = len(load_calibrated_points())
        self._cal_status = QLabel(
            f"{cal_pins} pinned landmark(s)" if cal_pins else f"Optional ({calibrated_coords_path().name})"
        )
        self._cal_status.setStyleSheet(f"color: {INK_MUTED}; font-size: 12px;")
        cal_row.addWidget(cal_btn)
        cal_row.addWidget(self._cal_status, 1)
        tform.addRow("Coordinate tool:", cal_row)

        lay.addWidget(timing_box)
        lay.addStretch(1)
        self._stack.addWidget(page)

    def _build_shortcuts(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)
        box = QGroupBox("Global Windows Hotkeys")
        form = QFormLayout(box)

        self._talk_edit = QLineEdit(self.settings.talk_shortcut)
        self._open_edit = QLineEdit(self.settings.open_shortcut)
        form.addRow("Push-to-talk shortcut:", self._talk_edit)
        form.addRow("Toggle popover shortcut:", self._open_edit)

        apply_btn = QPushButton("Apply Shortcuts")
        apply_btn.setProperty("primary", True)
        apply_btn.clicked.connect(self._apply_shortcuts)
        form.addRow("", apply_btn)

        self._shortcut_status = QLabel("Example formats: Ctrl+Space, Ctrl+Shift+Space, Ctrl+Alt+Space, F8")
        self._shortcut_status.setWordWrap(True)
        self._shortcut_status.setStyleSheet(f"color: {INK_MUTED}; font-size: 12px;")
        form.addRow("", self._shortcut_status)
        lay.addWidget(box)
        lay.addStretch(1)
        self._stack.addWidget(page)

    def _build_privacy(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)

        cap_box = QGroupBox("Screen Sharing")
        cform = QFormLayout(cap_box)
        self._cap_combo = QComboBox()
        self._cap_combo.addItem("Whole screen", "screen")
        self._cap_combo.addItem("Private mode (one app only)", "app")
        self._cap_combo.setCurrentIndex(1 if self.settings.capture_mode == "app" else 0)
        self._cap_combo.currentIndexChanged.connect(self._on_cap_changed)
        cform.addRow("Scope:", self._cap_combo)

        arow = QHBoxLayout()
        self._priv_app_combo = QComboBox()
        self._priv_app_combo.setEditable(True)
        self._refresh_priv_apps()
        self._priv_app_combo.setCurrentText(self.settings.private_app)
        self._priv_app_combo.currentTextChanged.connect(self._on_priv_app_changed)
        ref = QPushButton("Refresh")
        ref.clicked.connect(self._refresh_priv_apps)
        arow.addWidget(self._priv_app_combo, 1)
        arow.addWidget(ref)
        cform.addRow("Private app:", arow)
        lay.addWidget(cap_box)

        notes_box = QGroupBox("Per-App Notes")
        nlay = QVBoxLayout(notes_box)
        self._notes_list = QListWidget()
        self._notes_list.setMaximumHeight(120)
        nlay.addWidget(self._notes_list)
        add_row = QHBoxLayout()
        self._note_app = QLineEdit()
        self._note_app.setPlaceholderText("App name (e.g. Outlook)")
        self._note_text = QLineEdit()
        self._note_text.setPlaceholderText("Instruction for that app…")
        add_b = QPushButton("Add")
        add_b.clicked.connect(self._add_note)
        clr_b = QPushButton("Clear All")
        clr_b.clicked.connect(self._clear_notes)
        add_row.addWidget(self._note_app, 1)
        add_row.addWidget(self._note_text, 2)
        add_row.addWidget(add_b)
        add_row.addWidget(clr_b)
        nlay.addLayout(add_row)
        self._notes_err = QLabel("")
        self._notes_err.setStyleSheet(f"color: {INK_MUTED}; font-size: 12px;")
        nlay.addWidget(self._notes_err)
        lay.addWidget(notes_box)
        self._reload_notes()
        lay.addStretch(1)
        self._stack.addWidget(page)

    def _build_about(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)
        box = QGroupBox("Freefall for Windows")
        form = QFormLayout(box)
        form.addRow("Version:", QLabel(__version__))
        form.addRow("Data folder:", QLabel(str(gui_data_dir())))
        form.addRow("Brain log:", QLabel(str(brain_log_path())))
        form.addRow("Readiness file:", QLabel(str(app_status.status_path())))

        btns = QHBoxLayout()
        open_data = QPushButton("Open Data Folder")
        open_data.clicked.connect(lambda: self._open_dir(gui_data_dir()))
        open_logs = QPushButton("Open Logs Folder")
        open_logs.clicked.connect(lambda: self._open_dir(brain_log_path().parent))
        btns.addWidget(open_data)
        btns.addWidget(open_logs)
        btns.addStretch(1)
        form.addRow("", btns)
        lay.addWidget(box)
        lay.addStretch(1)
        self._stack.addWidget(page)

    def _open_dir(self, path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        if hasattr(os, "startfile"):
            os.startfile(str(path))

    def _on_mode_changed(self) -> None:
        self.settings.mode = str(self._mode_combo.currentData())
        self.settings.save()
        self.settings_changed.emit()

    def _on_autostart_toggled(self, checked: bool) -> None:
        ok, err = autostart.set_enabled(checked)
        self._autostart_status.setText(err or ("Enabled at Windows sign-in." if checked else "Disabled."))
        if not ok:
            self._autostart_chk.blockSignals(True)
            self._autostart_chk.setChecked(not checked)
            self._autostart_chk.blockSignals(False)
            return
        self.autostart_changed.emit(checked)

    def _on_auto_brain_toggled(self, checked: bool) -> None:
        self.settings.auto_start_brain = checked
        self.settings.save()
        self.brain_settings_changed.emit()

    def _on_url_changed(self) -> None:
        val = self._url_edit.text().strip()
        if val and val != self.settings.brain_url:
            self.settings.brain_url = val
            self.settings.save()
            self.brain_settings_changed.emit()

    def _on_provider_changed(self, name: str) -> None:
        self.settings.provider = name
        self.settings.model = provider_spec(name).default_model
        self._model_edit.setText(self.settings.model)
        self.settings.save()
        self.brain_settings_changed.emit()

    def _on_model_changed(self) -> None:
        self.settings.model = self._model_edit.text().strip() or provider_spec(self.settings.provider).default_model
        self.settings.save()
        self.brain_settings_changed.emit()

    def _save_key(self, account: str) -> None:
        val = self._key_inputs[account].text().strip()
        if not val:
            return
        self.keystore.set(account, val)
        self._key_inputs[account].clear()
        self._key_badges[account].setText("Saved")
        self.brain_settings_changed.emit()

    def _clear_key(self, account: str) -> None:
        self.keystore.delete(account)
        self._key_badges[account].setText("Not set")
        self.brain_settings_changed.emit()

    def _on_voice_local_toggled(self, checked: bool) -> None:
        self.settings.voice_local = checked
        self.settings.save()
        self.brain_settings_changed.emit()

    def _on_speech_model_changed(self) -> None:
        self.settings.speech_model = str(self._speech_model_combo.currentData() or "")
        self.settings.save()
        self.brain_settings_changed.emit()

    def _on_lang_changed(self) -> None:
        self.settings.voice_language = self._lang_edit.text().strip()
        self.settings.save()
        self.brain_settings_changed.emit()

    def _sync_tts_controls(self) -> None:
        on = self.settings.voice_on
        self._voice_engine_combo.setEnabled(on)
        self._voice_name_combo.setEnabled(on)
        self._rate_slider.setEnabled(on)
        self._test_tts_btn.setEnabled(on)

    def _populate_voice_names(self) -> None:
        self._voice_name_combo.blockSignals(True)
        self._voice_name_combo.clear()
        self._voice_name_combo.addItem("Default", "")
        if self.settings.voice_engine == "openai":
            for v in speech.CLOUD_VOICES:
                self._voice_name_combo.addItem(v.capitalize(), v)
        else:
            for vid, desc in speech.list_sapi_voices():
                self._voice_name_combo.addItem(desc, vid)
        vidx = max(0, self._voice_name_combo.findData(self.settings.voice_name))
        self._voice_name_combo.setCurrentIndex(vidx)
        self._voice_name_combo.blockSignals(False)

    def _on_buddy_toggled(self, checked: bool) -> None:
        self.settings.show_buddy = checked
        self.settings.save()
        self.settings_changed.emit()

    def _on_follow_toggled(self, checked: bool) -> None:
        self.settings.follow_cursor = checked
        self.settings.save()
        self.settings_changed.emit()

    def _on_speed_changed(self) -> None:
        self.settings.buddy_speed = str(self._speed_combo.currentData() or "normal")
        self.settings.save()
        self.settings_changed.emit()

    def _on_drawing_toggled(self, checked: bool) -> None:
        self.settings.drawing_on = checked
        self.settings.save()
        self.capture_changed.emit()

    def _on_drawings_vis_toggled(self, checked: bool) -> None:
        self.settings.drawings_visible = checked
        self.settings.save()
        self.capture_changed.emit()

    def _on_tts_toggled(self, checked: bool) -> None:
        self.settings.voice_on = checked
        self.settings.save()
        self._sync_tts_controls()
        self.settings_changed.emit()

    def _on_voice_engine_changed(self) -> None:
        self.settings.voice_engine = str(self._voice_engine_combo.currentData() or "system")
        self.settings.voice_name = ""
        self.settings.save()
        self._populate_voice_names()
        self.settings_changed.emit()

    def _on_voice_name_changed(self) -> None:
        self.settings.voice_name = str(self._voice_name_combo.currentData() or "")
        self.settings.save()
        self.settings_changed.emit()

    def _on_rate_changed(self, value: int) -> None:
        self.settings.voice_rate = value / 100.0
        self.settings.save()
        self.settings_changed.emit()

    def _on_confirm_toggled(self, checked: bool) -> None:
        self.settings.confirm_risky = checked
        self.settings.save()
        self.capture_changed.emit()

    def _on_countdown_changed(self, value: int) -> None:
        self.settings.countdown = value
        self.settings.save()
        self.settings_changed.emit()

    def _on_turbo_toggled(self, checked: bool) -> None:
        self.settings.turbo = checked
        self.settings.save()
        self.settings_changed.emit()
        self.capture_changed.emit()

    def _on_drive_toggled(self, checked: bool) -> None:
        self.settings.drive_consent = checked
        self.settings.save()
        self.capture_changed.emit()

    def _on_tol_changed(self) -> None:
        self.settings.pointer_tolerance = str(self._tol_combo.currentData())
        self.settings.save()
        self.capture_changed.emit()

    def _on_min_wait_changed(self, value: int) -> None:
        self.settings.min_click_wait_ms = int(value)
        self.settings.save()
        self.capture_changed.emit()

    def _on_app_waits_changed(self) -> None:
        self.settings.custom_app_waits = self._app_waits_edit.text().strip()
        self.settings.save()
        self.capture_changed.emit()

    def _on_visual_checks_toggled(self, checked: bool) -> None:
        self.settings.visual_checks = checked
        self.settings.save()
        self.brain_settings_changed.emit()

    def _on_uia_snap_toggled(self, checked: bool) -> None:
        self.settings.uia_click_snap = checked
        self.settings.save()
        self.capture_changed.emit()

    def _on_max_edge_changed(self) -> None:
        self.settings.capture_max_edge = int(self._edge_combo.currentData() or 1920)
        self.settings.save()
        self.capture_changed.emit()

    def _on_calibrate_clicked(self) -> None:
        _ok, msg = launch_calibrator()
        self._cal_status.setText(msg)

    def _apply_shortcuts(self) -> None:
        talk = self._talk_edit.text().strip() or "Ctrl+Space"
        open_k = self._open_edit.text().strip() or "Ctrl+Alt+Space"
        self.shortcuts_changed.emit(talk, open_k)

    def set_shortcut_feedback(self, talk: str, problem: str | None) -> None:
        self._talk_edit.setText(talk)
        self._shortcut_status.setText(problem or f"Active: {talk} (talk), {self._open_edit.text().strip()} (popover)")

    def _refresh_priv_apps(self) -> None:
        cur = self.settings.private_app
        self._priv_app_combo.blockSignals(True)
        self._priv_app_combo.clear()
        seen = set()
        for exe, title in _running_apps():
            name = exe or title
            if name and name not in seen:
                seen.add(name)
                self._priv_app_combo.addItem(name)
        if cur:
            self._priv_app_combo.setCurrentText(cur)
        self._priv_app_combo.blockSignals(False)

    def _on_cap_changed(self) -> None:
        self.settings.capture_mode = str(self._cap_combo.currentData())
        self.settings.save()
        self.capture_changed.emit()

    def _on_priv_app_changed(self, text: str) -> None:
        self.settings.private_app = text.strip()
        self.settings.save()
        if self.settings.capture_mode == "app":
            self.capture_changed.emit()

    def _notes_store(self) -> AppNotes:
        cfg = load_config()
        return AppNotes.in_data_dir(cfg.data_dir)

    def _reload_notes(self) -> None:
        self._notes_list.clear()
        try:
            all_notes = self._notes_store().all()
            for app, lines in all_notes.items():
                for line in lines:
                    self._notes_list.addItem(f"{app}: {line}")
            self._notes_err.setText("")
        except AppNotesError as exc:
            self._notes_err.setText(str(exc))

    def _add_note(self) -> None:
        app = self._note_app.text().strip()
        text = self._note_text.text().strip()
        if not app or not text:
            return
        try:
            self._notes_store().add(app, text)
            self._note_text.clear()
            self._reload_notes()
        except AppNotesError as exc:
            self._notes_err.setText(str(exc))

    def _clear_notes(self) -> None:
        try:
            self._notes_store().clear()
            self._reload_notes()
        except AppNotesError as exc:
            self._notes_err.setText(str(exc))
