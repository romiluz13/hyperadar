"""Tests for the Reddit source: Monid free Reddit endpoint, parsing, cooldown, gate."""

import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest


def load_source():
    path = Path(__file__).parent / "reddit_source.py"
    spec = importlib.util.spec_from_file_location("reddit_test_source", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.FETCH_RETRY_DELAY_SECONDS = 0
    return module


@pytest.fixture(autouse=True)
def _monid_key(monkeypatch):
    monkeypatch.setenv("MONID_API_KEY", "monid_test_key")


def reddit_post(
    post_id: str,
    title: str = "Test post",
    score: int = 100,
    comments: int = 10,
    subreddit: str = "LocalLLaMA",
    created: datetime | None = None,
    body: str | None = None,
) -> dict:
    """One item of the endpoint's ``posts`` list (2027-01-01 live run)."""
    return {
        "id": post_id,
        "url": f"https://www.reddit.com/r/{subreddit}/comments/{post_id}/some_slug/",
        "author": "someone",
        "title": title,
        "subreddit": subreddit,
        "text": body,
        "likes": score,
        "comments": comments,
        "postedAt": created.strftime("%Y-%m-%dT%H:%M:%S.000Z") if created else None,
    }


def monid_client(posts_for, calls: list | None = None, run_status=None):
    """A Monid API double: POST /v1/run answers the free Reddit endpoint synchronously.

    ``posts_for(subreddit)`` returns that subreddit's posts, or an int for the
    provider's own HTTP error.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request)
        if run_status is not None:
            return run_status(request)
        name = asked(request)
        posts = posts_for(name)
        if isinstance(posts, int):
            return provider_error(posts)
        return httpx.Response(
            200,
            json={
                "runId": "run-1",
                "status": "COMPLETED",
                "providerResponse": {"httpStatus": 200},
                "output": {"subreddit": name, "posts": posts},
            },
        )

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def provider_error(status: int) -> httpx.Response:
    """Monid answers with the provider's own status and the run's record."""
    return httpx.Response(
        status,
        json={
            "runId": "run-1",
            "status": "COMPLETED",
            "outcome": "FAILED",
            "output": None,
            "providerResponse": {"httpStatus": status},
        },
    )


def asked(request: httpx.Request) -> str:
    return json.loads(request.content)["input"]["subreddit"]


def completed(posts) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "runId": "r",
            "status": "COMPLETED",
            "providerResponse": {"httpStatus": None},
            "output": {"posts": posts},
        },
    )


def fresh(hours: float = 1) -> datetime:
    return datetime.now(timezone.utc) - timedelta(hours=hours)


def test_normalize_reddit_url_strips_query_params():
    source = load_source()
    assert (
        source._normalize_reddit_url(
            "https://www.reddit.com/r/LocalLLaMA/comments/abc/?utm_source=share"
        )
        == "https://www.reddit.com/r/LocalLLaMA/comments/abc"
    )
    assert (
        source._normalize_reddit_url("https://www.reddit.com/r/LocalLLaMA/comments/abc/")
        == "https://www.reddit.com/r/LocalLLaMA/comments/abc"
    )


def test_posts_are_read_once_each_with_engagement():
    source = load_source()
    created = fresh(2)
    first_post = reddit_post(
        "1xs5pkl", title='Is it "biased" & open?', score=254, comments=167,
        created=created, body="Built on acme/agentkit",
    )

    posts = source.parse_posts(
        [first_post, first_post, reddit_post("1xs3y17", score=238, created=created)]
    )

    assert [p["url"] for p in posts] == [
        "https://www.reddit.com/r/LocalLLaMA/comments/1xs5pkl",
        "https://www.reddit.com/r/LocalLLaMA/comments/1xs3y17",
    ]
    first = posts[0]
    assert first["title"] == 'Is it "biased" & open?'
    assert first["num_upvotes"] == 254
    assert first["num_comments"] == 167
    assert first["subreddit"] == "LocalLLaMA"
    assert first["evidence_url"] == first["url"]
    assert first["body_text"] == "Built on acme/agentkit"
    assert first["description"] == 'Is it "biased" & open? Built on acme/agentkit'
    assert first["age_hours"] == pytest.approx(2, abs=0.1)
    # The endpoint does not say where a link post points.
    assert first["content_href"] == ""


def test_a_post_without_a_body_keeps_an_empty_one():
    source = load_source()
    [post] = source.parse_posts([reddit_post("i1", title="Image post", created=fresh())])
    assert post["body_text"] == ""
    assert post["description"] == "Image post"


def test_the_stored_body_is_capped():
    source = load_source()
    [post] = source.parse_posts([reddit_post("long", body="word " * 1000, created=fresh())])
    assert len(post["body_text"]) == source.REDDIT_BODY_MAX_CHARS


def test_posts_without_identity_are_skipped():
    source = load_source()
    nameless = {**reddit_post("x"), "title": ""}
    unlinked = {**reddit_post("y"), "url": "https://example.com/y"}
    posts = source.parse_posts([nameless, unlinked, reddit_post("good", created=fresh())])
    assert [p["url"] for p in posts] == ["https://www.reddit.com/r/LocalLLaMA/comments/good"]


def test_posts_that_lost_their_fields_are_a_broken_source():
    """A renamed score or title must read as a broken source, not a quiet day."""
    source = load_source()
    renamed = reddit_post("a")
    renamed["score"] = renamed.pop("likes")
    with pytest.raises(ValueError, match="no readable posts"):
        source.parse_posts([renamed])


def test_a_quiet_subreddit_is_not_a_failure():
    source = load_source()
    assert source.parse_posts([]) == []
    assert source.parse_posts([reddit_post("q", score=3)]) == []


def test_launch_subreddits_are_read_alongside_the_originals():
    """r/OpenSourceAI, r/mcp and r/ollama carried the month's repo launches."""
    source = load_source()
    assert {"OpenSourceAI", "mcp", "ollama", "LocalLLaMA"} <= set(source.SUBREDDITS)
    assert len(source.SUBREDDITS) == len(set(source.SUBREDDITS))


def test_small_launch_posts_are_kept_in_launch_subreddits_only():
    """A 3-upvote launch in r/mcp can corroborate a repo; the same post in a
    large general subreddit is still noise."""
    source = load_source()
    for name in ("mcp", "OpenSourceAI", "ollama"):
        kept = source.parse_posts([reddit_post("l", score=3, subreddit=name)])
        assert [p["num_upvotes"] for p in kept] == [3]
    assert source.parse_posts([reddit_post("n", score=9)]) == []
    assert source.parse_posts([reddit_post("z", score=0, subreddit="mcp")]) == []


@pytest.mark.asyncio
async def test_fetch_asks_the_free_endpoint_for_each_subreddits_day():
    source = load_source()
    calls = []
    client = monid_client(
        lambda name: [reddit_post(f"p{name}", subreddit=name, created=fresh())], calls
    )

    await source.fetch_reddit_candidates(max_results=50, db=FakeDb(), client=client)

    assert sorted(asked(c) for c in calls) == sorted(source.SUBREDDITS)
    request = calls[0]
    assert str(request.url) == "https://api.monid.ai/v1/run"
    assert request.headers["authorization"] == "Bearer monid_test_key"
    body = json.loads(request.content)
    assert body["provider"] == "sft"
    assert body["endpoint"] == "/free/reddit/subreddit-posts"
    assert body["input"] == {
        "subreddit": body["input"]["subreddit"],
        "sort": "top",
        "postedWithin": "yesterday",
        "limit": 25,
    }


@pytest.mark.asyncio
async def test_fetch_polls_an_async_run_until_it_completes():
    source = load_source()
    page = [reddit_post("async1", score=300, comments=40, created=fresh())]
    polls = []

    def run_status(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(202, json={"runId": "r-async", "status": "RUNNING"})
        polls.append(str(request.url))
        if len(polls) < 2:
            return httpx.Response(200, json={"runId": "r-async", "status": "RUNNING"})
        return completed(page)

    source.MONID_POLL_INTERVAL_SECONDS = 0
    client = monid_client(None, run_status=run_status)
    candidates = await source.fetch_reddit_candidates(
        max_results=10, db=FakeDb(), client=client
    )

    assert polls[0] == "https://api.monid.ai/v1/runs/r-async"
    assert [c["url"] for c in candidates] == [
        "https://www.reddit.com/r/LocalLLaMA/comments/async1"
    ]


@pytest.mark.asyncio
async def test_fetch_gives_up_on_a_run_that_never_finishes():
    source = load_source()
    source.MONID_POLL_INTERVAL_SECONDS = 0
    source.MONID_RUN_DEADLINE_SECONDS = 0.05

    def run_status(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(202, json={"runId": "r-slow", "status": "RUNNING"})
        return httpx.Response(200, json={"runId": "r-slow", "status": "RUNNING"})

    with pytest.raises(RuntimeError, match="timed out"):
        await source.fetch_reddit_candidates(
            max_results=10, db=FakeDb(), client=monid_client(None, run_status=run_status)
        )


@pytest.mark.asyncio
async def test_fetch_requires_the_monid_key(monkeypatch):
    source = load_source()
    monkeypatch.delenv("MONID_API_KEY")
    with pytest.raises(RuntimeError, match="MONID_API_KEY"):
        await source.fetch_reddit_candidates(max_results=10, db=FakeDb())


@pytest.mark.asyncio
async def test_fetch_raises_when_every_subreddit_fetch_fails():
    source = load_source()
    client = monid_client(lambda _name: 403)
    with pytest.raises(RuntimeError, match="Reddit source down.*provider HTTP 403"):
        await source.fetch_reddit_candidates(max_results=10, db=FakeDb(), client=client)


@pytest.mark.asyncio
async def test_fetch_raises_when_monid_refuses_the_call():
    source = load_source()

    def run_status(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(402, json={"code": 402, "message": "Insufficient balance"})

    with pytest.raises(RuntimeError, match="Reddit source down.*402"):
        await source.fetch_reddit_candidates(
            max_results=10, db=FakeDb(), client=monid_client(None, run_status=run_status)
        )


@pytest.mark.asyncio
async def test_fetch_raises_when_every_feed_lost_its_fields():
    source = load_source()
    client = monid_client(lambda _name: [{"headline": "renamed"}])
    with pytest.raises(RuntimeError, match="Reddit source down.*no readable posts"):
        await source.fetch_reddit_candidates(db=FakeDb(), client=client)


@pytest.mark.asyncio
async def test_fetch_raises_when_every_subreddit_comes_back_empty():
    """One quiet subreddit is normal; nineteen at once is a broken source."""
    source = load_source()
    client = monid_client(lambda _name: [])
    with pytest.raises(RuntimeError, match="Reddit source down"):
        await source.fetch_reddit_candidates(db=FakeDb(), client=client)


@pytest.mark.asyncio
async def test_fetch_counts_a_reply_without_a_post_list_as_a_failure():
    source = load_source()
    client = monid_client(None, run_status=lambda _r: completed(None))
    with pytest.raises(RuntimeError, match="Reddit source down"):
        await source.fetch_reddit_candidates(db=FakeDb(), client=client)


@pytest.mark.asyncio
async def test_fetch_counts_a_malformed_monid_reply_as_a_failed_fetch():
    source = load_source()

    def malformed(request):
        # 202 without a run id must count as a failed fetch, not crash the run.
        return httpx.Response(202, json={"status": "READY"})

    client = monid_client(None, run_status=malformed)
    with pytest.raises(RuntimeError, match="Reddit source down"):
        await source.fetch_reddit_candidates(db=FakeDb(), client=client)


@pytest.mark.asyncio
async def test_fetch_accepts_a_completed_run_with_a_null_provider_status():
    source = load_source()
    client = monid_client(
        None, run_status=lambda _r: completed([reddit_post("n", created=fresh())])
    )
    posts = await source.fetch_reddit_candidates(max_results=50, db=FakeDb(), client=client)
    assert posts


def _failing_some(source, failing: int):
    """LocalLLaMA has one hot post; ``failing`` other subreddits answer 503."""
    down = set(source.SUBREDDITS[1 : 1 + failing])

    def posts_for(name: str):
        if name == "LocalLLaMA":
            return [reddit_post("ok", score=200, comments=20, created=fresh())]
        if name in down:
            return 503
        return [reddit_post(f"p{name}", score=5, subreddit=name, created=fresh())]

    return monid_client(posts_for)


@pytest.mark.asyncio
async def test_fetch_tolerates_up_to_half_the_subreddits_failing():
    source = load_source()
    half = len(source.SUBREDDITS) // 2

    candidates = await source.fetch_reddit_candidates(
        max_results=10, db=FakeDb(url_to_post={}), client=_failing_some(source, half)
    )

    assert [c["url"] for c in candidates] == [
        "https://www.reddit.com/r/LocalLLaMA/comments/ok"
    ]


@pytest.mark.asyncio
async def test_posts_that_were_read_survive_most_subreddits_failing():
    source = load_source()
    total = len(source.SUBREDDITS)
    over_half = total // 2 + 1

    candidates = await source.fetch_reddit_candidates(
        max_results=10,
        db=FakeDb(url_to_post={}),
        client=_failing_some(source, over_half),
    )

    assert [c["url"] for c in candidates] == [
        "https://www.reddit.com/r/LocalLLaMA/comments/ok"
    ]
    assert f"{over_half} of {total}" in source.source_alerts[0]


@pytest.mark.parametrize("alerts, exits", [(["11 of 19 failed"], True), ([], False)])
def test_a_mostly_blocked_run_still_ends_as_a_failure(monkeypatch, alerts, exits):
    import main

    async def run_agent(*_args):
        return {"ok": True}

    monkeypatch.setattr(main, "run_agent", run_agent)
    monkeypatch.setattr(main, "source_alerts", alerts, raising=False)

    if exits:
        with pytest.raises(SystemExit):
            main.main()
    else:
        main.main()


@pytest.mark.asyncio
async def test_small_launch_post_is_snapshotted_for_corroboration_but_not_published():
    source = load_source()
    db = FakeDb()
    page = [reddit_post(
        "tiny",
        title="I built github.com/owner/tool",
        score=4,
        comments=2,
        subreddit="mcp",
        created=fresh(),
    )]

    candidates = await source.fetch_reddit_candidates(
        max_results=10, db=db, client=monid_client(lambda _n: page)
    )

    assert candidates == []  # the publish gate still wants 20 upvotes
    (doc,) = {d["url"]: d for d in db.reddit_post_snapshots._docs}.values()
    assert doc["url"] == "https://www.reddit.com/r/mcp/comments/tiny"
    assert "github.com/owner/tool" in doc["title"]


@pytest.mark.asyncio
async def test_small_launch_posts_do_not_lower_the_bar_for_their_neighbours():
    """Snapshot-only posts (1-9 upvotes) must stay out of the subreddit baseline,
    or an ordinary 22-upvote r/mcp post looks like a 3x breakout against them."""
    source = load_source()
    candidate = [reddit_post(
        "ok", title="A tool", score=22, comments=4, subreddit="mcp", created=fresh(10)
    )]
    peers = [
        reddit_post(f"tiny{i}", score=2, subreddit="mcp", created=fresh(10))
        for i in range(4)
    ]

    alone = await source.fetch_reddit_candidates(
        max_results=10, db=FakeDb(), client=monid_client(lambda _n: candidate)
    )
    with_peers = await source.fetch_reddit_candidates(
        max_results=10, db=FakeDb(), client=monid_client(lambda _n: candidate + peers)
    )

    assert [c["url"] for c in with_peers] == [c["url"] for c in alone]


@pytest.mark.asyncio
async def test_fetch_retries_only_the_failed_subreddits_within_the_run():
    source = load_source()
    calls = []
    attempts = {"LocalLLaMA": 0}

    def posts_for(name: str):
        if name == "LocalLLaMA":
            attempts["LocalLLaMA"] += 1
            if attempts["LocalLLaMA"] == 1:
                return 502
            return [reddit_post("back", score=300, comments=30, created=fresh())]
        return [reddit_post(f"p{name}", score=5, subreddit=name, created=fresh())]

    candidates = await source.fetch_reddit_candidates(
        max_results=10, db=FakeDb(), client=monid_client(posts_for, calls)
    )

    assert "https://www.reddit.com/r/LocalLLaMA/comments/back" in [
        c["url"] for c in candidates
    ]
    assert len(calls) == len(source.SUBREDDITS) + 1
    assert asked(calls[-1]) == "LocalLLaMA"


@pytest.mark.asyncio
async def test_fetch_stops_retrying_after_one_extra_pass():
    """The free tier allows 50 calls an hour: one retry pass keeps a run under it."""
    source = load_source()
    calls = []

    def posts_for(name: str):
        if name == "LocalLLaMA":
            return 502
        return [reddit_post(f"p{name}", score=5, subreddit=name, created=fresh())]

    await source.fetch_reddit_candidates(
        max_results=10, db=FakeDb(), client=monid_client(posts_for, calls)
    )

    assert [asked(c) for c in calls].count("LocalLLaMA") == 2
    assert 2 * len(source.SUBREDDITS) <= 50


@pytest.mark.asyncio
async def test_a_refused_monid_call_is_not_retried():
    """A 402 or 429 means the allowance or balance is gone: retrying is waste."""
    source = load_source()
    calls = []
    client = monid_client(
        None, calls, run_status=lambda _r: httpx.Response(429, text="rate limited")
    )

    with pytest.raises(RuntimeError, match="Reddit source down.*429"):
        await source.fetch_reddit_candidates(max_results=10, db=FakeDb(), client=client)

    assert len(calls) == len(source.SUBREDDITS)


@pytest.mark.asyncio
async def test_a_subreddit_with_no_posts_in_the_day_is_quiet_not_failed():
    """The endpoint answers 404 when the past day has nothing (r/softwarearchitecture)."""
    source = load_source()
    calls = []

    def posts_for(name: str):
        if name == "softwarearchitecture":
            return 404
        return [reddit_post(f"p{name}", score=5, subreddit=name, created=fresh())]

    _posts, failures, read = await source._fetch_all_subreddits(
        monid_client(posts_for, calls)
    )

    assert failures == []
    assert read == set(source.SUBREDDITS)
    assert len(calls) == len(source.SUBREDDITS)


@pytest.mark.asyncio
async def test_the_providers_rate_limit_is_not_retried():
    source = load_source()
    calls = []

    with pytest.raises(RuntimeError, match="Reddit source down.*429"):
        await source.fetch_reddit_candidates(
            db=FakeDb(), client=monid_client(lambda _n: 429, calls)
        )

    assert len(calls) == len(source.SUBREDDITS)


@pytest.mark.asyncio
async def test_cooldown_skips_recently_posted_threads():
    source = load_source()
    page = [reddit_post("old", title="Old thread", score=200, created=fresh()), reddit_post(
        "new", title="Recent thread", score=500, created=fresh()
    )]
    recent_permalink = "https://www.reddit.com/r/LocalLLaMA/comments/new"
    db = FakeDb(
        url_to_post={
            recent_permalink: {"postedAt": datetime.now(timezone.utc) - timedelta(days=2)}
        }
    )

    candidates = await source.fetch_reddit_candidates(
        max_results=10, db=db, client=monid_client(lambda _n: page)
    )

    urls = [c["url"] for c in candidates]
    assert "https://www.reddit.com/r/LocalLLaMA/comments/old" in urls
    assert recent_permalink not in urls


@pytest.mark.asyncio
async def test_cooldown_keeps_threads_posted_7_or_more_days_ago():
    source = load_source()
    page = [reddit_post("abc", score=150, subreddit="MachineLearning", created=fresh())]
    permalink = "https://www.reddit.com/r/MachineLearning/comments/abc"
    db = FakeDb(
        url_to_post={permalink: {"postedAt": datetime.now(timezone.utc) - timedelta(days=7)}}
    )

    candidates = await source.fetch_reddit_candidates(
        max_results=10, db=db, client=monid_client(lambda _n: page)
    )

    assert [c["url"] for c in candidates] == [permalink]


@pytest.mark.asyncio
async def test_engagement_velocity_is_computed_and_sorted():
    source = load_source()
    page = [
        reddit_post("a", score=100, comments=50, created=fresh(1)),
        reddit_post("b", score=250, comments=50, created=fresh(2)),
    ]

    candidates = await source.fetch_reddit_candidates(
        max_results=10, db=FakeDb(), client=monid_client(lambda _n: page)
    )

    assert len(candidates) == 2
    assert "engagement_velocity" in candidates[0]
    assert candidates[0]["heat_score"] >= candidates[1]["heat_score"]


@pytest.mark.asyncio
async def test_engagement_velocity_falls_back_to_1_hour():
    source = load_source()
    page = [reddit_post("fb", score=42, created=None)]

    candidates = await source.fetch_reddit_candidates(
        max_results=10, db=FakeDb(), client=monid_client(lambda _n: page)
    )

    assert len(candidates) == 1
    assert candidates[0]["engagement_velocity"] == 42.0


@pytest.mark.asyncio
async def test_gate_rejects_below_noise_floor():
    """A 15-upvote post passes the fetch's 10-upvote filter but fails the gate."""
    source = load_source()
    page = [
        reddit_post("hot", score=5000, comments=500, created=fresh()),
        reddit_post("noisy", score=15, comments=0, created=fresh()),
    ]

    candidates = await source.fetch_reddit_candidates(
        max_results=10, db=FakeDb(), client=monid_client(lambda _n: page)
    )

    urls = [c["url"] for c in candidates]
    assert "https://www.reddit.com/r/LocalLLaMA/comments/hot" in urls
    assert "https://www.reddit.com/r/LocalLLaMA/comments/noisy" not in urls


@pytest.mark.asyncio
async def test_gate_rejects_below_heat_threshold():
    source = load_source()
    page = [reddit_post("lw", title="Lukewarm", score=20, comments=1, created=fresh())]

    candidates = await source.fetch_reddit_candidates(
        max_results=10, db=FakeDb(), client=monid_client(lambda _n: page)
    )

    assert candidates == []


class FakePosts:
    """Mock posts collection. Returns canned find_one results by URL."""

    def __init__(self, url_to_post: dict | None = None):
        self._url_to_post = url_to_post or {}

    async def find_one(self, query, *_args, **_kwargs):
        url = query.get("project.url", "")
        # Normalize keys so trailing-slash / query-param variants match
        for stored_url, value in self._url_to_post.items():
            normalized_stored = stored_url.split("?")[0].rstrip("/")
            if normalized_stored == url:
                return value
        return None


class FakeSnapshots:
    """Mock reddit_post_snapshots collection."""

    def __init__(self):
        self._docs = []

    async def insert_one(self, doc):
        self._docs.append(doc)
        return type("R", (), {"inserted_id": "fake"})()

    async def find_one(self, query, *_args, **_kwargs):
        url = query.get("url", "")
        docs = [d for d in self._docs if d.get("url") == url]
        if not docs:
            return None
        return max(
            docs,
            key=lambda d: d.get(
                "capturedAt", datetime.min.replace(tzinfo=timezone.utc)
            ),
        )


class FakeDb:
    def __init__(self, url_to_post: dict | None = None):
        self.posts = FakePosts(url_to_post)
        self.reddit_post_snapshots = FakeSnapshots()


@pytest.mark.asyncio
async def test_cooldown_matches_despite_trailing_slash(db):
    """Cooldown should match even if stored URL has trailing slash.

    Regression test for asymmetric URL normalization: the candidate dict
    stores the raw URL while the cooldown lookup normalizes it. After the fix,
    the URL is normalized at construction so both stored and lookup sides match.
    """
    from _shared.mongo import _get_db

    source = load_source()
    url_with_slash = "https://www.reddit.com/r/LocalLLaMA/comments/abc123/"
    # Insert a post with the normalized URL posted 2 days ago
    db.posts.insert_one(
        {
            "project": {"url": source._normalize_reddit_url(url_with_slash)},
            "postedAt": datetime.now(timezone.utc) - timedelta(days=2),
        }
    )

    # The cooldown should find this post and skip it (< COOLDOWN_DAYS)
    test_db = _get_db()
    days = await source._last_posted_days(test_db, url_with_slash)
    assert days < source.COOLDOWN_DAYS, (
        f"Should be < {source.COOLDOWN_DAYS} days, got {days}"
    )

    # Cleanup
    db.posts.delete_one({"project.url": source._normalize_reddit_url(url_with_slash)})


# ---------------------------------------------------------------------------
# Shared heat score attachment (ticket 02 — expand: heat_score beside fields)
# ---------------------------------------------------------------------------


def test_attach_reddit_heat_adds_heat_score_field():
    """Each candidate gets a heat_score (int, 0-100) beside existing fields."""
    source = load_source()
    candidates = [
        {
            "url": "https://www.reddit.com/r/LocalLLaMA/comments/a",
            "title": "A",
            "subreddit": "LocalLLaMA",
            "num_upvotes": 5000,
            "num_comments": 500,
            "age_hours": 6.0,
        },
        {
            "url": "https://www.reddit.com/r/LocalLLaMA/comments/b",
            "title": "B",
            "subreddit": "LocalLLaMA",
            "num_upvotes": 50,
            "num_comments": 5,
            "age_hours": 6.0,
        },
    ]
    result = source.attach_reddit_heat(candidates)
    for c in result:
        assert "heat_score" in c
        assert isinstance(c["heat_score"], int)
        assert 0 <= c["heat_score"] <= 100
        assert "outperform_ratio" in c
        assert "baseline_confidence" in c
    a = next(c for c in result if c["url"].endswith("/a"))
    b = next(c for c in result if c["url"].endswith("/b"))
    assert a["heat_score"] > b["heat_score"], (
        f"5K upvotes ({a['heat_score']}) should outrank 50 ({b['heat_score']})"
    )


def test_attach_reddit_heat_empty_list_returns_empty():
    source = load_source()
    assert source.attach_reddit_heat([]) == []


def test_attach_reddit_heat_preserves_existing_fields():
    """Expand: heat_score is added beside existing fields, not replacing them."""
    source = load_source()
    candidates = [
        {
            "url": "https://www.reddit.com/r/LocalLLaMA/comments/a",
            "title": "A",
            "subreddit": "LocalLLaMA",
            "num_upvotes": 5000,
            "num_comments": 500,
            "age_hours": 6.0,
            "visibility_score": 80.0,
            "engagement_velocity": 833.3,
        },
    ]
    result = source.attach_reddit_heat(candidates)
    assert result[0]["visibility_score"] == 80.0
    assert result[0]["engagement_velocity"] == 833.3
    assert "heat_score" in result[0]


def test_attach_reddit_heat_missing_age_hours_is_handled():
    """A candidate without age_hours must not crash (velocity stays 0)."""
    source = load_source()
    candidates = [
        {
            "url": "https://www.reddit.com/r/LocalLLaMA/comments/x",
            "title": "X",
            "subreddit": "LocalLLaMA",
            "num_upvotes": 5000,
            "num_comments": 500,
        },
    ]
    result = source.attach_reddit_heat(candidates)
    assert isinstance(result[0]["heat_score"], int)


# ---------------------------------------------------------------------------
# Regression: cooldown query bug (fix A — same-content-every-day root cause)
# ---------------------------------------------------------------------------


async def test_last_posted_days_uses_most_recent_post_not_oldest(db):
    """_last_posted_days must measure from the MOST RECENT post, not the oldest.

    Regression: the old find_one had no sort=[("postedAt", -1)], so it
    returned the oldest post's age. Once the oldest post was >7 days old, the
    URL was permanently eligible and re-posted every single day.
    """
    from _shared.mongo import _get_db

    source = load_source()
    url = "https://www.reddit.com/r/LocalLLaMA/comments/regression_sort123"
    normalized = source._normalize_reddit_url(url)
    # An OLD post (30 days ago) and a RECENT post (2 days ago) for the same URL.
    db.posts.insert_one(
        {
            "project": {"url": normalized},
            "postedAt": datetime.now(timezone.utc) - timedelta(days=30),
        }
    )
    db.posts.insert_one(
        {
            "project": {"url": normalized},
            "postedAt": datetime.now(timezone.utc) - timedelta(days=2),
        }
    )
    test_db = _get_db()
    days = await source._last_posted_days(test_db, url)
    # Must measure from the MOST RECENT (2 days), not the oldest (30 days).
    assert days <= 3, f"Expected ~2 (most recent), got {days} — oldest-post bug"
    assert days < source.COOLDOWN_DAYS, f"Should be within cooldown, got {days}"
    # Cleanup
    db.posts.delete_many({"project.url": normalized})


@pytest.mark.asyncio
async def test_snapshot_stores_thread_text_for_corpus():
    """Snapshots double as the @github-radar corroboration corpus.

    The title/description text is what the cross-source gate boundary-matches
    repos against — losing it would silently blind the gate's Reddit leg.
    """
    source = load_source()
    db = FakeDb()
    await source._save_reddit_snapshot(
        db,
        "https://www.reddit.com/r/LocalLLaMA/comments/abc/?utm_source=share",
        50,
        10,
        title="Check out github.com/owner/repo",
        description="Really solid new tool",
        subreddit="LocalLLaMA",
    )
    (doc,) = db.reddit_post_snapshots._docs
    assert doc["title"] == "Check out github.com/owner/repo"
    assert doc["description"] == "Really solid new tool"
    assert doc["subreddit"] == "LocalLLaMA"
    assert doc["url"] == "https://www.reddit.com/r/LocalLLaMA/comments/abc"
    assert doc["upvotes"] == 50
    assert doc["comments"] == 10
    assert "capturedAt" in doc



@pytest.mark.asyncio
async def test_written_thread_project_carries_the_body_and_link(monkeypatch):
    """write_reddit_post hands the gate's fields to write_post on the project."""
    import agent

    written = {}

    async def capture_write(*args, **_kwargs):
        written["project"] = args[4]
        return "post-1"

    monkeypatch.setattr(agent, "write_post", capture_write)
    url = "https://www.reddit.com/r/LocalLLaMA/comments/s1"
    monkeypatch.setitem(
        agent._CANDIDATE_CACHE,
        url,
        {
            "url": url,
            "title": "Self post",
            "kind": "thread",
            "description": "Self post Long self text",
            "body_text": "Long self text",
            "content_href": "https://github.com/acme/tool",
            "topics": ["reddit"],
            "num_upvotes": 400,
            "num_comments": 40,
            "evidence_url": url,
        },
    )

    await agent.write_reddit_post.ainvoke({"post_url": url, "verdict": "emerging"})

    assert written["project"]["bodyText"] == "Long self text"
    assert written["project"]["contentHref"] == "https://github.com/acme/tool"


def _leader_and_followers():
    """A busy day: one huge thread and several that are big but far behind it."""
    leader = reddit_post("leader", score=3000, comments=500, created=fresh(10), body="x" * 300)
    followers = [
        reddit_post(f"f{i}", score=900 - i * 100, comments=100, created=fresh(10), body="x" * 300)
        for i in range(4)
    ]
    return [leader, *followers]


@pytest.mark.asyncio
async def test_posts_at_the_digest_bar_are_published_without_leading_their_subreddit():
    """The list is already the day's top posts: 3x their median would keep one."""
    source = load_source()

    candidates = await source.fetch_reddit_candidates(
        max_results=50,
        db=FakeDb(),
        client=monid_client(lambda n: _leader_and_followers() if n == "LocalLLaMA" else []),
    )

    assert {c["url"].rsplit("/", 1)[1] for c in candidates} == {
        "leader", "f0", "f1", "f2", "f3",
    }


@pytest.mark.asyncio
async def test_the_hottest_thread_is_kept_with_or_without_text():
    """The digest's judge reads a thread with no text, so the cap must not cut it."""
    source = load_source()
    page = [
        reddit_post("picture", score=9000, comments=900, created=fresh()),
        reddit_post("writeup", score=400, comments=40, created=fresh(20), body="x" * 300),
    ]

    candidates = await source.fetch_reddit_candidates(
        max_results=1,
        db=FakeDb(),
        client=monid_client(lambda n: page if n == "LocalLLaMA" else []),
    )

    assert [c["url"].rsplit("/", 1)[1] for c in candidates] == ["picture"]


@pytest.mark.asyncio
@pytest.mark.parametrize("output", [["not", "a", "dict"], {"posts": [{**reddit_post("t"), "text": 5}]}])
async def test_one_malformed_reply_does_not_lose_the_other_subreddits(output):
    source = load_source()

    def run_status(request):
        if asked(request) != "LLMDevs":
            return completed([reddit_post("ok", score=200, comments=20, created=fresh())])
        return httpx.Response(
            200, json={"runId": "r", "status": "COMPLETED", "output": output}
        )

    _posts, failures, read = await source._fetch_all_subreddits(
        monid_client(None, run_status=run_status)
    )

    assert len(read) == len(source.SUBREDDITS) - 1
    assert len(failures) == 1 and failures[0].startswith("r/LLMDevs: ")
