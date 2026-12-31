"""Grove gateway key handling."""

import pytest

from _shared.grove import grove_api_key, grove_headers, reasoning_params


def test_grove_api_key_trims_surrounding_whitespace(monkeypatch):
    """A key pasted into the GH UI with a trailing newline still works."""
    monkeypatch.setenv("GROVE_API_KEY", "abc123\n")
    assert grove_api_key() == "abc123"


def test_grove_api_key_trims_leading_and_trailing_spaces(monkeypatch):
    monkeypatch.setenv("GROVE_API_KEY", "  abc123  ")
    assert grove_api_key() == "abc123"


def test_grove_api_key_missing_returns_empty(monkeypatch):
    """A missing key surfaces as an auth failure, not a header crash."""
    monkeypatch.delenv("GROVE_API_KEY", raising=False)
    assert grove_api_key() == ""


def test_grove_headers_carry_the_key_for_apim_and_bearer_providers(monkeypatch):
    """Grove (Azure APIM) reads api-key; OpenAI-compatible providers such as Gemini read Bearer."""
    monkeypatch.setenv("GROVE_API_KEY", " abc123\n")
    assert grove_headers() == {"api-key": "abc123", "Authorization": "Bearer abc123"}


@pytest.mark.parametrize(
    ("base_url", "model", "expected"),
    [
        ("https://api.openscale.so/v1", "deepseek/deepseek-v4.1-flash", {"reasoning_effort": "none"}),
        ("https://api.openscale.so/v1", "other/model", {}),
        ("https://grove.example.com/openai/v1", "deepseek/deepseek-v4.1-flash", {}),
    ],
)
def test_reasoning_is_off_only_for_deepseek_on_openscale(monkeypatch, base_url, model, expected):
    monkeypatch.setenv("GROVE_BASE_URL", base_url)
    monkeypatch.setenv("GROVE_MODEL", model)
    assert reasoning_params() == expected
