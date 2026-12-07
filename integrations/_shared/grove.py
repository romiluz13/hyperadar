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
