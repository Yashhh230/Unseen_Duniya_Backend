"""Gemini provider logic against a fake client (no network, no key)."""
import pytest
from google.genai import errors

from app.providers import ProviderTransientError
from app.providers.gemini_provider import GeminiProvider


class FakeInteraction:
    def __init__(self, text):
        self.output_text = text


class FakeInteractions:
    def __init__(self, behaviour):
        self.behaviour, self.calls = behaviour, []

    def create(self, **kw):
        self.calls.append(kw)
        r = self.behaviour
        if isinstance(r, Exception):
            raise r
        return FakeInteraction(r)


def make(behaviour):
    p = GeminiProvider.__new__(GeminiProvider)
    p._errors, p._model = errors, "test-model"
    fake = type("C", (), {})()
    fake.interactions = FakeInteractions(behaviour)
    p._client = fake
    return p, fake.interactions


def test_parses_fenced_json_and_sends_system_instruction():
    p, i = make('```json\n[{"text": "a claim", "claim_type": "Fact"}]\n```')
    out = p.propose_claims({"title": "T"})
    assert out == [{"text": "a claim", "claim_type": "Fact"}]
    assert i.calls[0]["model"] == "test-model" and "JSON" in i.calls[0]["system_instruction"]


@pytest.mark.parametrize("code", [429, 500, 503])
def test_rate_limit_and_server_errors_are_transient(code):
    p, _ = make(errors.APIError(code, {"error": {"message": "x"}}))
    with pytest.raises(ProviderTransientError):
        p.suggest_topics(None, 3, [])


def test_client_error_is_permanent():
    p, _ = make(errors.APIError(400, {"error": {"message": "bad request"}}))
    with pytest.raises(errors.APIError):
        p.suggest_topics(None, 3, [])


def test_empty_text_is_an_error():
    p, _ = make("")
    with pytest.raises(RuntimeError):
        p.suggest_topics(None, 3, [])
