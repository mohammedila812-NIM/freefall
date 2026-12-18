"""4-step Windows onboarding wizard mirroring OnboardingView.swift."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..cli import _running_apps
from .keystore import KeyStore
from .settings_store import (
    PROVIDERS,
    GuiSettings,
    check_uia_trusted,
    compute_recipients,
    disclosure_summary,
    provider_spec,
)
from .theme import BORDER, CANOPY, INK_MUTED, SURFACE_SUBTLE


class OnboardingWindow(QDialog):
    """First-run wizard: First look -> Model & Key -> Consent -> Windows readiness & practice."""

    first_look_requested = Signal()
    practice_requested = Signal()
    settings_updated = Signal()
    disclosure_accepted_signal = Signal()
    autostart_toggled = Signal(bool)
    finished_onboarding = Signal()

    def __init__(self, settings: GuiSettings, keystore: KeyStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.keystore = keystore
        self.setWindowTitle("Welcome to Freefall")
        self.resize(680, 580)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 18)
        root.setSpacing(12)

        # Step indicator bar
        self._step_labels: list[QLabel] = []
        bar = QHBoxLayout()
        for idx, name in enumerate(("1. First look", "2. Model & Key", "3. Privacy", "4. Ready")):
            lbl = QLabel(name)
            lbl.setStyleSheet(f"padding: 4px 10px; border-radius: 12px; background: {SURFACE_SUBTLE};")
            self._step_labels.append(lbl)
            bar.addWidget(lbl)
        bar.addStretch(1)
        root.addLayout(bar)

        self._stack = QStackedWidget()
        root.addWidget(self._stack, 1)

        self._build_step0_first_look()
        self._build_step1_model()
        self._build_step2_privacy()
        self._build_step3_ready()

        # Footer nav
        nav = QHBoxLayout()
        self._back_btn = QPushButton("Back")
        self._back_btn.clicked.connect(self._go_back)
        self._next_btn = QPushButton("Continue")
        self._next_btn.setProperty("primary", True)
        self._next_btn.clicked.connect(self._go_next)
        nav.addWidget(self._back_btn)
        nav.addStretch(1)
        nav.addWidget(self._next_btn)
        root.addLayout(nav)

        self.go_to(max(0, min(3, settings.onboarding_step)))

    def _build_step0_first_look(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setSpacing(12)
        lay.addWidget(QLabel("<h2>Talk, it clicks.</h2>"))
        desc = QLabel(
            "Freefall watches your screen and runs actions line by line while asking before "
            "anything irreversible (sending, deleting, paying, or entering passwords).\n\n"
            "Try 'See it work first' below: it runs 'scroll down' as a dry run with the offline Demo model. "
            "No API key, no screen capture, and nothing leaves your PC."
        )
        desc.setWordWrap(True)
        lay.addWidget(desc)

        self._first_look_btn = QPushButton("See it work first (Dry-run)")
        self._first_look_btn.setProperty("primary", True)
        self._first_look_btn.clicked.connect(self._trigger_first_look)
        self._first_look_status = QLabel("")
        self._first_look_status.setWordWrap(True)
        self._first_look_status.setStyleSheet(f"color: {INK_MUTED};")
        lay.addWidget(self._first_look_btn)
        lay.addWidget(self._first_look_status)
        lay.addStretch(1)
        self._stack.addWidget(page)

    def _build_step1_model(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setSpacing(10)
        lay.addWidget(QLabel("<h2>Pick a model</h2>"))
        lay.addWidget(QLabel("Keys are stored in Windows Credential Manager (never in files or logs)."))

        row = QHBoxLayout()
        row.addWidget(QLabel("Provider:"))
        self._provider_combo = QComboBox()
        for p in PROVIDERS:
            self._provider_combo.addItem(p.name)
        self._provider_combo.setCurrentText(self.settings.provider)
        self._provider_combo.currentTextChanged.connect(self._on_provider_changed)
        row.addWidget(self._provider_combo, 1)
        lay.addLayout(row)

        mrow = QHBoxLayout()
        mrow.addWidget(QLabel("Model:"))
        self._model_edit = QLineEdit(self.settings.model)
        self._model_edit.editingFinished.connect(self._save_model_field)
        mrow.addWidget(self._model_edit, 1)
        lay.addLayout(mrow)

        self._key_hint = QLabel("")
        self._key_hint.setWordWrap(True)
        self._key_hint.setStyleSheet(f"color: {INK_MUTED}; font-size: 12px;")
        lay.addWidget(self._key_hint)

        self._key_frame = QFrame()
        k_lay = QHBoxLayout(self._key_frame)
        k_lay.setContentsMargins(0, 0, 0, 0)
        self._key_edit = QLineEdit()
        self._key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self._key_edit.setPlaceholderText("Paste API key…")
        save_key_btn = QPushButton("Save Key")
        save_key_btn.setProperty("primary", True)
        save_key_btn.clicked.connect(self._save_key)
        clear_key_btn = QPushButton("Clear")
        clear_key_btn.clicked.connect(self._clear_key)
        k_lay.addWidget(self._key_edit, 1)
        k_lay.addWidget(save_key_btn)
        k_lay.addWidget(clear_key_btn)
        lay.addWidget(self._key_frame)

        self._key_status = QLabel("")
        self._key_status.setStyleSheet(f"color: {INK_MUTED}; font-size: 12px;")
        lay.addWidget(self._key_status)
        lay.addStretch(1)
        self._stack.addWidget(page)
        self._refresh_model_step()

    def _build_step2_privacy(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setSpacing(10)
        lay.addWidget(QLabel("<h2>What leaves your PC</h2>"))

        self._scope_combo = QComboBox()
        self._scope_combo.addItem("Whole screen (default)", "screen")
        self._scope_combo.addItem("Private mode (one app only)", "app")
        self._scope_combo.setCurrentIndex(1 if self.settings.capture_mode == "app" else 0)
        self._scope_combo.currentIndexChanged.connect(self._on_scope_changed)
        lay.addWidget(QLabel("Capture scope:"))
        lay.addWidget(self._scope_combo)

        self._app_row = QWidget()
        arow = QHBoxLayout(self._app_row)
        arow.setContentsMargins(0, 0, 0, 0)
        self._app_combo = QComboBox()
        self._app_combo.setEditable(True)
        self._app_combo.currentTextChanged.connect(self._on_private_app_changed)
        refresh_btn = QPushButton("Refresh Apps")
        refresh_btn.clicked.connect(self._refresh_apps)
        arow.addWidget(QLabel("App:"))
        arow.addWidget(self._app_combo, 1)
        arow.addWidget(refresh_btn)
        lay.addWidget(self._app_row)

        self._disclosure_box = QLabel("")
        self._disclosure_box.setWordWrap(True)
        self._disclosure_box.setStyleSheet(
            f"background: {SURFACE_SUBTLE}; border: 1px solid {BORDER}; border-radius: 8px; padding: 12px;"
        )
        lay.addWidget(self._disclosure_box)
        lay.addStretch(1)
        self._stack.addWidget(page)
        self._refresh_apps()
        self._refresh_privacy_step()

    def _build_step3_ready(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setSpacing(10)
        lay.addWidget(QLabel("<h2>Ready on Windows</h2>"))

        self._checks_label = QLabel("")
        self._checks_label.setWordWrap(True)
        self._checks_label.setStyleSheet(
            f"background: {SURFACE_SUBTLE}; border: 1px solid {BORDER}; border-radius: 8px; padding: 12px;"
        )
        lay.addWidget(self._checks_label)

        self._autostart_chk = QCheckBox("Launch Freefall automatically when I sign in to Windows")
        self._autostart_chk.toggled.connect(self.autostart_toggled)
        lay.addWidget(self._autostart_chk)

        self._practice_btn = QPushButton("Run a Dry-Run Practice")
        self._practice_btn.clicked.connect(self.practice_requested)
        self._practice_status = QLabel("")
        self._practice_status.setWordWrap(True)
        self._practice_status.setStyleSheet(f"color: {INK_MUTED};")
        lay.addWidget(self._practice_btn)
        lay.addWidget(self._practice_status)
        lay.addStretch(1)
        self._stack.addWidget(page)

    def _trigger_first_look(self) -> None:
        self._first_look_status.setText("Running dry-run 'scroll down'…")
        self.first_look_requested.emit()

    def set_first_look_result(self, text: str) -> None:
        self._first_look_status.setText(text)

    def set_practice_result(self, text: str) -> None:
        self._practice_status.setText(text)

    def set_autostart_checked(self, checked: bool) -> None:
        self._autostart_chk.blockSignals(True)
        self._autostart_chk.setChecked(checked)
        self._autostart_chk.blockSignals(False)

    def _on_provider_changed(self, name: str) -> None:
        self.settings.provider = name
        self.settings.model = provider_spec(name).default_model
        self._model_edit.setText(self.settings.model)
        self.settings.save()
        self._refresh_model_step()
        self._refresh_privacy_step()
        self.settings_updated.emit()

    def _save_model_field(self) -> None:
        self.settings.model = self._model_edit.text().strip() or provider_spec(self.settings.provider).default_model
        self.settings.save()
        self.settings_updated.emit()

    def _save_key(self) -> None:
        spec = provider_spec(self.settings.provider)
        if not spec.key_account:
            return
        val = self._key_edit.text().strip()
        if not val:
            return
        self.keystore.set(spec.key_account, val)
        self._key_edit.clear()
        self._refresh_model_step()
        self.settings_updated.emit()

    def _clear_key(self) -> None:
        spec = provider_spec(self.settings.provider)
        if spec.key_account:
            self.keystore.delete(spec.key_account)
            self._refresh_model_step()
            self.settings_updated.emit()

    def _refresh_model_step(self) -> None:
        spec = provider_spec(self.settings.provider)
        self._key_hint.setText(spec.key_hint)
        needs_key = spec.key_account is not None
        self._key_frame.setVisible(needs_key)
        if spec.key_account:
            saved = self.keystore.has(spec.key_account)
            self._key_status.setText(
                f"{spec.key_account}: saved in Windows Credential Manager"
                if saved
                else f"{spec.key_account}: not saved yet"
            )
        else:
            self._key_status.setText("No API key required for this option.")

    def _refresh_apps(self) -> None:
        current = self.settings.private_app
        self._app_combo.blockSignals(True)
        self._app_combo.clear()
        seen = set()
        for exe, title in _running_apps():
            name = exe or title
            if name and name not in seen:
                seen.add(name)
                self._app_combo.addItem(name)
        if current:
            self._app_combo.setCurrentText(current)
        self._app_combo.blockSignals(False)

    def _on_scope_changed(self) -> None:
        self.settings.capture_mode = str(self._scope_combo.currentData())
        self.settings.save()
        self._refresh_privacy_step()
        self.settings_updated.emit()

    def _on_private_app_changed(self, text: str) -> None:
        self.settings.private_app = text.strip()
        self.settings.save()
        self._refresh_privacy_step()

    def _refresh_privacy_step(self) -> None:
        is_app = self.settings.capture_mode == "app"
        self._app_row.setVisible(is_app)
        rec = compute_recipients(self.settings, openai_key_saved=self.keystore.has("OPENAI_API_KEY"))
        summary = disclosure_summary(
            rec,
            capture_mode=self.settings.capture_mode,
            target_app=self.settings.private_app,
        )
        self._disclosure_box.setText(
            summary
            + "\n\nPassword fields are never read, and Freefall asks before sending, deleting, paying, or entering passwords."
        )
        if self._stack.currentIndex() == 2:
            self._next_btn.setEnabled(not (is_app and not self.settings.private_app))

    def refresh_readiness_checks(self, *, hotkey_problem: str | None = None) -> None:
        try:
            import mss  # noqa: F401

            screen_txt = "ok (mss)"
        except Exception as exc:
            screen_txt = f"unavailable ({exc})"
        uia_txt = "ok (Windows UI Automation)" if check_uia_trusted() else "unavailable"
        try:
            import sounddevice  # noqa: F401

            mic_txt = "ok (sounddevice)"
        except ImportError:
            mic_txt = "optional (install freefall[voice] for mic; typing always works)"
        hk_txt = hotkey_problem or f"ok ({self.settings.talk_shortcut})"
        self._checks_label.setText(
            f"Screen capture: {screen_txt}\n"
            f"Accessibility (UIA): {uia_txt}\n"
            f"Microphone: {mic_txt}\n"
            f"Talk hotkey: {hk_txt}"
        )

    def go_to(self, index: int) -> None:
        self._stack.setCurrentIndex(index)
        self.settings.onboarding_step = index
        if not self.settings.onboarded:
            self.settings.save()
        for i, lbl in enumerate(self._step_labels):
            if i == index:
                lbl.setStyleSheet(f"padding: 4px 10px; border-radius: 12px; background: {CANOPY}; color: white; font-weight: 600;")
            elif i < index:
                lbl.setStyleSheet("padding: 4px 10px; border-radius: 12px; background: #D1FAE5; color: #065F46;")
            else:
                lbl.setStyleSheet(f"padding: 4px 10px; border-radius: 12px; background: {SURFACE_SUBTLE}; color: {INK_MUTED};")
        self._back_btn.setEnabled(index > 0)
        if index == 2:
            self._next_btn.setText("I understand")
            self._refresh_privacy_step()
        elif index == 3:
            self._next_btn.setText("Finish")
            self._next_btn.setEnabled(True)
            self.refresh_readiness_checks()
        else:
            self._next_btn.setText("Continue")
            self._next_btn.setEnabled(True)

    def _go_back(self) -> None:
        idx = self._stack.currentIndex()
        if idx > 0:
            self.go_to(idx - 1)

    def _go_next(self) -> None:
        idx = self._stack.currentIndex()
        if idx == 2:
            self.disclosure_accepted_signal.emit()
        if idx < 3:
            self.go_to(idx + 1)
            return
        self.settings.onboarded = True
        self.settings.onboarding_step = 0
        self.settings.save()
        self.finished_onboarding.emit()
        self.accept()
