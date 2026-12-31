"""Chat model construction for Grove, Gemini and OpenScale."""

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from _shared.llm import build_chat_model

GEMINI = "https://generativelanguage.googleapis.com/v1beta/openai"
GROVE = "https://grove.example.com/openai/v1"


def _tool_call_messages():
    return [
        HumanMessage(content="find candidates"),
        AIMessage(content="", tool_calls=[{"name": "fetch", "args": {}, "id": "call_1"}]),
        ToolMessage(content="repo-a", tool_call_id="call_1"),
    ]


def _replayed_tool_calls(payload):
    return [c for m in payload["messages"] for c in (m.get("tool_calls") or [])]


def test_gemini_replayed_tool_calls_carry_the_skip_signature(monkeypatch):
    """Gemini 400s a replayed tool call without a thought signature; the library drops the real one."""
    monkeypatch.setenv("GROVE_API_KEY", "k")
    monkeypatch.setenv("GROVE_BASE_URL", GEMINI)
    monkeypatch.setenv("GROVE_MODEL", "gemini-4-hydrogen")
    payload = build_chat_model(temperature=0)._get_request_payload(_tool_call_messages())
    calls = _replayed_tool_calls(payload)
    assert calls
    assert calls[0]["extra_content"] == {
        "google": {"thought_signature": "skip_thought_signature_validator"}
    }


def test_grove_requests_are_left_unchanged(monkeypatch):
    monkeypatch.setenv("GROVE_API_KEY", "k")
    monkeypatch.setenv("GROVE_BASE_URL", GROVE)
    monkeypatch.setenv("GROVE_MODEL", "some-model")
    payload = build_chat_model(temperature=0.7)._get_request_payload(_tool_call_messages())
    assert all("extra_content" not in c for c in _replayed_tool_calls(payload))


def test_openscale_requests_turn_reasoning_off(monkeypatch):
    """OpenScale wants DeepSeek's reasoning_content replayed on tool turns; the library drops it."""
    monkeypatch.setenv("GROVE_API_KEY", "k")
    monkeypatch.setenv("GROVE_BASE_URL", "https://api.openscale.so/v1")
    monkeypatch.setenv("GROVE_MODEL", "deepseek/deepseek-v4.1-flash")
    payload = build_chat_model(temperature=0.7)._get_request_payload(_tool_call_messages())
    assert payload["reasoning_effort"] == "none"
