from ..config import get_settings
from .base import ProviderTransientError
from .json_llm import SYSTEM, JsonLLMProvider, parse_json


class AnthropicProvider(JsonLLMProvider):
    name = "anthropic"

    def __init__(self):
        import anthropic

        s = get_settings()
        if not s.anthropic_api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set")
        self._a = anthropic
        self._client = anthropic.Anthropic(api_key=s.anthropic_api_key)
        self._model = s.anthropic_model

    def _ask(self, user: str, max_tokens: int = 4096):
        a = self._a
        try:
            resp = self._client.messages.create(
                model=self._model, max_tokens=max_tokens, system=SYSTEM,
                messages=[{"role": "user", "content": user}],
            )
        except (a.APIConnectionError, a.RateLimitError) as e:
            raise ProviderTransientError(str(e)) from e
        except a.APIStatusError as e:
            if e.status_code >= 500:
                raise ProviderTransientError(str(e)) from e
            raise
        return parse_json("".join(b.text for b in resp.content if b.type == "text"))
