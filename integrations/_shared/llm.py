"""Chat model for the agents: any OpenAI-compatible provider, such as OpenScale, Gemini or Grove."""

import os

from langchain_openai import ChatOpenAI

from _shared.grove import grove_api_key

_GEMINI_HOST = "generativelanguage.googleapis.com"
_OPENSCALE_HOST = "api.openscale.so"
# Documented placeholder for tool calls whose real signature is unavailable.
_SKIP_SIGNATURE = "skip_thought_signature_validator"


class _GeminiChatOpenAI(ChatOpenAI):
    """Gemini rejects a replayed tool call without a thought signature; langchain-openai drops the real one."""

    def _get_request_payload(self, input_, *, stop=None, **kwargs):
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        for message in payload.get("messages", []):
            for call in message.get("tool_calls") or []:
                call.setdefault(
                    "extra_content", {"google": {"thought_signature": _SKIP_SIGNATURE}}
                )
        return payload


def build_chat_model(temperature: float) -> ChatOpenAI:
    base_url = os.environ["GROVE_BASE_URL"]
    model_class = _GeminiChatOpenAI if _GEMINI_HOST in base_url else ChatOpenAI
    return model_class(
        model=os.environ["GROVE_MODEL"],
        api_key=grove_api_key(),
        base_url=base_url,
        default_headers={"api-key": grove_api_key()},
        temperature=temperature,
        # DeepSeek on OpenScale wants reasoning_content sent back on tool turns,
        # and langchain-openai drops it.
        reasoning_effort="none" if _OPENSCALE_HOST in base_url else None,
    )
