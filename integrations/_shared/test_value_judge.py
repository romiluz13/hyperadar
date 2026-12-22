"""The value judge at its public call, with Gemini faked at the network edge.

The reply shape is the one ``gemini-4-hydrogen`` returned on 2026-12-22.
"""

import json

import httpx
import pytest

from _shared import value_judge
from _shared.value_judge import JudgeUnavailable, judge

_GOOD = {
    "relevant": True,
    "useful": 5,
    "new": 4,
    "tryable": 3,
    "substance": 4,
    "reason": "Runs big models on a laptop.",
}


@pytest.fixture(autouse=True)
def key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key\n")
    monkeypatch.setattr(value_judge, "_RETRY_WAIT_SECONDS", 0)


def _entries_in(request: httpx.Request) -> list[dict]:
    text = json.loads(request.content)["contents"][0]["parts"][0]["text"]
    return json.loads(text)


def _reply(verdicts: list[dict]) -> httpx.Response:
    text = json.dumps(verdicts)
    return httpx.Response(
        200,
        json={
            "candidates": [
                {"content": {"parts": [{"text": text, "thoughtSignature": "x"}]}}
            ]
        },
    )


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_each_item_gets_its_own_judgement_by_key():
    def gemini(request):
        return _reply(
            [
                {**_GOOD, "id": e["id"], "relevant": e["title"] != "vodka"}
                for e in reversed(_entries_in(request))
            ]
        )

    async with _client(gemini) as client:
        judged = await judge(
            {"a/strata": {"title": "strata"}, "b/vodka": {"title": "vodka"}},
            client=client,
        )

    assert judged["a/strata"].relevant is True
    assert judged["a/strata"].reason == "Runs big models on a laptop."
    assert judged["b/vodka"].relevant is False


async def test_without_a_key_the_judge_is_off(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY")

    with pytest.raises(JudgeUnavailable):
        await judge({"a/b": {"title": "b"}})


async def test_an_outage_is_not_a_day_without_good_items():
    async with _client(lambda request: httpx.Response(503)) as client:
        with pytest.raises(JudgeUnavailable):
            await judge({"a/b": {"title": "b"}}, client=client)


async def test_a_skipped_or_garbled_item_is_asked_about_once_more():
    asked = []

    def gemini(request):
        entries = _entries_in(request)
        asked.append([e["title"] for e in entries])
        rows = {e["title"]: {**_GOOD, "id": e["id"]} for e in entries}
        if len(asked) == 1:
            del rows["skipped"]
            rows["garbled"]["useful"] = 11
        return _reply(list(rows.values()))

    items = {name: {"title": name} for name in ("fine", "skipped", "garbled")}
    async with _client(gemini) as client:
        judged = await judge(items, client=client)

    assert asked == [["fine", "skipped", "garbled"], ["skipped", "garbled"]]
    assert set(judged) == {"fine", "skipped", "garbled"}


async def test_an_item_that_never_gets_a_judgement_is_left_out():
    def gemini(request):
        return _reply(
            [
                {**_GOOD, "id": e["id"]}
                for e in _entries_in(request)
                if e["title"] != "mute"
            ]
        )

    items = {name: {"title": name} for name in ("one", "two", "mute")}
    async with _client(gemini) as client:
        assert set(await judge(items, client=client)) == {"one", "two"}


async def test_the_key_never_reaches_the_url_or_the_log(caplog):
    urls = []

    def gemini(request):
        urls.append(str(request.url))
        return httpx.Response(400)

    async with _client(gemini) as client:
        with pytest.raises(JudgeUnavailable):
            await judge({"a/b": {"title": "b"}}, client=client)

    assert "test-key" not in caplog.text + "".join(urls)
