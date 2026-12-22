import httpx
import pytest

from app.providers import ProviderTransientError
from app.providers.openai_text import OpenAITextProvider


def make(monkeypatch, handler):
    p = OpenAITextProvider.__new__(OpenAITextProvider)
    p._s = type("S", (), {"openai_base_url": "https://llm.example/v1/", "openai_api_key": "k", "openai_text_model": "m"})()
    monkeypatch.setattr(httpx, "post", handler)
    return p


def resp(status, body):
    return httpx.Response(status, json=body, request=httpx.Request("POST", "https://x"))


def test_calls_configured_url_and_parses(monkeypatch):
    seen = {}

    def handler(url, **kw):
        seen.update(url=url, auth=kw["headers"]["Authorization"], model=kw["json"]["model"])
        return resp(200, {"choices": [{"message": {"content": '```json\n[{"text":"c","claim_type":"Fact"}]\n```'}}]})

    out = make(monkeypatch, handler).propose_claims({"title": "T"})
    assert out[0]["text"] == "c"
    assert seen == {"url": "https://llm.example/v1/chat/completions", "auth": "Bearer k", "model": "m"}


@pytest.mark.parametrize("code", [429, 502])
def test_transient(monkeypatch, code):
    with pytest.raises(ProviderTransientError):
        make(monkeypatch, lambda *a, **k: resp(code, {})).suggest_topics(None, 1, [])


def test_permanent_and_bad_shape(monkeypatch):
    with pytest.raises(RuntimeError, match="401"):
        make(monkeypatch, lambda *a, **k: resp(401, {"error": "no"})).suggest_topics(None, 1, [])
    with pytest.raises(RuntimeError, match="shape"):
        make(monkeypatch, lambda *a, **k: resp(200, {"x": 1})).suggest_topics(None, 1, [])
