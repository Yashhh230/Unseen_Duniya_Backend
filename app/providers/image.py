"""IImageGenerationProvider (SRS 8.2): mock for offline use, OpenAI-compatible adapter for real images."""
import base64
import hashlib
from abc import ABC, abstractmethod
from dataclasses import dataclass
from textwrap import wrap

import httpx

from ..config import get_settings
from .base import ProviderTransientError

SIZES = {"16:9": (1920, 1080), "9:16": (1080, 1920), "1:1": (1024, 1024)}


@dataclass
class ImageResult:
    data: bytes
    mime: str
    width: int
    height: int
    model: str
    request_id: str = ""


class ImageGenerationProvider(ABC):
    name = "base"
    cost_usd = 0.0  # estimated cost per image

    @abstractmethod
    def generate(self, prompt: str, aspect_ratio: str, seed: int | None) -> ImageResult: ...


class MockImageProvider(ImageGenerationProvider):
    """Deterministic PNG placeholder (renderable by FFmpeg). Clearly labelled; never mistaken for a real generation."""
    name = "mock"

    def generate(self, prompt, aspect_ratio, seed):
        import io

        from PIL import Image, ImageDraw, ImageFont

        w, h = SIZES[aspect_ratio]
        d = hashlib.sha256(f"{prompt}|{seed}".encode()).digest()
        c1, c2 = tuple(d[0:3]), tuple(d[3:6])
        # diagonal-ish gradient built from a small image scaled up (cheap and smooth)
        small = Image.new("RGB", (64, 64))
        px = small.load()
        for y in range(64):
            for x in range(64):
                t = (x + y) / 126
                px[x, y] = tuple(int((c1[i] * (1 - t) + c2[i] * t) * 0.65) for i in range(3))
        img = small.resize((w, h), Image.BILINEAR)
        draw = ImageDraw.Draw(img)
        size = max(18, h // 26)
        font = ImageFont.load_default(size=size)
        draw.text((w // 2, size * 2), "MOCK PLACEHOLDER IMAGE", fill=(245, 185, 66), font=font, anchor="mm")
        lines = wrap(prompt.split("\n\n")[0], 44)[:8]
        y0 = h // 2 - len(lines) * size // 2
        for i, line in enumerate(lines):
            draw.text((w // 2, y0 + i * int(size * 1.3)), line, fill=(255, 255, 255), font=font, anchor="mm")
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return ImageResult(buf.getvalue(), "image/png", w, h, "mock-png", "")


class OpenAIImageProvider(ImageGenerationProvider):
    """OpenAI-style POST {base}/images/generations returning base64. Seeds are not supported by this API.
    Written to the documented request shape but not exercised against the live API in this repo's tests."""
    name = "openai"
    SIZE_MAP = {"16:9": ("1536x1024", 1536, 1024), "9:16": ("1024x1536", 1024, 1536), "1:1": ("1024x1024", 1024, 1024)}

    def __init__(self):
        s = get_settings()
        if not s.openai_api_key:
            raise RuntimeError("OPENAI_API_KEY is not set")
        self._s = s
        self.cost_usd = s.image_cost_usd

    def generate(self, prompt, aspect_ratio, seed):
        s = self._s
        size, w, h = self.SIZE_MAP[aspect_ratio]
        try:
            r = httpx.post(
                f"{s.openai_base_url.rstrip('/')}/images/generations",
                headers={"Authorization": f"Bearer {s.openai_api_key}"},
                json={"model": s.image_model, "prompt": prompt, "size": size, "n": 1},
                timeout=180,
            )
        except httpx.TransportError as e:
            raise ProviderTransientError(type(e).__name__) from e
        if r.status_code == 429 or r.status_code >= 500:
            raise ProviderTransientError(f"HTTP {r.status_code}")
        if r.status_code >= 400:
            raise RuntimeError(f"Image API error HTTP {r.status_code}: {r.text[:300]}")
        item = r.json()["data"][0]
        if "b64_json" not in item:
            raise RuntimeError("Image API returned no b64_json")
        return ImageResult(base64.b64decode(item["b64_json"]), "image/png", w, h, s.image_model,
                           r.headers.get("x-request-id", ""))


class GeminiImageProvider(ImageGenerationProvider):
    """Gemini image models (Nano Banana family) via the google-genai Interactions API. Paid tier only."""
    name = "gemini"
    DEADLINE_SEC = 90
    STYLE = "Photorealistic cinematic still frame, natural lighting, realistic Indian setting and people where relevant. No text, captions, logos or watermarks in the image."

    def __init__(self):
        from google import genai
        from google.genai import errors

        from ..config import gemini_key

        s = get_settings()
        key = gemini_key(s)
        if not key:
            raise RuntimeError("GEMINI_API_KEY is not set")
        self._errors = errors
        self._client = genai.Client(api_key=key, http_options={"api_version": "v1beta", "timeout": 120_000})
        self._model, self._size = s.gemini_image_model, s.gemini_image_size
        self.cost_usd = s.image_cost_usd

    def _call(self, prompt: str, aspect_ratio: str):
        try:
            it = self._client.interactions.create(
                model=self._model,
                input=f"{prompt}\n\n{self.STYLE}",
                response_format={"type": "image", "mime_type": "image/jpeg", "aspect_ratio": aspect_ratio, "image_size": self._size},
            )
            img = it.output_image
        except self._errors.APIError as e:
            if e.code == 429 or (isinstance(e.code, int) and e.code >= 500):
                raise ProviderTransientError(f"Gemini image HTTP {e.code}") from e
            raise
        except (httpx.TransportError, TimeoutError) as e:
            raise ProviderTransientError(type(e).__name__) from e
        if img is None or not img.data:
            raise RuntimeError("Gemini returned no image (the prompt may have been blocked by safety filters)")
        return base64.b64decode(img.data), getattr(img, "mime_type", None) or "image/jpeg"

    def generate(self, prompt, aspect_ratio, seed):
        import io
        from concurrent.futures import ThreadPoolExecutor
        from concurrent.futures import TimeoutError as FutureTimeout

        from PIL import Image

        last: Exception | None = None
        for _ in range(3):  # a hung call must fail and retry rather than block the job
            ex = ThreadPoolExecutor(max_workers=1)
            fut = ex.submit(self._call, prompt, aspect_ratio)
            try:
                data, mime = fut.result(timeout=self.DEADLINE_SEC)
                w, h = Image.open(io.BytesIO(data)).size
                return ImageResult(data, mime, w, h, self._model, "")
            except FutureTimeout:
                last = ProviderTransientError(f"Gemini image gave no answer in {self.DEADLINE_SEC}s")
            except ProviderTransientError as e:
                last = e
            finally:
                ex.shutdown(wait=False, cancel_futures=True)
        raise last  # type: ignore[misc]


def get_image_provider() -> ImageGenerationProvider:
    if get_settings().image_provider == "gemini":
        return GeminiImageProvider()
    if get_settings().image_provider == "openai":
        return OpenAIImageProvider()
    return MockImageProvider()
