"""Windows path resolution via platformdirs and Windows locale fallback."""

from __future__ import annotations

import sys
from pathlib import Path

import platformdirs
import pytest

from freefall import app_status, config
from freefall.audio import local_speech


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only paths")
def test_windows_paths_use_platformdirs(monkeypatch):
    monkeypatch.delenv("FREEFALL_MODELS_DIR", raising=False)
    expected_data = Path(platformdirs.user_data_dir("Freefall", appauthor=False, roaming=True))
    expected_cfg = Path(platformdirs.user_config_dir("freefall", appauthor=False, roaming=True))

    assert app_status.status_path() == expected_data / "readiness.json"
    assert local_speech.models_root() == expected_data / "models"
    assert expected_cfg / "config.toml" in config._default_config_paths()


def test_windows_status_path_with_explicit_home(monkeypatch, tmp_path):
    monkeypatch.setattr(app_status, "sys", type("S", (), {"platform": "win32"})())
    assert app_status.status_path(tmp_path) == tmp_path / "AppData" / "Roaming" / "Freefall" / "readiness.json"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only locale")
def test_windows_speech_language_resolves_without_lang_env(monkeypatch):
    monkeypatch.delenv("FREEFALL_SPEECH_LANGUAGE", raising=False)
    monkeypatch.delenv("LANG", raising=False)
    lang = local_speech.language(("en", "de", "es", "fr"))
    assert lang in ("en", "de", "es", "fr")
