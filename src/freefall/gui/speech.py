"""Spoken replies for the Windows GUI: Windows SAPI (on-device) + optional OpenAI TTS."""

from __future__ import annotations

import io
import os
import sys
import threading
import wave
from collections import deque
from typing import Callable, Iterable, Protocol

CLOUD_VOICES: tuple[str, ...] = (
    "alloy",
    "ash",
    "coral",
    "echo",
    "fable",
    "nova",
    "onyx",
    "sage",
    "shimmer",
)

OPENAI_SPEECH_ENDPOINT = "https://api.openai.com/v1/audio/speech"
OPENAI_TTS_MODEL = "gpt-4o-mini-tts"
_MAX_TEXT = 4000
_PCM_CHUNK_BYTES = 4800  # 100 ms of 24 kHz mono PCM16

_SVS_FLAGS_ASYNC = 1
_SVS_PURGE_BEFORE_SPEAK = 2


class SpeechEngine(Protocol):
    name: str

    def speak(self, text: str) -> None: ...
    def stop(self) -> None: ...
    def close(self) -> None: ...


def rate_to_sapi(rate: float) -> int:
    """Convert normalized 0..1 slider rate (0.5 normal) to SAPI Rate (-10..10)."""
    clamped = max(0.0, min(1.0, float(rate)))
    return max(-10, min(10, round((clamped - 0.5) * 20)))


def rate_to_speed(rate: float) -> float:
    """Convert normalized 0..1 slider rate (0.5 normal) to OpenAI speed (0.5..2.0)."""
    clamped = max(0.0, min(1.0, float(rate)))
    return round(pow(2.0, (clamped - 0.5) * 2.0), 2)


def list_sapi_voices(timeout: float = 2.0) -> list[tuple[str, str]]:
    """Return `[(voice_id, description), ...]` from Windows SAPI on a worker COM thread."""
    if sys.platform != "win32":
        return []
    out: list[tuple[str, str]] = []

    def _probe() -> None:
        try:
            import pythoncom
            import win32com.client

            pythoncom.CoInitialize()
            try:
                def _collect() -> None:
                    sp = win32com.client.Dispatch("SAPI.SpVoice")
                    voices = sp.GetVoices()
                    for i in range(voices.Count):
                        tok = voices.Item(i)
                        vid = str(getattr(tok, "Id", "") or "")
                        desc = str(tok.GetDescription() or vid)
                        if vid:
                            out.append((vid, desc))

                _collect()
            finally:
                pythoncom.CoUninitialize()
        except Exception:
            pass

    t = threading.Thread(target=_probe, daemon=True)
    t.start()
    t.join(timeout=timeout)
    return out


class _SapiBackend:
    """Owns a single-thread COM `SAPI.SpVoice` instance (created on caller thread)."""

    def __init__(self, voice_id: str, sapi_rate: int) -> None:
        import pythoncom
        import win32com.client

        self._pythoncom = pythoncom
        pythoncom.CoInitialize()
        self._sp = win32com.client.Dispatch("SAPI.SpVoice")
        self._sp.Rate = sapi_rate
        if voice_id:
            try:
                voices = self._sp.GetVoices()
                for i in range(voices.Count):
                    tok = voices.Item(i)
                    if str(getattr(tok, "Id", "")) == voice_id:
                        self._sp.Voice = tok
                        break
            except Exception:
                pass

    def speak_async(self, text: str) -> None:
        self._sp.Speak(text, _SVS_FLAGS_ASYNC)

    def wait_slice(self, ms: int) -> bool:
        """Return True when SAPI finished speaking cleanly."""
        self._pythoncom.PumpWaitingMessages()
        return bool(self._sp.WaitUntilDone(ms))

    def purge(self) -> None:
        try:
            self._sp.Speak("", _SVS_FLAGS_ASYNC | _SVS_PURGE_BEFORE_SPEAK)
        except Exception:
            pass

    def close(self) -> None:
        try:
            self.purge()
        finally:
            self._sp = None
            self._pythoncom.PumpWaitingMessages()
            try:
                self._pythoncom.CoUninitialize()
            except Exception:
                pass


class SystemSpeech:
    """On-device speech engine backed by Windows SAPI (`SAPI.SpVoice`)."""

    name = "system"

    def __init__(
        self,
        voice: str = "",
        rate: float = 0.5,
        *,
        backend_factory: Callable[[str, int], object] | None = None,
    ) -> None:
        self.voice = voice
        self.rate = rate
        self._sapi_rate = rate_to_sapi(rate)
        self._factory = backend_factory
        self._cond = threading.Condition()
        self._queue: deque[tuple[int, str]] = deque()
        self._gen = 0
        self._closed = False
        self._thread: threading.Thread | None = None
        if sys.platform == "win32" or backend_factory is not None:
            self._thread = threading.Thread(target=self._run, name="freefall-sapi", daemon=True)
            self._thread.start()

    def speak(self, text: str) -> None:
        cleaned = text.strip()
        if not cleaned or self._closed:
            return
        with self._cond:
            self._queue.append((self._gen, cleaned[:_MAX_TEXT]))
            self._cond.notify_all()

    def stop(self) -> None:
        with self._cond:
            self._gen += 1
            self._queue.clear()
            self._cond.notify_all()

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._gen += 1
            self._queue.clear()
            self._cond.notify_all()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def _run(self) -> None:
        backend = None
        try:
            backend = (
                self._factory(self.voice, self._sapi_rate)
                if self._factory is not None
                else _SapiBackend(self.voice, self._sapi_rate)
            )
        except Exception:
            backend = None
        if backend is None:
            return
        try:
            while True:
                with self._cond:
                    while not self._queue and not self._closed:
                        self._cond.wait(timeout=0.5)
                    if self._closed:
                        break
                    gen, text = self._queue.popleft()
                if gen != self._gen:
                    continue
                try:
                    backend.speak_async(text)
                    while not backend.wait_slice(50):
                        if self._closed or gen != self._gen:
                            backend.purge()
                            break
                except Exception:
                    pass
        finally:
            backend.close()


def _pcm16_to_wav(pcm: bytes, sample_rate: int = 24000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


def _default_pcm_play(pcm_chunks: Iterable[bytes], is_cancelled: Callable[[], bool]) -> bool:
    """Play streamed 24 kHz mono PCM16 using sounddevice if available, else winsound WAV."""
    try:
        import numpy as np
        import sounddevice as sd

        with sd.RawOutputStream(samplerate=24000, channels=1, dtype="int16") as stream:
            played = False
            for chunk in pcm_chunks:
                if is_cancelled():
                    return played
                even = len(chunk) - (len(chunk) % 2)
                if even > 0:
                    arr = np.frombuffer(chunk[:even], dtype=np.int16)
                    stream.write(arr.tobytes())
                    played = True
            return played
    except ImportError:
        pass

    buf = bytearray()
    for chunk in pcm_chunks:
        if is_cancelled():
            return False
        buf.extend(chunk)
    even = len(buf) - (len(buf) % 2)
    if even <= 0 or is_cancelled():
        return False
    if sys.platform != "win32":
        return True
    import time
    import winsound

    wav_bytes = _pcm16_to_wav(bytes(buf[:even]), 24000)
    dur_s = (even / 2.0) / 24000.0
    winsound.PlaySound(wav_bytes, winsound.SND_MEMORY | winsound.SND_ASYNC)
    end = time.monotonic() + dur_s + 0.05
    while time.monotonic() < end:
        if is_cancelled():
            winsound.PlaySound(None, winsound.SND_PURGE)
            return True
        time.sleep(0.05)
    return True


def _default_openai_fetch(key: str, voice: str, speed: float, text: str) -> Iterable[bytes]:
    import httpx

    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    body = {
        "model": OPENAI_TTS_MODEL,
        "input": text,
        "voice": voice,
        "response_format": "pcm",
        "speed": speed,
    }
    with httpx.Client(timeout=20.0) as client:
        with client.stream("POST", OPENAI_SPEECH_ENDPOINT, headers=headers, json=body) as resp:
            if not (200 <= resp.status_code < 300):
                raise RuntimeError(f"HTTP {resp.status_code}")
            for chunk in resp.iter_bytes(chunk_size=_PCM_CHUNK_BYTES):
                if chunk:
                    yield chunk


class OpenAISpeech:
    """Optional cloud speech engine using OpenAI `gpt-4o-mini-tts` with SAPI fallback."""

    name = "openai"

    def __init__(
        self,
        key: str,
        voice: str = "alloy",
        rate: float = 0.5,
        *,
        fallback: SpeechEngine | None = None,
        on_error: Callable[[str], None] | None = None,
        fetch: Callable[[str, str, float, str], Iterable[bytes]] | None = None,
        player: Callable[[Iterable[bytes], Callable[[], bool]], bool] | None = None,
    ) -> None:
        self.key = key
        self.voice = voice if voice in CLOUD_VOICES else "alloy"
        self.speed = rate_to_speed(rate)
        self.fallback = fallback
        self.on_error = on_error
        self._fetch = fetch or _default_openai_fetch
        self._player = player or _default_pcm_play
        self._cond = threading.Condition()
        self._queue: deque[tuple[int, str]] = deque()
        self._gen = 0
        self._closed = False
        self._thread = threading.Thread(target=self._run, name="freefall-openai-tts", daemon=True)
        self._thread.start()

    def speak(self, text: str) -> None:
        cleaned = text.strip()
        if not cleaned or self._closed:
            return
        with self._cond:
            self._queue.append((self._gen, cleaned[:_MAX_TEXT]))
            self._cond.notify_all()

    def stop(self) -> None:
        with self._cond:
            self._gen += 1
            self._queue.clear()
            self._cond.notify_all()
        if sys.platform == "win32":
            try:
                import winsound

                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:
                pass
        if self.fallback is not None:
            self.fallback.stop()

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._gen += 1
            self._queue.clear()
            self._cond.notify_all()
        if self._thread.is_alive():
            self._thread.join(timeout=1.5)
        if self.fallback is not None:
            self.fallback.close()

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._queue and not self._closed:
                    self._cond.wait(timeout=0.5)
                if self._closed:
                    break
                gen, text = self._queue.popleft()
            if gen != self._gen:
                continue
            played = False
            try:
                chunks = self._fetch(self.key, self.voice, self.speed, text)
                played = self._player(chunks, lambda g=gen: self._closed or g != self._gen)
            except Exception as exc:
                if self._closed or gen != self._gen:
                    continue
                if self.on_error is not None:
                    self.on_error(f"Cloud voice failed ({exc}); using Windows SAPI.")
                if not played and self.fallback is not None:
                    self.fallback.speak(text)


def make_speech_engine(
    voice_on: bool,
    *,
    engine: str = "system",
    voice: str = "",
    rate: float = 0.5,
    openai_key: str | None = None,
    on_error: Callable[[str], None] | None = None,
) -> SpeechEngine | None:
    """Create the configured speech engine, or None when spoken replies are off."""
    if not voice_on:
        return None
    local = SystemSpeech(voice=voice if engine == "system" else "", rate=rate)
    cleaned_key = (openai_key or "").strip() or os.environ.get("OPENAI_API_KEY", "").strip()
    if engine == "openai" and cleaned_key:
        return OpenAISpeech(
            cleaned_key,
            voice=voice or "alloy",
            rate=rate,
            fallback=local,
            on_error=on_error,
        )
    return local
