"""Main Windows PySide6 GUI controller & application entrypoint."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

from PySide6.QtCore import QObject, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from . import autostart
from .brain_process import BrainProcessManager, parse_local_endpoint
from .buddy_model import BuddyModel
from .history import HistoryWindow
from .hotkey import GlobalHotkeys
from .keystore import KeyStore, brain_key_accounts
from .onboarding import OnboardingWindow
from .overlay import OverlayController
from .popover import PopoverWindow
from .session import BrainSessionBridge, SessionParams
from .settings import SettingsDialog
from .settings_store import (
    GuiSettings,
    HistoryStore,
    TaskRecord,
    TaskStepRecord,
    check_uia_trusted,
    compute_recipients,
    disclosure_accepted,
    provider_spec,
    write_readiness,
)
from .speech import SpeechEngine, make_speech_engine
from .theme import APP_STYLESHEET, make_tray_icon
from .tray import FreefallTray


class FreefallController(QObject):
    """Coordinates brain process, WebSocket session, tray, hotkeys, and windows."""

    def __init__(
        self,
        app: QApplication,
        *,
        brain_url: str | None = None,
        use_tray: bool = True,
        show_window: bool = False,
        use_overlay: bool = True,
    ) -> None:
        super().__init__(app)
        self.app = app
        self.settings = GuiSettings.load()
        if brain_url:
            self.settings.brain_url = brain_url
        self.keystore = KeyStore()
        self.history = HistoryStore()
        self.brain = BrainProcessManager(self.keystore)
        self.session = BrainSessionBridge(self)
        self.hotkeys = GlobalHotkeys(self)
        self._use_tray = use_tray
        self._use_overlay = use_overlay

        self._status = "off"  # off | connecting | ready | working | listening | error | unreachable
        self._session_connected = False
        self._brain_specs: list[str] = []
        self._pending_texts: list[tuple[str, bool]] = []
        self._first_look_active = False
        self._hotkey_problem: str | None = None
        self._talking = False
        self._speech_cfg: tuple[object, ...] | None = None
        self.speech: SpeechEngine | None = None

        self.buddy = BuddyModel()
        self.buddy.on_stop = self.stop_current
        self.buddy.on_confirm = self._on_overlay_confirm
        self.overlay = OverlayController(self.buddy) if use_overlay else None

        self.popover = PopoverWindow()
        self.tray = FreefallTray(self.popover) if use_tray else None
        self.settings_dlg: SettingsDialog | None = None
        self.history_win: HistoryWindow | None = None
        self.onboarding_win: OnboardingWindow | None = None

        self._wire_signals()
        app.installNativeEventFilter(self.hotkeys)
        self._register_hotkeys()
        self._sync_ui()
        self._record_readiness()

        if self.overlay:
            self.overlay.show()
        if self.tray:
            self.tray.show()

        if not self.settings.onboarded:
            self.show_onboarding()
        else:
            if show_window:
                self.popover.popup_near_tray(self.tray.geometry() if self.tray else None)
            QTimer.singleShot(0, self.connect_brain)

    def _wire_signals(self) -> None:
        self.app.aboutToQuit.connect(self.shutdown)

        # Session signals
        self.session.connected.connect(self._on_session_connected)
        self.session.disconnected.connect(self._on_session_disconnected)
        self.session.label_detail.connect(self._on_label_detail)
        self.session.task_updated.connect(self._on_task_updated)
        self.session.say_received.connect(self._on_say)
        self.session.confirm_requested.connect(self._on_confirm_requested)
        self.session.error_received.connect(self._on_session_error)
        self.session.safety_started.connect(self._on_safety_started)
        self.session.safety_finished.connect(self._on_safety_finished)
        self.session.ink_received.connect(self.buddy.apply_ink_event)
        self.session.draw_command.connect(self.buddy.apply_draw_command)
        self.session.action_preview_point.connect(self._on_action_preview)
        self.session.mic_level_updated.connect(self.buddy.set_mic_level)

        # Popover signals
        self.popover.ask_submitted.connect(lambda text: self.ask(text))
        self.popover.stop_requested.connect(self.stop_current)
        self.popover.mode_changed.connect(self.set_mode)
        self.popover.turbo_toggled.connect(self.set_turbo)
        self.popover.retry_requested.connect(self.connect_brain)
        self.popover.confirm_replied.connect(self._on_popover_confirm)
        self.popover.open_settings_requested.connect(self.show_settings)
        self.popover.open_history_requested.connect(self.show_history)
        self.popover.open_onboarding_requested.connect(self.show_onboarding)
        self.popover.quit_requested.connect(self.app.quit)

        # Tray signals
        if self.tray:
            self.tray.toggle_popover_requested.connect(self.toggle_popover)
            self.tray.mode_selected.connect(self.set_mode)
            self.tray.turbo_toggled.connect(self.set_turbo)
            self.tray.stop_requested.connect(self.stop_current)
            self.tray.clear_drawings_requested.connect(self.buddy.clear_ink)
            self.tray.settings_requested.connect(self.show_settings)
            self.tray.history_requested.connect(self.show_history)
            self.tray.onboarding_requested.connect(self.show_onboarding)
            self.tray.quit_requested.connect(self.app.quit)

        # Global hotkeys
        self.hotkeys.talk_pressed.connect(self._on_talk_pressed)
        self.hotkeys.talk_released.connect(self._on_talk_released)
        self.hotkeys.open_triggered.connect(self.toggle_popover)

    def _active_recipients(self) -> list[str]:
        return compute_recipients(
            self.settings,
            openai_key_saved=self.keystore.has("OPENAI_API_KEY"),
            brain_specs=self._brain_specs,
        )

    def _disclosure_ok(self) -> bool:
        return disclosure_accepted(self.settings, self._active_recipients())

    def _accept_disclosure(self) -> None:
        self.settings.disclosure_recipients = self._active_recipients()
        self.settings.save()
        self._sync_ui()

    def _register_hotkeys(self) -> None:
        active, problem = self.hotkeys.register_shortcuts(
            self.settings.talk_shortcut,
            self.settings.open_shortcut,
        )
        self._hotkey_problem = problem
        if active != self.settings.talk_shortcut:
            self.settings.talk_shortcut = active
            self.settings.save()
        if problem and self.tray:
            self.tray.notify("Freefall Hotkey", problem, error=True)
        if self.settings_dlg:
            self.settings_dlg.set_shortcut_feedback(active, problem)

    def _record_readiness(self) -> None:
        spec = provider_spec(self.settings.provider)
        key_saved = True if spec.key_account is None else self.keystore.has(spec.key_account)
        try:
            import mss  # noqa: F401

            screen_ok = True
        except Exception:
            screen_ok = False
        uia_ok = check_uia_trusted()
        try:
            import sounddevice  # noqa: F401

            mic_state = "allowed"
        except ImportError:
            mic_state = "not-asked"
        write_readiness(
            self.settings,
            key_saved=key_saved,
            screen_ok=screen_ok,
            uia_ok=uia_ok,
            mic_state=mic_state,
            talk_problem=self._hotkey_problem,
        )

    def _sync_ui(self) -> None:
        rec = self._active_recipients()
        self.popover.sync_settings(self.settings, rec)
        self.popover.update_tasks(self.history.tasks)
        self.buddy.visible = self.settings.show_buddy
        self.buddy.follow_pointer = self.settings.follow_cursor
        self.buddy.speed = self.settings.buddy_speed
        self.buddy.drawings_paused = not self.settings.drawing_on
        if self.overlay:
            self.overlay.set_visible_to_capture(self.settings.drawings_visible and self.settings.capture_mode == "screen")
        self._rebuild_speech()
        if self.tray:
            self.tray.set_mode(self.settings.mode)
            self.tray.set_turbo(self.settings.turbo)
        if self.history_win and self.history_win.isVisible():
            self.history_win.refresh()

    def _rebuild_speech(self) -> None:
        oai_key = self.keystore.get("OPENAI_API_KEY") if (self.settings.voice_on and self.settings.voice_engine == "openai") else None
        sig = (
            self.settings.voice_on,
            self.settings.voice_engine,
            self.settings.voice_name,
            self.settings.voice_rate,
            bool(oai_key),
        )
        if sig == self._speech_cfg:
            return
        self._speech_cfg = sig
        old, self.speech = self.speech, None
        if old is not None:
            old.close()
        self.speech = make_speech_engine(
            self.settings.voice_on,
            engine=self.settings.voice_engine,
            voice=self.settings.voice_name,
            rate=self.settings.voice_rate,
            openai_key=oai_key,
            on_error=lambda msg: self.tray.notify("Freefall Voice", msg, error=True) if self.tray else None,
        )

    def play_test_reply(self) -> None:
        self._rebuild_speech()
        if self.speech is not None:
            self.speech.speak("Freefall is ready. Spoken replies are working on this Windows PC.")

    def _set_status(self, state: str, label: str, note: str | None = None, *, retryable: bool = False) -> None:
        self._status = state
        self.popover.set_status(state, label)
        self.popover.set_note(note, retryable=retryable)
        if self.tray:
            self.tray.set_status(state, label)

    def connect_brain(self, *, first_look: bool = False) -> None:
        self._first_look_active = first_look
        if not first_look and not self._disclosure_ok():
            self._set_status("offline", "Consent needed", "Review privacy disclosure in Setup before connecting.")
            self.show_onboarding(step=2)
            return

        self._set_status("connecting", "Connecting…", "Starting local brain…" if self.settings.auto_start_brain else None)

        spec = "fake:demo" if first_look else self.settings.spec
        keys = {} if first_look else self.keystore.keys_for(brain_key_accounts(self.settings.provider, self.settings.live_provider))
        extra_args = [] if first_look else self.settings.serve_arguments()

        url = self.settings.brain_url
        owner_token: str | None = None
        if self.settings.auto_start_brain and parse_local_endpoint(url) is not None:
            outcome, detail = self.brain.ensure(
                self.settings,
                provider_spec=spec,
                extra_args=extra_args,
                keys=keys,
            )
            if outcome in ("foreign_listener", "failed"):
                self._set_status("unreachable", "Not reachable", detail, retryable=True)
                if first_look and self.onboarding_win:
                    self.onboarding_win.set_first_look_result(detail or "Could not start First Look.")
                return
            own = self.brain.owner_connection(url)
            if own:
                url = own.url
                owner_token = own.token

        params = SessionParams.from_settings(
            self.settings,
            brain_url=url,
            owner_token=owner_token,
            forced_mode="dry-run" if first_look else None,
            blank_frames=first_look,
        )
        self.session.start(params)

    def _on_session_connected(self, data: dict) -> None:
        self._brain_specs = [s for s in (data.get("provider"), data.get("decider"), data.get("stt")) if s]
        if not self._first_look_active and not self._disclosure_ok():
            self.session.stop()
            self._session_connected = False
            self._set_status("offline", "Consent needed", "Brain uses a new service; confirm in Setup.")
            self.show_onboarding(step=2)
            return
        self._session_connected = True
        self._set_status("ready", "Ready", self.brain.moved_note)
        self._sync_ui()
        pending = list(self._pending_texts)
        self._pending_texts.clear()
        for text, replay in pending:
            self.session.send_text(text, replay=replay)

    def _on_session_disconnected(self, reason: str) -> None:
        self._session_connected = False
        self._set_status("offline", "Not reachable", reason, retryable=True)
        self.buddy.set_state("idle", "")

    def _on_label_detail(self, label: str, detail: str) -> None:
        low = label.lower()
        if low == "listening" and not self._talking:
            # Brain sends "Listening" as its idle state; show Ready unless mic is open.
            self.buddy.set_label("Idle")
            self._set_status("ready", "Ready")
            return
        self.buddy.set_label(label, detail or None)
        if low in ("working", "thinking"):
            self._set_status("working", label)
        elif low == "listening":
            self._set_status("listening", "Listening")
        elif low == "error":
            self._set_status("error", "Error")
        else:
            self._set_status("ready", "Ready" if low == "idle" else label)

    def _on_safety_started(self, data: dict, mp) -> None:
        target = data.get("target")
        if isinstance(target, dict) and mp is not None and "x" in target and "y" in target:
            gx, gy = mp.to_global(float(target["x"]), float(target["y"]))
            self.buddy.preview((gx, gy))

    def _on_safety_finished(self, data: dict) -> None:
        outcome = data.get("outcome")
        if outcome == "block" or data.get("withdrawn"):
            self.buddy.cancel_preview()
        if outcome == "block":
            self.buddy.show_error(str(data.get("reason") or "Blocked for safety"))

    def _on_action_preview(self, gx: float, gy: float, verb: str) -> None:
        if verb in ("click", "double", "drag", "move"):
            self.buddy.fly((gx, gy))

    def _on_task_updated(self, data: dict) -> None:
        tid = str(data.get("task_id") or "")
        if not tid:
            return
        steps = [
            TaskStepRecord(line=str(s.get("line", "")), status=str(s.get("status", "ok")))
            for s in (data.get("steps") or [])
            if isinstance(s, dict)
        ]
        rec = TaskRecord(
            id=tid,
            title=str(data.get("title") or data.get("text") or "Task"),
            started_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            mode=self.settings.mode,
            state=str(data.get("state") or "active"),
            summary=str(data.get("summary") or ""),
            duration_s=float(data.get("duration_s") or 0.0),
            notes=[str(n) for n in (data.get("notes") or [])],
            steps=steps,
        )
        self.history.upsert(rec)
        self._sync_ui()
        if rec.state == "done" and self.buddy.state != "error":
            self.buddy.set_state("done")
        if self._first_look_active and rec.state in ("done", "stopped", "failed"):
            self._first_look_active = False
            msg = "First look finished: 'scroll down' planned in dry-run (no input sent)."
            if self.onboarding_win:
                self.onboarding_win.set_first_look_result(msg)
            self.session.stop()
            if not self._disclosure_ok():
                self.brain.stop()

    def _on_say(self, text: str) -> None:
        self.popover.show_answer(text)
        self.buddy.say(text)
        if self.speech is not None:
            self.speech.speak(text)
        if self.tray and not self.popover.isVisible():
            self.tray.notify("Freefall", text[:180])

    def _on_confirm_requested(self, data: dict) -> None:
        cid = str(data.get("confirm_id") or "")
        desc = str(data.get("summary") or data.get("line") or "Confirm action?")
        if cid:
            self.popover.show_confirmation(cid, desc, self.settings.countdown)
            self.buddy.request_confirm(cid, desc, float(self.settings.countdown))
            if self.tray:
                self.tray.notify("Freefall needs confirmation", desc)

    def _on_popover_confirm(self, cid: str, approved: bool) -> None:
        if self.buddy.confirm and self.buddy.confirm.confirm_id == cid:
            self.buddy.confirm = None
            if not approved:
                self.buddy.cancel_preview()
        self.session.reply_confirm(cid, approved)

    def _on_overlay_confirm(self, cid: str, approved: bool) -> None:
        if hasattr(self.popover, "_confirm_id") and self.popover._confirm_id == cid:
            self.popover._confirm_timer.stop()
            self.popover._confirm_id = None
            self.popover._confirm_box.hide()
        self.session.reply_confirm(cid, approved)

    def _on_session_error(self, code: str, message: str) -> None:
        self._set_status("error", "Error", f"{code}: {message}", retryable=True)
        self.buddy.show_error(message or code)
        if self.tray:
            self.tray.notify("Freefall Error", message or code, error=True)

    def ask(self, text: str, *, replay: bool = False) -> None:
        cleaned = text.strip()
        if not cleaned:
            return
        if self._session_connected and self._disclosure_ok():
            self.session.send_text(cleaned, replay=replay)
        else:
            self._pending_texts.append((cleaned, replay))
            if self._status != "connecting":
                self.connect_brain()

    def stop_current(self) -> None:
        self._pending_texts.clear()
        self._talking = False
        if self.speech is not None:
            self.speech.stop()
        self.buddy.clear_ink()
        self.session.send_user_stop()

    def set_mode(self, mode: str) -> None:
        if mode == "drive" and not self.settings.drive_consent:
            ans = QMessageBox.question(
                self.popover,
                "Allow Drive Mode?",
                "Drive mode moves your real mouse and types on your PC.\nPress Esc twice at any time to stop.\n\nAllow Drive mode?",
            )
            if ans != QMessageBox.StandardButton.Yes:
                self._sync_ui()
                return
            self.settings.drive_consent = True
        self.settings.mode = mode
        self.settings.save()
        self._sync_ui()
        if self._session_connected:
            self.connect_brain()

    def set_turbo(self, enabled: bool) -> None:
        self.settings.turbo = bool(enabled)
        self.settings.save()
        self._sync_ui()
        if self._session_connected:
            self.connect_brain()

    def _on_talk_pressed(self) -> None:
        if self._talking:
            return
        if self.speech is not None:
            self.speech.stop()
        ok, err = self.session.start_audio()
        if not ok:
            if self.tray and err:
                self.tray.notify("Freefall Voice", err)
            return
        self._talking = True
        self._set_status("listening", "Listening")
        self.buddy.set_state("listening")

    def _on_talk_released(self) -> None:
        if not self._talking:
            return
        self._talking = False
        self.session.stop_audio()
        self._set_status("working", "Thinking")
        self.buddy.set_state("thinking")

    def _on_brain_settings_changed(self) -> None:
        self._record_readiness()
        self._sync_ui()
        if not self._disclosure_ok():
            self.session.stop()
            self.brain.stop()
            return
        if self.brain.running or self._session_connected:
            self.brain.stop()
            self.connect_brain()

    def _on_shortcuts_changed(self, talk: str, open_k: str) -> None:
        self.settings.talk_shortcut = talk
        self.settings.open_shortcut = open_k
        self.settings.save()
        self._register_hotkeys()
        self._record_readiness()
        self._sync_ui()

    def toggle_popover(self) -> None:
        if self.popover.isVisible():
            self.popover.hide()
        else:
            self.popover.popup_near_tray(self.tray.geometry() if self.tray else None)

    def show_settings(self) -> None:
        if self.settings_dlg is None:
            self.settings_dlg = SettingsDialog(self.settings, self.keystore)
            self.settings_dlg.settings_changed.connect(self._sync_ui)
            self.settings_dlg.brain_settings_changed.connect(self._on_brain_settings_changed)
            self.settings_dlg.shortcuts_changed.connect(self._on_shortcuts_changed)
            self.settings_dlg.capture_changed.connect(lambda: self.connect_brain() if self._disclosure_ok() else None)
            self.settings_dlg.test_speech_requested.connect(self.play_test_reply)
            self.settings_dlg.rerun_onboarding_requested.connect(lambda: self.show_onboarding(step=0))
        self.settings_dlg.set_shortcut_feedback(self.settings.talk_shortcut, self._hotkey_problem)
        self.settings_dlg.show()
        self.settings_dlg.raise_()
        self.settings_dlg.activateWindow()

    def show_history(self) -> None:
        if self.history_win is None:
            self.history_win = HistoryWindow(self.history)
            self.history_win.replay_requested.connect(self._replay_task)
        self.history_win.refresh()
        self.history_win.show()
        self.history_win.raise_()
        self.history_win.activateWindow()

    def _replay_task(self, title: str) -> None:
        self.settings.mode = "dry-run"
        self.settings.save()
        self._sync_ui()
        self.ask(title, replay=True)

    def show_onboarding(self, *, step: int | None = None) -> None:
        if self.onboarding_win is None:
            self.onboarding_win = OnboardingWindow(self.settings, self.keystore)
            self.onboarding_win.first_look_requested.connect(lambda: self.connect_brain(first_look=True))
            self.onboarding_win.practice_requested.connect(self._run_practice)
            self.onboarding_win.settings_updated.connect(self._on_brain_settings_changed)
            self.onboarding_win.disclosure_accepted_signal.connect(self._accept_disclosure)
            self.onboarding_win.autostart_toggled.connect(lambda on: autostart.set_enabled(on))
            self.onboarding_win.finished_onboarding.connect(self._on_onboarding_finished)
        self.onboarding_win.set_autostart_checked(autostart.is_enabled())
        if step is not None:
            self.onboarding_win.go_to(step)
        self.onboarding_win.refresh_readiness_checks(hotkey_problem=self._hotkey_problem)
        self.onboarding_win.show()
        self.onboarding_win.raise_()
        self.onboarding_win.activateWindow()

    def _run_practice(self) -> None:
        self._accept_disclosure()
        self.settings.mode = "dry-run"
        self.settings.save()
        self._sync_ui()
        self.ask("scroll down")
        if self.onboarding_win:
            self.onboarding_win.set_practice_result("Sent dry-run practice request ('scroll down').")

    def _on_onboarding_finished(self) -> None:
        self._record_readiness()
        self.connect_brain()
        self.popover.popup_near_tray(self.tray.geometry() if self.tray else None)

    def shutdown(self) -> None:
        self.hotkeys.unregister_all()
        if self.speech is not None:
            self.speech.close()
            self.speech = None
        if self.overlay is not None:
            self.overlay.close()
        self.session.stop()
        self.brain.stop()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="freefall gui", description="Run the Freefall Windows desktop app")
    parser.add_argument("--brain", default=None, help="Brain WebSocket URL (default ws://127.0.0.1:8765/v1/session)")
    parser.add_argument("--no-tray", action="store_true", help="Disable system tray icon (headless/window mode)")
    parser.add_argument("--show", action="store_true", help="Show the popover window immediately on launch")
    args = parser.parse_args(argv)

    if sys.platform != "win32":
        print("freefall gui is for Windows; on macOS use Freefall.app.", file=sys.stderr)
        return 2

    app = QApplication.instance() or QApplication([sys.argv[0]])
    app.setApplicationName("Freefall")
    app.setQuitOnLastWindowClosed(False)
    app.setStyleSheet(APP_STYLESHEET)

    meipass = getattr(sys, "_MEIPASS", None)
    icon_candidates = [
        *( [Path(meipass) / "packaging" / "windows" / "freefall.ico"] if meipass else [] ),
        Path(__file__).resolve().parents[3] / "packaging" / "windows" / "freefall.ico",
    ]
    icon_path = next((p for p in icon_candidates if p.is_file()), None)
    app.setWindowIcon(QIcon(str(icon_path)) if icon_path else make_tray_icon("ready"))

    controller = FreefallController(
        app,
        brain_url=args.brain,
        use_tray=not args.no_tray,
        show_window=args.show,
    )
    app._freefall_controller = controller  # type: ignore[attr-defined]
    return app.exec()
