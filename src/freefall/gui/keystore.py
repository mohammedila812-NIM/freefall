"""API key storage in Windows Credential Manager via `keyring`."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import Mapping

SERVICE_NAME = "ai.freefall.app"
OWNER_APP_ROLE = "freefall owner app\n"
OWNER_BRAIN_ROLE = "freefall owner brain\n"
OWNER_TOKEN_ENV = "FREEFALL_OWNER_TOKEN"

KEY_ACCOUNTS: tuple[str, ...] = (
    "OPENROUTER_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "DEEPSEEK_API_KEY",
)

_PROVIDER_KEY_ACCOUNT = {
    "OpenRouter": "OPENROUTER_API_KEY",
    "OpenAI": "OPENAI_API_KEY",
    "Anthropic": "ANTHROPIC_API_KEY",
    "Gemini": "GEMINI_API_KEY",
    "DeepSeek": "DEEPSEEK_API_KEY",
}

_LIVE_VENDOR_KEY = {
    "gemini-live": "GEMINI_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "gemini-duplex": "GEMINI_API_KEY",
    "openai-realtime": "OPENAI_API_KEY",
    "realtime": "OPENAI_API_KEY",
    "openai": "OPENAI_API_KEY",
}


class KeyStore:
    """Read and write provider keys in Windows Credential Manager (never on disk)."""

    def __init__(self, service: str = SERVICE_NAME) -> None:
        self.service = service

    def get(self, account: str) -> str | None:
        try:
            import keyring

            val = keyring.get_password(self.service, account)
            return val if val else None
        except Exception:
            return None

    def has(self, account: str) -> bool:
        return self.get(account) is not None

    def set(self, account: str, secret: str) -> None:
        import keyring

        cleaned = secret.strip()
        if not cleaned:
            self.delete(account)
            return
        keyring.set_password(self.service, account, cleaned)

    def delete(self, account: str) -> None:
        try:
            import keyring
            from keyring.errors import PasswordDeleteError

            try:
                keyring.delete_password(self.service, account)
            except PasswordDeleteError:
                pass
        except Exception:
            pass

    def keys_for(self, accounts: list[str] | tuple[str, ...]) -> dict[str, str]:
        out: dict[str, str] = {}
        for account in accounts:
            val = self.get(account)
            if val:
                out[account] = val
        return out


def brain_key_accounts(provider_name: str, live_provider: str) -> list[str]:
    """Accounts handed to the brain process: selected provider, Live model, and OpenAI (STT/safety)."""
    live_vendor = live_provider.partition(":")[0].strip().lower()
    candidates = [
        _PROVIDER_KEY_ACCOUNT.get(provider_name),
        _LIVE_VENDOR_KEY.get(live_vendor),
        "OPENAI_API_KEY",
    ]
    out: list[str] = []
    for account in candidates:
        if account and account not in out:
            out.append(account)
    return out


def is_inherited_api_key_env(name: str) -> bool:
    upper = name.upper()
    return upper.endswith("_API_KEY") or upper in KEY_ACCOUNTS


def child_environment(
    base: Mapping[str, str],
    keys: Mapping[str, str],
    owner_token: str | None = None,
) -> dict[str, str]:
    """Environment for the brain process started by the GUI.

    Strips inherited `*_API_KEY` variables so only keys explicitly saved in the
    app reach its brain, mirroring `BrainLaunch.childEnvironment` on macOS.
    """
    env = {k: v for k, v in base.items() if not is_inherited_api_key_env(k)}
    env.pop(OWNER_TOKEN_ENV, None)
    given = {k: v for k, v in keys.items() if v}
    env.update(given)
    if owner_token is not None:
        env[OWNER_TOKEN_ENV] = owner_token
    env["FREEFALL_APP_KEYS"] = ",".join(sorted(given))
    env["FREEFALL_EXIT_WITH_APP"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    return env


def new_owner_token() -> str:
    return secrets.token_hex(32)


def owner_proof(token: str, role: str, nonce: str) -> str:
    return hmac.new(token.encode("utf-8"), (role + nonce).encode("utf-8"), hashlib.sha256).hexdigest()


def proofs_match(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))
