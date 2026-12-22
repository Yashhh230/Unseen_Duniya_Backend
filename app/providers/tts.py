"""ITextToSpeechProvider (SRS 8.2): mock for offline use, Gemini TTS for real Hindi narration."""
import base64
import io
import wave
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from abc import ABC, abstractmethod
from dataclasses import dataclass

import httpx

from ..config import gemini_key, get_settings
from .base import ProviderTransientError


@dataclass
class TTSResult:
    data: bytes  # WAV
    mime: str
    duration_sec: float
    model: str
    voice: str


def wav_duration(data: bytes) -> float:
    with wave.open(io.BytesIO(data)) as w:
        return w.getnframes() / float(w.getframerate())


def pcm_to_wav(pcm: bytes, rate: int = 24000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


class TextToSpeechProvider(ABC):
    name = "base"
    cost_usd_per_scene = 0.0

    @abstractmethod
    def synthesize(self, text: str, hint_seconds: float) -> TTSResult: ...


class MockTTSProvider(TextToSpeechProvider):
    """Silent WAV of the scene's estimated length. Lets the whole pipeline run offline; it speaks nothing."""
    name = "mock"

    def synthesize(self, text, hint_seconds):
        secs = max(1.0, float(hint_seconds))
        rate = 24000
        return TTSResult(pcm_to_wav(b"\x00\x00" * int(rate * secs), rate), "audio/wav", secs, "mock-silence", "none")


class GeminiTTSProvider(TextToSpeechProvider):
    """Gemini TTS through the google-genai Interactions API (Hindi supported; free tier per Google's pricing page)."""
    name = "gemini"
    DEADLINE_SEC = 25

    def __init__(self):
        from google import genai
        from google.genai import errors

        s = get_settings()
        key = gemini_key(s)
        if not key:
            raise RuntimeError("GEMINI_API_KEY is not set")
        self._errors = errors
        self._client = genai.Client(api_key=key, http_options={"api_version": "v1beta", "timeout": 90_000})  # ms; a hung call must fail and retry, not block forever
        self._model, self._voice = s.gemini_tts_model, s.gemini_voice
        self.cost_usd_per_scene = s.tts_cost_usd_per_scene

    def synthesize(self, text, hint_seconds):
        """Gemini TTS sometimes hangs without answering and the SDK timeout does not always fire,
        so each attempt runs in a worker thread with a hard deadline and is retried."""
        last: Exception | None = None
        for _ in range(4):
            ex = ThreadPoolExecutor(max_workers=1)
            fut = ex.submit(self._call, text)
            try:
                return fut.result(timeout=self.DEADLINE_SEC)
            except FutureTimeout:
                last = ProviderTransientError(f"Gemini TTS gave no answer in {self.DEADLINE_SEC}s")
            except ProviderTransientError as e:
                last = e
            finally:
                ex.shutdown(wait=False, cancel_futures=True)
        raise last  # type: ignore[misc]

    def _call(self, text):
        try:
            it = self._client.interactions.create(
                model=self._model,
                input=[{"type": "user_input", "content": [{
                    "type": "text", "text": text,
                    "annotations": [{"type": "speech_metadata", "style": "calm, authoritative documentary narrator, measured pace"}],
                }]}],
                response_format={"type": "audio"},
                generation_config={"speech_config": [{"voice": self._voice}]},
            )
            audio = it.output_audio
        except self._errors.APIError as e:
            if e.code == 429 or (isinstance(e.code, int) and e.code >= 500):
                raise ProviderTransientError(f"Gemini TTS HTTP {e.code}") from e
            raise
        except (httpx.TransportError, TimeoutError) as e:
            raise ProviderTransientError(type(e).__name__) from e
        if audio is None or not audio.data:
            raise RuntimeError("Gemini returned no audio")
        data = base64.b64decode(audio.data)
        if data[:4] != b"RIFF":  # raw 24 kHz mono PCM
            data = pcm_to_wav(data)
        return TTSResult(data, "audio/wav", wav_duration(data), self._model, self._voice)


def get_tts_provider() -> TextToSpeechProvider:
    if get_settings().tts_provider == "gemini":
        return GeminiTTSProvider()
    return MockTTSProvider()
