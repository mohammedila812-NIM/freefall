"""Launch and supervise the local Freefall brain (`freefall.cli serve`)."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from .keystore import (
    KeyStore,
    brain_key_accounts,
    child_environment,
    new_owner_token,
)
from .settings_store import GuiSettings, brain_log_path

MAX_PORT_SCAN = 10
START_TIMEOUT_S = 25.0


@dataclass(frozen=True)
class OwnerConnection:
    url: str
    token: str


def parse_local_endpoint(url: str) -> tuple[str, int, str] | None:
    """Return `(host, port, path)` when `url` is a loopback ws:// endpoint, else None."""
    try:
        parts = urlparse(url)
    except ValueError:
        return None
    if parts.scheme != "ws":
        return None
    host = (parts.hostname or "").lower()
    if host not in ("127.0.0.1", "localhost", "::1"):
        return None
    port = parts.port or 8765
    path = parts.path or "/v1/session"
    return host, port, path


def is_port_listening(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _brain_command(host: str, port: int, provider_spec: str, extra_args: list[str]) -> list[str]:
    base = [sys.executable] if not getattr(sys, "frozen", False) else [sys.executable, "--brain-serve"]
    if not getattr(sys, "frozen", False):
        base += ["-m", "freefall.cli", "serve"]
    return [
        *base,
        "--host",
        host,
        "--port",
        str(port),
        "--provider",
        provider_spec,
        "--only-named-hosted",
        *extra_args,
    ]


class BrainProcessManager:
    """Owns the child brain process started by the Windows GUI."""

    def __init__(self, keystore: KeyStore | None = None, log_path: Path | None = None) -> None:
        self.keystore = keystore or KeyStore()
        self.log_path = log_path or brain_log_path()
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._owner_token: str | None = None
        self._bound_url: str | None = None
        self._spec: str | None = None
        self._extra_args: tuple[str, ...] = ()
        self._key_fingerprint: tuple[tuple[str, str], ...] = ()
        self.moved_note: str | None = None

    @property
    def running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def owner_connection(self, requested_url: str) -> OwnerConnection | None:
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                return None
            if self._owner_token and self._bound_url:
                return OwnerConnection(url=self._bound_url, token=self._owner_token)
            return None

    def ensure(
        self,
        settings: GuiSettings,
        *,
        provider_spec: str | None = None,
        extra_args: list[str] | None = None,
        keys: dict[str, str] | None = None,
    ) -> tuple[str, str | None]:
        """Ensure our owned brain is running. Returns `(outcome, detail)` where outcome is
        `'started' | 'already_running' | 'foreign_listener' | 'failed'`."""
        endpoint = parse_local_endpoint(settings.brain_url)
        if endpoint is None:
            return "failed", "Brain URL is not a local ws:// endpoint."
        host, base_port, path = endpoint
        spec = provider_spec or settings.spec
        args = tuple(extra_args if extra_args is not None else settings.serve_arguments())
        if keys is None:
            accounts = brain_key_accounts(settings.provider, settings.live_provider)
            keys = self.keystore.keys_for(accounts)
        fp = tuple(sorted(keys.items()))

        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                if (self._spec, self._extra_args, self._key_fingerprint) == (spec, args, fp):
                    return "already_running", self._bound_url
                self._stop_locked()

            if is_port_listening(host, base_port):
                # Another process already holds base_port; match Mac's foreignListenerNote.
                return "foreign_listener", (
                    f"Another program is already using port {base_port}, so Freefall did not connect to it. "
                    "Stop that brain, or turn off 'Start the brain automatically' in Settings > General."
                )

            chosen_port = base_port
            for offset in range(MAX_PORT_SCAN):
                cand = base_port + offset
                if cand > 65535:
                    break
                if not is_port_listening(host, cand):
                    chosen_port = cand
                    break
            else:
                return "failed", f"Ports {base_port}-{base_port + MAX_PORT_SCAN - 1} are all in use."

            self.moved_note = (
                f"Port {base_port} was busy, so the brain started on {chosen_port}."
                if chosen_port != base_port
                else None
            )
            token = new_owner_token()
            env = child_environment(os.environ, keys, owner_token=token)
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            log_fh = self.log_path.open("a", encoding="utf-8")
            argv = _brain_command(host, chosen_port, spec, list(args))
            kwargs: dict = {
                "stdin": subprocess.PIPE,
                "stdout": log_fh,
                "stderr": subprocess.STDOUT,
                "env": env,
            }
            if sys.platform == "win32":
                kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
            try:
                proc = subprocess.Popen(argv, **kwargs)
            except OSError as exc:
                log_fh.close()
                return "failed", f"Could not start brain process: {exc.strerror or exc}"
            log_fh.close()

            self._proc = proc
            self._owner_token = token
            self._bound_url = f"ws://{host}:{chosen_port}{path}"
            self._spec = spec
            self._extra_args = args
            self._key_fingerprint = fp

        deadline = time.monotonic() + START_TIMEOUT_S
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                tail = self._read_log_tail()
                self.stop()
                return "failed", f"Brain exited early ({proc.returncode}): {tail or 'see brain.log'}"
            if is_port_listening(host, chosen_port, timeout=0.2):
                return "started", self._bound_url
            time.sleep(0.15)
        self.stop()
        return "failed", f"Brain did not listen on {host}:{chosen_port} within {START_TIMEOUT_S:.0f} s."

    def _read_log_tail(self, lines: int = 4) -> str:
        try:
            text = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            return " | ".join(line.strip() for line in text[-lines:] if line.strip())[-240:]
        except OSError:
            return ""

    def _stop_locked(self) -> None:
        proc = self._proc
        self._proc = None
        self._owner_token = None
        self._bound_url = None
        if proc is None:
            return
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
        except OSError:
            pass
        if proc.poll() is None:
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2.0)

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()
