"""GUI settings, provider catalog, privacy disclosure, history, and readiness.json."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from platformdirs import user_data_dir, user_log_dir

from .. import app_status
from ..act.executor import parse_app_waits
from ..first_model import default_model as pick_default_model


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    vendor: str
    key_account: str | None
    default_model: str
    key_hint: str

    @property
    def scripted(self) -> bool:
        return self.vendor == "fake"


PROVIDERS: tuple[ProviderSpec, ...] = (
    ProviderSpec(
        "OpenRouter",
        "openrouter",
        "OPENROUTER_API_KEY",
        pick_default_model("openrouter") or "anthropic/claude-haiku-5.5",
        "One key for many models: openrouter.ai/keys",
    ),
    ProviderSpec(
        "OpenAI",
        "openai",
        "OPENAI_API_KEY",
        pick_default_model("openai") or "gpt-6-luna",
        "platform.openai.com/api-keys",
    ),
    ProviderSpec(
        "Anthropic",
        "anthropic",
        "ANTHROPIC_API_KEY",
        pick_default_model("anthropic") or "claude-haiku-5-5",
        "console.anthropic.com/settings/keys",
    ),
    ProviderSpec(
        "Gemini",
        "gemini",
        "GEMINI_API_KEY",
        pick_default_model("gemini") or "gemini-3.1-flash-lite",
        "aistudio.google.com/apikey",
    ),
    ProviderSpec(
        "DeepSeek",
        "deepseek",
        "DEEPSEEK_API_KEY",
        pick_default_model("deepseek") or "deepseek-flash",
        "platform.deepseek.com/api_keys",
    ),
    ProviderSpec(
        "Local",
        "ollama",
        None,
        "qwen3-vl:4b-instruct",
        "Runs on this PC with Ollama, no key needed",
    ),
    ProviderSpec(
        "ChatGPT plan",
        "chatgpt",
        None,
        "default",
        "Uses your own Codex CLI (codex login), no API key",
    ),
    ProviderSpec(
        "Demo",
        "fake",
        None,
        "demo",
        "A scripted model for a first look: no key, no network",
    ),
)

PROVIDER_BY_NAME: dict[str, ProviderSpec] = {p.name: p for p in PROVIDERS}

_VENDOR_COMPANIES = {
    "openrouter": "OpenRouter",
    "openai": "OpenAI",
    "openai-responses": "OpenAI",
    "openai-realtime": "OpenAI",
    "realtime": "OpenAI",
    "anthropic": "Anthropic",
    "claude": "Anthropic",
    "gemini": "Google",
    "google": "Google",
    "gemini-live": "Google",
    "gemini-duplex": "Google",
    "gemini-computer-use": "Google",
    "deepseek": "DeepSeek",
    "chatgpt": "OpenAI (ChatGPT)",
    "codex": "OpenAI (ChatGPT)",
    "ollama": "Local (Ollama)",
    "lmstudio": "Local (LM Studio)",
    "vllm": "Local (vLLM)",
    "fake": "Demo (offline)",
}


def provider_spec(name: str) -> ProviderSpec:
    return PROVIDER_BY_NAME.get(name, PROVIDERS[0])


def model_spec_string(provider_name: str, model: str) -> str:
    p = provider_spec(provider_name)
    chosen = (model or p.default_model).strip()
    return f"{p.vendor}:{chosen}"


def effective_mode(requested: str, provider_name: str, drive_consent: bool) -> str:
    p = provider_spec(provider_name)
    if p.scripted:
        return "guide" if requested == "guide" else "dry-run"
    if requested == "drive" and not drive_consent:
        return "background"
    return requested


def gui_data_dir() -> Path:
    return Path(user_data_dir("Freefall", appauthor=False, roaming=True))


def gui_log_dir() -> Path:
    return Path(user_log_dir("Freefall", appauthor=False))


def settings_path() -> Path:
    return gui_data_dir() / "gui-settings.json"


def history_path() -> Path:
    return gui_data_dir() / "history.json"


def brain_log_path() -> Path:
    return gui_log_dir() / "brain.log"


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, sort_keys=True)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


@dataclass
class GuiSettings:
    provider: str = "OpenRouter"
    model: str = provider_spec("OpenRouter").default_model
    mode: str = "background"
    capture_mode: str = "screen"  # "screen" | "app"
    private_app: str = ""
    drive_consent: bool = False
    confirm_risky: bool = True
    turbo: bool = False
    countdown: int = 20
    settings_version: int = 2
    auto_start_brain: bool = True
    brain_url: str = "ws://127.0.0.1:8765/v1/session"
    talk_shortcut: str = "Ctrl+Space"
    open_shortcut: str = "Ctrl+Alt+Space"
    voice_local: bool = False
    voice_language: str = ""
    speech_model: str = ""
    live_provider: str = "gemini-live:gemini-live-1"
    show_buddy: bool = True
    follow_cursor: bool = True
    buddy_speed: str = "normal"  # "slow" | "normal" | "fast"
    drawing_on: bool = True
    drawings_visible: bool = True
    voice_on: bool = False
    voice_engine: str = "system"  # "system" | "openai"
    voice_name: str = ""
    voice_rate: float = 0.5
    pointer_tolerance: str = "standard"
    min_click_wait_ms: int = 150
    custom_app_waits: str = "chrome.exe=400, msedge.exe=400, brave.exe=400, explorer.exe=300, code.exe=350"
    visual_checks: bool = True
    uia_click_snap: bool = True
    capture_max_edge: int = 1920
    onboarded: bool = False
    onboarding_step: int = 0
    disclosure_recipients: list[str] | None = None

    @classmethod
    def load(cls, path: Path | None = None) -> "GuiSettings":
        target = path or settings_path()
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        if not isinstance(raw, dict):
            return cls()
        defaults = asdict(cls())
        clean: dict[str, Any] = {}
        for key, default in defaults.items():
            if key not in raw:
                continue
            val = raw[key]
            if key == "disclosure_recipients":
                if val is None or (isinstance(val, list) and all(isinstance(x, str) for x in val)):
                    clean[key] = list(val) if val is not None else None
            elif isinstance(default, bool):
                if isinstance(val, bool):
                    clean[key] = val
            elif isinstance(default, int):
                if isinstance(val, int) and not isinstance(val, bool):
                    clean[key] = val
            elif isinstance(default, float):
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    clean[key] = float(val)
            elif isinstance(default, str):
                if isinstance(val, str):
                    clean[key] = val
        inst = cls(**clean)
        raw_version = raw.get("settings_version", 1)
        if (not isinstance(raw_version, int) or raw_version < 2) and inst.countdown == 3:
            inst.countdown = 20
        inst.settings_version = 2
        inst.countdown = max(3, min(60, inst.countdown))
        if inst.mode not in ("dry-run", "background", "drive", "guide"):
            inst.mode = "background"
        if inst.capture_mode not in ("screen", "app"):
            inst.capture_mode = "screen"
        if inst.provider not in PROVIDER_BY_NAME:
            inst.provider = "OpenRouter"
        if inst.voice_engine not in ("system", "openai"):
            inst.voice_engine = "system"
        if inst.buddy_speed not in ("slow", "normal", "fast"):
            inst.buddy_speed = "normal"
        inst.voice_rate = max(0.0, min(1.0, inst.voice_rate))
        inst.min_click_wait_ms = max(0, min(2000, inst.min_click_wait_ms))
        inst.capture_max_edge = max(1024, min(2560, inst.capture_max_edge))
        return inst

    def save(self, path: Path | None = None) -> None:
        _atomic_write_json(path or settings_path(), asdict(self))

    @property
    def spec(self) -> str:
        return model_spec_string(self.provider, self.model)

    @property
    def voice_kept_local(self) -> bool:
        return self.voice_local or bool(self.speech_model)

    def parsed_app_waits(self) -> dict[str, int]:
        return parse_app_waits(self.custom_app_waits)

    def visual_decider_spec(self) -> str | None:
        if not self.visual_checks:
            return None
        vendor = provider_spec(self.provider).vendor
        if vendor in ("gemini", "openrouter", "anthropic", "deepseek"):
            return f"structured:{self.spec}"
        if vendor == "openai":
            return "openai:gpt-6-luna"
        return None

    def serve_arguments(self) -> list[str]:
        args: list[str] = []
        decider = self.visual_decider_spec()
        if decider:
            args += ["--decider", decider]
        if self.speech_model:
            args += ["--stt", self.speech_model]
        elif self.voice_local:
            args += ["--stt", "whisper-local"]
        if self.voice_language.strip():
            args += ["--stt-language", self.voice_language.strip()]
        return args


def compute_recipients(
    settings: GuiSettings,
    *,
    openai_key_saved: bool = False,
    brain_specs: list[str] | None = None,
    include_live: bool = False,
) -> list[str]:
    """External/local services that receive screen, text, or voice under `settings`."""
    specs = [settings.spec]
    if include_live:
        specs.append(settings.live_provider)
    if openai_key_saved and (not settings.voice_kept_local or (settings.voice_on and settings.voice_engine == "openai")):
        specs.append("openai")
    if brain_specs:
        specs.extend(s for s in brain_specs if s)
    out: list[str] = []
    for spec in specs:
        cleaned = spec.strip()
        if cleaned.lower().startswith("structured:"):
            cleaned = cleaned.split(":", 1)[1]
        vendor = cleaned.partition(":")[0].strip().lower()
        label = _VENDOR_COMPANIES.get(vendor, vendor)
        if label and label != "Demo (offline)" and label not in out:
            out.append(label)
    return out


def disclosure_accepted(settings: GuiSettings, active_recipients: list[str]) -> bool:
    if settings.disclosure_recipients is None:
        return False
    return set(active_recipients) <= set(settings.disclosure_recipients)


def disclosure_summary(recipients: list[str], *, capture_mode: str = "screen", target_app: str = "") -> str:
    scope = f"only windows of {target_app}" if capture_mode == "app" and target_app else "your screen"
    if not recipients:
        return f"Freefall stays offline on this PC ({scope} never leaves your computer)."
    who = ", ".join(recipients)
    return (
        f"Freefall sends {scope}, your voice (while talking), and the text of the app you are using "
        f"to: {who}."
    )


@dataclass
class TaskStepRecord:
    line: str
    status: str = "ok"
    total_ms: float = 0.0
    waited_ms: float = 0.0


@dataclass
class TaskRecord:
    id: str
    title: str
    started_at: str
    mode: str
    state: str = "active"  # active | done | stopped | failed
    summary: str = ""
    duration_s: float = 0.0
    notes: list[str] = field(default_factory=list)
    steps: list[TaskStepRecord] = field(default_factory=list)


class HistoryStore:
    """Persistent task history for the Windows GUI (max 200 items)."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or history_path()
        self.tasks: list[TaskRecord] = self._load()

    def _load(self) -> list[TaskRecord]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if not isinstance(raw, list):
            return []
        out: list[TaskRecord] = []
        for item in raw[:200]:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                continue
            steps = [
                TaskStepRecord(
                    line=str(s.get("line", "")),
                    status=str(s.get("status", "ok")),
                    total_ms=float(s.get("total_ms", 0.0)),
                    waited_ms=float(s.get("waited_ms", 0.0)),
                )
                for s in (item.get("steps") or [])
                if isinstance(s, dict)
            ]
            out.append(
                TaskRecord(
                    id=item["id"],
                    title=str(item.get("title", "")),
                    started_at=str(item.get("started_at", "")),
                    mode=str(item.get("mode", "dry-run")),
                    state=str(item.get("state", "done")),
                    summary=str(item.get("summary", "")),
                    duration_s=float(item.get("duration_s", 0.0)),
                    notes=[str(n) for n in (item.get("notes") or [])],
                    steps=steps,
                )
            )
        return out

    def save(self) -> None:
        _atomic_write_json(self.path, [asdict(t) for t in self.tasks[:200]])

    def upsert(self, record: TaskRecord) -> None:
        for i, existing in enumerate(self.tasks):
            if existing.id == record.id:
                self.tasks[i] = record
                self.save()
                return
        self.tasks.insert(0, record)
        self.tasks = self.tasks[:200]
        self.save()


def write_readiness(
    settings: GuiSettings,
    *,
    key_saved: bool,
    screen_ok: bool,
    uia_ok: bool,
    mic_state: str,
    talk_problem: str | None,
    path: Path | None = None,
) -> Path:
    """Write `readiness.json` in `app_status.status_path()` so `freefall doctor` sees GUI health."""
    problems: list[str] = []
    if not screen_ok:
        problems.append("Screen capture unavailable.")
    if not uia_ok:
        problems.append("Windows UI Automation unavailable.")
    if talk_problem:
        problems.append(talk_problem)
    spec = provider_spec(settings.provider)
    model_key = "not-needed" if spec.key_account is None else ("saved" if key_saved else "missing")
    payload = {
        "version": 1,
        "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "app_path": sys.executable,
        "screen_recording": bool(screen_ok),
        "accessibility": bool(uia_ok),
        "microphone": mic_state,
        "model_key": model_key,
        "provider": settings.provider,
        "talk_shortcut_problem": talk_problem,
        "problems": problems,
    }
    target = path or app_status.status_path()
    _atomic_write_json(target, payload)
    return target


def check_uia_trusted(timeout: float = 2.0) -> bool:
    """Probe Windows UI Automation off the Qt STA thread to avoid COM reentrancy warnings."""
    result = [False]

    def _probe() -> None:
        try:
            from ..act import ax

            result[0] = bool(ax.is_trusted())
        except Exception:
            result[0] = False

    thread = threading.Thread(target=_probe, daemon=True)
    thread.start()
    thread.join(timeout=timeout)
    return result[0]
