"""Gemini text provider via the google-genai SDK Interactions API (free tier available for text models)."""
import httpx

from ..config import get_settings
from .base import ProviderTransientError
from .json_llm import SYSTEM, JsonLLMProvider, parse_json


class GeminiProvider(JsonLLMProvider):
    name = "gemini"

    def __init__(self):
        from google import genai
        from google.genai import errors

        s = get_settings()
        if not s.gemini_api_key:
            raise RuntimeError("GEMINI_API_KEY is not set")
        self._errors = errors
        self._client = genai.Client(api_key=s.gemini_api_key)
        self._model = s.gemini_model

    def _ask(self, user: str, max_tokens: int = 4096):
        try:
            interaction = self._client.interactions.create(
                model=self._model, system_instruction=SYSTEM, input=user,
                generation_config={"max_output_tokens": max_tokens},
            )
            text = interaction.output_text
        except self._errors.APIError as e:
            # 429 (free-tier rate limit) and 5xx are retried with backoff by the job runner
            if e.code == 429 or (isinstance(e.code, int) and e.code >= 500):
                raise ProviderTransientError(f"Gemini HTTP {e.code}") from e
            raise
        except (httpx.TransportError, TimeoutError) as e:
            raise ProviderTransientError(type(e).__name__) from e
        if not text:
            raise RuntimeError("Gemini returned no text (possibly blocked by a safety filter)")
        return parse_json(text)
