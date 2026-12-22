from ..config import get_settings
from .base import ProviderTransientError, TextGenerationProvider


def get_text_provider() -> TextGenerationProvider:
    kind = get_settings().text_provider
    if kind == "anthropic":
        from .anthropic_provider import AnthropicProvider

        return AnthropicProvider()
    if kind == "openai":
        from .openai_text import OpenAITextProvider

        return OpenAITextProvider()
    if kind == "gemini":
        from .gemini_provider import GeminiProvider

        return GeminiProvider()
    from .mock import MockProvider

    return MockProvider()


__all__ = ["get_text_provider", "TextGenerationProvider", "ProviderTransientError"]
