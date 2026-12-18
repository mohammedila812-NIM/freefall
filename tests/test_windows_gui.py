"""Phase 2 Windows desktop shell tests (settings, keyring, autostart, bridge, Qt widgets)."""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from freefall import app_status, cli, server
from freefall.config import Config
from freefall.gui import autostart, brain_process, keystore
from freefall.gui.settings_store import (
    GuiSettings,
    HistoryStore,
    TaskRecord,
    TaskStepRecord,
    compute_recipients,
    disclosure_accepted,
    disclosure_summary,
    effective_mode,
    write_readiness,
)


class _MemoryKeyring:
    def __init__(self) -> None:
        self.items: dict[tuple[str, str], str] = {}

    class errors:
        class PasswordDeleteError(Exception):
            pass

    def get_password(self, service: str, account: str) -> str | None:
        return self.items.get((service, account))

    def set_password(self, service: str, account: str, secret: str) -> None:
        self.items[(service, account)] = secret

    def delete_password(self, service: str, account: str) -> None:
        if (service, account) not in self.items:
            raise self.errors.PasswordDeleteError("missing")
        del self.items[(service, account)]


def test_gui_settings_roundtrip_and_validation(tmp_path):
    p = tmp_path / "gui-settings.json"
    s = GuiSettings(
        provider="OpenAI",
        model="gpt-6-luna",
        mode="drive",
        drive_consent=True,
        countdown=5,
        disclosure_recipients=["OpenAI"],
        onboarded=True,
    )
    s.save(p)
    loaded = GuiSettings.load(p)
    assert loaded.provider == "OpenAI"
    assert loaded.model == "gpt-6-luna"
    assert loaded.mode == "drive"
    assert loaded.countdown == 5
    assert loaded.disclosure_recipients == ["OpenAI"]
    assert loaded.onboarded is True

    # Invalid values clamp safely to defaults
    p.write_text(
        json.dumps({"provider": "Unknown", "mode": "yolo", "capture_mode": "invalid", "countdown": 99}),
        encoding="utf-8",
    )
    safe = GuiSettings.load(p)
    assert safe.provider == "OpenRouter"
    assert safe.mode == "background"
    assert safe.capture_mode == "screen"
    assert safe.countdown == 60


def test_effective_mode_clamping():
    assert effective_mode("drive", "Demo", True) == "dry-run"
    assert effective_mode("guide", "Demo", False) == "guide"
    assert effective_mode("drive", "OpenAI", False) == "background"
    assert effective_mode("drive", "OpenAI", True) == "drive"


def test_history_store_persistence_and_cap(tmp_path):
    from freefall.gui.history import group_label

    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    assert group_label("2026-12-18T08:00:00Z", now=now) == "Today"
    assert group_label("2026-12-17T08:00:00Z", now=now) == "Yesterday"
    assert group_label("2026-12-10T08:00:00Z", now=now) == "Earlier"

    hp = tmp_path / "history.json"
    store = HistoryStore(hp)
    for i in range(205):
        store.upsert(
            TaskRecord(
                id=str(i),
                title=f"Task {i}",
                started_at=(now - timedelta(minutes=i)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                mode="dry-run",
                state="done",
                steps=[TaskStepRecord(line="scroll down", status="ok")],
            )
        )
    reloaded = HistoryStore(hp)
    assert len(reloaded.tasks) == 200
    assert reloaded.tasks[0].id == "204"

    updated = TaskRecord(id="204", title="Task 204 updated", started_at=reloaded.tasks[0].started_at, mode="drive")
    reloaded.upsert(updated)
    assert len(reloaded.tasks) == 200
    assert reloaded.tasks[0].title == "Task 204 updated"


def test_disclosure_and_recipients():
    s = GuiSettings(provider="Demo", model="demo")
    rec = compute_recipients(s, openai_key_saved=False)
    assert rec == []
    assert "offline on this PC" in disclosure_summary(rec)

    s_priv = GuiSettings(provider="OpenAI", model="gpt-6-luna", capture_mode="app", private_app="notepad.exe")
    rec2 = compute_recipients(s_priv, openai_key_saved=True)
    assert rec2 == ["OpenAI"]
    assert "only windows of notepad.exe" in disclosure_summary(rec2, capture_mode="app", target_app="notepad.exe")
    assert not disclosure_accepted(s_priv, rec2)
    s_priv.disclosure_recipients = list(rec2)
    assert disclosure_accepted(s_priv, rec2)
    assert not disclosure_accepted(s_priv, [*rec2, "Anthropic"])


def test_write_readiness_matches_app_status(tmp_path):
    s = GuiSettings(provider="OpenRouter")
    out = write_readiness(
        s,
        key_saved=True,
        screen_ok=True,
        uia_ok=True,
        mic_state="allowed",
        talk_problem=None,
        path=tmp_path / "readiness.json",
    )
    data = app_status.read_status(out)
    assert data is not None
    assert data["version"] == 1
    assert data["screen_recording"] is True
    assert data["accessibility"] is True
    assert data["model_key"] == "saved"


def test_keystore_and_child_environment(monkeypatch):
    mem = _MemoryKeyring()
    monkeypatch.setitem(sys.modules, "keyring", mem)
    monkeypatch.setitem(sys.modules, "keyring.errors", mem.errors)

    ks = keystore.KeyStore("test.freefall.service")
    assert not ks.has("OPENAI_API_KEY")
    ks.set("OPENAI_API_KEY", "  sk-test-123  ")
    assert ks.get("OPENAI_API_KEY") == "sk-test-123"
    assert ks.has("OPENAI_API_KEY")
    assert ks.keys_for(["OPENAI_API_KEY", "GEMINI_API_KEY"]) == {"OPENAI_API_KEY": "sk-test-123"}
    ks.set("OPENAI_API_KEY", "   ")
    assert ks.get("OPENAI_API_KEY") is None

    accounts = keystore.brain_key_accounts("Anthropic", "gemini-live:gemini-live-1")
    assert accounts == ["ANTHROPIC_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY"]

    tok = keystore.new_owner_token()
    env = keystore.child_environment(
        {"PATH": "C:\\Windows", "OPENAI_API_KEY": "leaked", "FREEFALL_OWNER_TOKEN": "old"},
        {"ANTHROPIC_API_KEY": "sk-ant"},
        owner_token=tok,
    )
    assert "OPENAI_API_KEY" not in env
    assert env["ANTHROPIC_API_KEY"] == "sk-ant"
    assert env["FREEFALL_APP_KEYS"] == "ANTHROPIC_API_KEY"
    assert env["FREEFALL_EXIT_WITH_APP"] == "1"
    assert env["FREEFALL_OWNER_TOKEN"] == tok

    nonce = "abc123" * 6
    app_p = keystore.owner_proof(tok, keystore.OWNER_APP_ROLE, nonce)
    srv_p = server.owner_proof(tok, server.OWNER_APP_ROLE, nonce)
    assert keystore.proofs_match(app_p, srv_p)


def test_autostart_winreg_stub(monkeypatch):
    reg_store: dict[str, str] = {}

    class _FakeKey:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    fake_winreg = SimpleNamespace(
        HKEY_CURRENT_USER=object(),
        KEY_READ=1,
        KEY_SET_VALUE=2,
        REG_SZ=1,
        OpenKey=lambda root, path, res, access: _FakeKey(),
        CreateKeyEx=lambda root, path, res, access: _FakeKey(),
        QueryValueEx=lambda key, name: (reg_store[name], 1) if name in reg_store else (_ for _ in ()).throw(OSError()),
        SetValueEx=lambda key, name, res, typ, val: reg_store.__setitem__(name, val),
        DeleteValue=lambda key, name: reg_store.pop(name, None),
    )
    monkeypatch.setattr(autostart.sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "winreg", fake_winreg)

    assert "-m freefall.cli gui" in autostart.launch_command()
    assert autostart.is_enabled() is False
    ok, err = autostart.set_enabled(True, '"C:\\Freefall\\Freefall.exe"')
    assert ok and err is None
    assert autostart.is_enabled() is True
    assert reg_store[autostart.VALUE_NAME] == '"C:\\Freefall\\Freefall.exe"'
    ok, err = autostart.set_enabled(False)
    assert ok and err is None
    assert autostart.is_enabled() is False


def test_cli_app_selection_windows(monkeypatch, tmp_path):
    mem = _MemoryKeyring()
    mem.set_password(cli.app_keychain_service(), "OPENAI_API_KEY", "sk-abc")
    monkeypatch.setitem(sys.modules, "keyring", mem)
    monkeypatch.setattr(cli.sys, "platform", "win32")
    import platformdirs

    monkeypatch.setattr(platformdirs, "user_data_dir", lambda *a, **k: str(tmp_path))
    assert cli.app_selection() == (None, None)

    (tmp_path / "gui-settings.json").write_text(json.dumps({"provider": "OpenAI"}), encoding="utf-8")
    assert cli.app_selection() == ("OpenAI", True)

    (tmp_path / "gui-settings.json").write_text(json.dumps({"provider": "Anthropic"}), encoding="utf-8")
    assert cli.app_selection() == ("Anthropic", False)


def test_parse_local_endpoint_and_foreign_listener():
    assert brain_process.parse_local_endpoint("ws://127.0.0.1:8765/v1/session") == ("127.0.0.1", 8765, "/v1/session")
    assert brain_process.parse_local_endpoint("wss://example.com/v1/session") is None

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        busy_port = srv.getsockname()[1]
        assert brain_process.is_port_listening("127.0.0.1", busy_port)
        mgr = brain_process.BrainProcessManager()
        outcome, detail = mgr.ensure(GuiSettings(brain_url=f"ws://127.0.0.1:{busy_port}/v1/session"), keys={})
        assert outcome == "foreign_listener"
        assert detail and str(busy_port) in detail


@pytest.fixture(scope="module")
def qapp():
    qtw = pytest.importorskip("PySide6.QtWidgets")
    app = qtw.QApplication.instance()
    if app is None:
        app = qtw.QApplication([])
    return app


def test_hotkey_parser_and_object(qapp):
    from freefall.gui.hotkey import GlobalHotkeys, MOD_ALT, MOD_CONTROL, parse_shortcut

    mods, vk = parse_shortcut("Ctrl+Space")
    assert mods == MOD_CONTROL and vk == 0x20
    mods2, vk2 = parse_shortcut("Ctrl+Alt+Space")
    assert mods2 == (MOD_CONTROL | MOD_ALT) and vk2 == 0x20
    assert parse_shortcut("F9") is not None
    assert parse_shortcut("Space") is None
    assert parse_shortcut("Bogus+Space") is None

    hk = GlobalHotkeys()
    hk.unregister_all()


def test_qt_widgets_smoke_and_interactions(qapp, tmp_path, monkeypatch):
    mem = _MemoryKeyring()
    monkeypatch.setitem(sys.modules, "keyring", mem)
    monkeypatch.setitem(sys.modules, "keyring.errors", mem.errors)

    from freefall.gui.history import HistoryWindow
    from freefall.gui.onboarding import OnboardingWindow
    from freefall.gui.popover import PopoverWindow
    from freefall.gui.settings import SettingsDialog
    from freefall.gui.tray import FreefallTray

    s = GuiSettings(provider="Demo", model="demo", mode="dry-run")
    ks = keystore.KeyStore("test.widgets")

    pop = PopoverWindow()
    pop.set_status("ready", "Ready")
    pop.sync_settings(s, [])
    submitted: list[str] = []
    pop.ask_submitted.connect(submitted.append)
    pop._ask_edit.setText("scroll down")
    pop._submit()
    assert submitted == ["scroll down"]

    replied: list[tuple[str, bool]] = []
    pop.confirm_replied.connect(lambda cid, ok: replied.append((cid, ok)))
    pop.show_confirmation("c1", "Send email?", 3)
    pop._answer_confirm(True)
    assert replied == [("c1", True)]

    onb = OnboardingWindow(s, ks)
    onb.go_to(2)
    onb.go_to(3)
    onb.set_autostart_checked(True)
    onb.refresh_readiness_checks(hotkey_problem=None)
    onb.close()

    dlg = SettingsDialog(s, ks)
    dlg._nav.setCurrentRow(1)
    dlg._nav.setCurrentRow(5)
    dlg.set_shortcut_feedback("Ctrl+Space", None)
    dlg.close()

    hs = HistoryStore(tmp_path / "h.json")
    hs.upsert(TaskRecord(id="t1", title="Check weather", started_at="2026-12-18T10:00:00Z", mode="dry-run", state="done"))
    hw = HistoryWindow(hs)
    replays: list[str] = []
    hw.replay_requested.connect(replays.append)
    hw._search.setText("weather")
    assert hw._list.count() >= 2
    hw.close()

    tray = FreefallTray()
    tray.set_status("working", "Working")
    tray.set_mode("dry-run")
    assert tray._stop_act.isEnabled() is True
    pop.close()
    tray.hide()
    tray.deleteLater()
    qapp.processEvents()


def test_brain_session_bridge_end_to_end(qapp, monkeypatch):
    import brain_host
    from websockets.asyncio.server import serve as ws_serve

    from freefall.gui.session import BrainSessionBridge, SessionParams

    brain_host.as_brain_host(monkeypatch, "windows")
    owner_token = keystore.new_owner_token()
    cfg = Config(provider="fake:demo", decider="fake:ok")
    hub = server.Hub(cfg, owner_token=owner_token)

    ready_port: list[int] = []
    stop_holder: dict[str, object] = {}

    def _run_server() -> None:
        async def runner() -> None:
            async with ws_serve(hub.websocket, "127.0.0.1", 0) as srv:
                port = srv.sockets[0].getsockname()[1]
                ready_port.append(port)
                stop_ev = asyncio.Event()
                stop_holder["loop"] = asyncio.get_running_loop()
                stop_holder["ev"] = stop_ev
                await stop_ev.wait()

        asyncio.run(runner())

    srv_thread = threading.Thread(target=_run_server, daemon=True)
    srv_thread.start()
    deadline = time.monotonic() + 5.0
    while not ready_port and time.monotonic() < deadline:
        time.sleep(0.02)
    assert ready_port, "test websocket server failed to bind"
    port = ready_port[0]

    bridge = BrainSessionBridge()
    connected_events: list[dict] = []
    tasks_seen: list[dict] = []
    errors_seen: list[tuple[str, str]] = []
    disconnected_reasons: list[str] = []

    bridge.connected.connect(connected_events.append)
    bridge.task_updated.connect(tasks_seen.append)
    bridge.error_received.connect(lambda c, m: errors_seen.append((c, m)))
    bridge.disconnected.connect(disconnected_reasons.append)

    try:
        params = SessionParams(
            brain_url=f"ws://127.0.0.1:{port}/v1/session",
            mode="dry-run",
            drive_consent=False,
            confirm_risky=True,
            capture_mode="screen",
            private_app="",
            owner_token=owner_token,
            blank_frames=True,
            fps=2.0,
        )
        bridge.start(params)

        t_end = time.monotonic() + 8.0
        sent = False
        done_seen = False
        while time.monotonic() < t_end:
            qapp.processEvents()
            if connected_events and not sent:
                sent = True
                bridge.send_text("scroll down")
            if any(t.get("state") in ("done", "stopped", "failed") for t in tasks_seen):
                done_seen = True
                break
            time.sleep(0.02)

        assert connected_events, f"bridge never connected (disconnected={disconnected_reasons}, errors={errors_seen})"
        assert done_seen, f"expected task completion, got tasks={tasks_seen}, errors={errors_seen}"
        bridge.stop()

        # Wrong owner token must be rejected by Hub
        disconnected_reasons.clear()
        connected_events.clear()
        bad_params = SessionParams(
            brain_url=f"ws://127.0.0.1:{port}/v1/session",
            mode="dry-run",
            drive_consent=False,
            confirm_risky=True,
            capture_mode="screen",
            private_app="",
            owner_token="0" * 64,
            blank_frames=True,
        )
        bridge.start(bad_params)
        t_end2 = time.monotonic() + 5.0
        while time.monotonic() < t_end2 and not disconnected_reasons:
            qapp.processEvents()
            time.sleep(0.02)
        assert not connected_events
        assert disconnected_reasons
    finally:
        bridge.stop()
        if "loop" in stop_holder and "ev" in stop_holder:
            stop_holder["loop"].call_soon_threadsafe(stop_holder["ev"].set)
        srv_thread.join(timeout=3.0)
