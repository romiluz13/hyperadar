"""Grove gateway (Azure APIM) access helpers.

The GitHub Actions web UI stores pasted secrets verbatim, including any
trailing newline. A newline is an illegal HTTP header value, so httpx
fails with ``LocalProtocolError: Illegal header value`` before the request
is ever sent. Always read the key through :func:`grove_api_key`.
"""

import os


def grove_api_key() -> str:
    """Return the Grove subscription key with surrounding whitespace trimmed."""
    return os.environ.get("GROVE_API_KEY", "").strip()


def grove_headers() -> dict[str, str]:
    """Auth headers for a direct chat-completions call.

    Grove (Azure APIM) reads ``api-key``; OpenAI-compatible providers such as Gemini read ``Authorization``.
    """
    key = grove_api_key()
    return {"api-key": key, "Authorization": f"Bearer {key}"}


def reasoning_params() -> dict[str, str]:
    """Turn reasoning off for DeepSeek on OpenScale; nothing for other providers.

    It is on by default there, slows the short calls here, and has to be sent
    back on tool turns, which langchain-openai does not do.
    """
    on_openscale = "api.openscale.so" in os.environ.get("GROVE_BASE_URL", "")
    if on_openscale and os.environ.get("GROVE_MODEL", "").startswith("deepseek/"):
        return {"reasoning_effort": "none"}
    return {}
