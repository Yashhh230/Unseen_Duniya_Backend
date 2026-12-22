"""Text provider for any OpenAI-compatible server: POST {OPENAI_BASE_URL}/chat/completions."""
import httpx

from ..config import get_settings
from .base import ProviderTransientError
from .json_llm import SYSTEM, JsonLLMProvider, parse_json


class OpenAITextProvider(JsonLLMProvider):
    name = "openai"

    def __init__(self):
        s = get_settings()
        if not s.openai_api_key:
            raise RuntimeError("OPENAI_API_KEY is not set")
        self._s = s

    def _ask(self, user: str, max_tokens: int = 4096):
        s = self._s
        try:
            r = httpx.post(
                f"{s.openai_base_url.rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {s.openai_api_key}"},
                json={"model": s.openai_text_model, "max_tokens": max_tokens,
                      "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]},
                timeout=180,
            )
        except httpx.TransportError as e:
            raise ProviderTransientError(type(e).__name__) from e
        if r.status_code == 429 or r.status_code >= 500:
            raise ProviderTransientError(f"HTTP {r.status_code}")
        if r.status_code >= 400:
            raise RuntimeError(f"Text API error HTTP {r.status_code}: {r.text[:300]}")
        try:
            text = r.json()["choices"][0]["message"]["content"]
        except (KeyError, IndexError, ValueError) as e:
            raise RuntimeError(f"Unexpected response shape: {r.text[:200]}") from e
        if not text:
            raise RuntimeError("Model returned empty text")
        return parse_json(text)
