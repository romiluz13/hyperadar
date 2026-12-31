"""generate_daily_digest against a real MongoDB test database.

Seam: ``generate_daily_digest(db, now)`` with the shared ``db`` fixture, so the
posts query, the 30-day memory and the ``digests`` upsert run on real queries.
Grove and GitHub are faked. Runs only with ``MONGODB_URI`` set (conftest).
"""

import json as jsonlib
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from _shared import daily_digest, mongo, value_judge

# Far from any other suite's posts, so the 24h window holds only these.
NOW = datetime(2031, 1, 15, 8, 45, tzinfo=timezone.utc)
TAG = "test-daily-digest-mongo"
REPO_URL = "https://github.com/acme/slot-test-repo"
THREAD_URL = "https://www.reddit.com/r/LocalLLaMA/comments/slottest"
THREAD_BODY = ("A local agent tracer that replays every tool call. " * 5).strip()
THREAD_WHAT = "A local agent tracer that replays every tool call."


def _post(handle: str, kind: str, url: str, signal: dict, **project) -> dict:
    return {
        "testTag": TAG,
        "agentHandle": handle,
        "body": "body",
        "verdict": "emerging",
        "rankScore": 70,
        "postedAt": NOW - timedelta(hours=2),
        "portSyncStatus": "synced",
        "evidenceContractVersion": 2,
        "signal": signal,
        "project": {
            "title": url.rsplit("/", 1)[1],
            "url": url,
            "kind": kind,
            "description": "x",
            **project,
        },
    }


def _seed(db, monkeypatch):
    _cleanup(db)
    db.posts.insert_many(
        [
            _post(
                "@reddit-pulse",
                "thread",
                THREAD_URL,
                {"source": "reddit", "metric": "upvotes", "value": 2040, "delta": 63},
                bodyText=THREAD_BODY,
                contentHref="",
            ),
            _post(
                "@github-radar",
                "repo",
                REPO_URL,
                {"source": "github", "metric": "github_stars", "value": 567},
            ),
        ]
    )

    async def fake_batch(slugs, now=None, client=None):
        weekly = {"starsThisWeek": 280, "starsToday": 30, "days": []}
        return {"acme/slot-test-repo": weekly}, {}

    async def no_lookup(*_args, **_kwargs):
        return None

    async def fake_grove(entries):
        # Only the thread gets a `what`, which a Reddit slot needs (task 22).
        return [
            {"id": e["id"], "what": THREAD_WHAT}
            for e in entries
            if e["agentHandle"] == "@reddit-pulse"
        ]

    monkeypatch.setattr(daily_digest, "fetch_stars_this_week_batch", fake_batch)
    async def no_readme(*_args, **_kwargs):
        return ""

    monkeypatch.setattr(daily_digest, "_fetch_github_repo", no_lookup)
    monkeypatch.setattr(daily_digest, "_fetch_github_readme", no_readme)
    monkeypatch.setattr(daily_digest, "fetch_hn_engagement", no_lookup)
    monkeypatch.setattr(daily_digest, "fetch_hn_story", no_lookup)
    monkeypatch.setattr(daily_digest, "_call_grove", fake_grove)


def _cleanup(db):
    db.posts.delete_many({"testTag": TAG})
    db.trending_snapshots.delete_many({"testTag": TAG})
    db.digests.delete_many({"testTag": TAG})
    db.digests.delete_many({"date": NOW.strftime("%Y-%m-%d"), "digestType": "daily"})


async def test_the_stored_digest_leads_with_the_repo_and_reruns_upsert(db, monkeypatch):
    _seed(db, monkeypatch)
    try:
        await daily_digest.generate_daily_digest(db=mongo._get_db(), now=NOW)
        await daily_digest.generate_daily_digest(db=mongo._get_db(), now=NOW)

        stored = list(
            db.digests.find({"date": NOW.strftime("%Y-%m-%d"), "digestType": "daily"})
        )
        assert len(stored) == 1
        assert [item["url"] for item in stored[0]["items"]] == [REPO_URL, THREAD_URL]
        assert stored[0]["belowFloor"] is False
    finally:
        _cleanup(db)


async def test_a_repo_featured_10_days_ago_is_not_repeated(db, monkeypatch):
    _seed(db, monkeypatch)
    db.digests.insert_one(
        {
            "testTag": TAG,
            "date": (NOW - timedelta(days=10)).strftime("%Y-%m-%d"),
            "digestType": "daily",
            "createdAt": NOW - timedelta(days=10),
            "items": [{"url": REPO_URL}],
        }
    )
    try:
        result = await daily_digest.generate_daily_digest(db=mongo._get_db(), now=NOW)

        assert [item["url"] for item in result["items"]] == [THREAD_URL]
        assert result["belowFloor"] is True
    finally:
        _cleanup(db)


async def test_the_items_carry_the_stat_fields_and_today_s_trending_rank(
    db, monkeypatch
):
    _seed(db, monkeypatch)
    day_rows = [
        ("acme/Slot-Test-Repo", 7, "all/daily", NOW - timedelta(hours=3)),
        ("acme/slot-test-repo", 1, "all/daily", NOW - timedelta(days=1)),
    ]
    db.trending_snapshots.insert_many(
        [
            {"testTag": TAG, "slug": slug, "rank": rank, "page": page, "capturedAt": at}
            for slug, rank, page, at in day_rows
        ]
    )
    try:
        result = await daily_digest.generate_daily_digest(db=mongo._get_db(), now=NOW)

        repo, thread = result["items"]
        assert (repo["trendingRank"], repo["trendingSince"]) == (7, "daily")
        assert (repo["starsThisWeek"], repo["starsToday"]) == (280, 30)
        assert (repo["weeklyGain"], repo["weeklyGainWindowDays"]) == (280, 7)
        assert (thread["upvotes"], thread["comments"]) == (2040, 63)
        assert thread["trendingRank"] is None
        assert thread["what"] == THREAD_WHAT
        assert result["whatRejections"] == 1
    finally:
        _cleanup(db)


def _aged(post: dict, days: int) -> dict:
    post["postedAt"] = NOW - timedelta(days=days)
    return post


async def test_an_unfeatured_repo_competes_again_with_fresh_numbers(db, monkeypatch):
    _seed(db, monkeypatch)
    db.posts.delete_many({"testTag": TAG, "project.url": REPO_URL})
    signal = {"source": "github", "metric": "github_stars", "value": 100, "delta": 90}
    waiting = _aged(_post("@github-radar", "repo", REPO_URL, signal), 3)
    waiting["body"] = "90 GitHub stars in the last 7 days"
    hidden = _aged(
        _post("@github-radar", "repo", REPO_URL + "-pending", signal), 3
    )
    hidden["portSyncStatus"] = "pending"
    stale = _aged(_post("@github-radar", "repo", REPO_URL + "-old", signal), 8)
    old_thread = _aged(
        _post(
            "@reddit-pulse",
            "thread",
            THREAD_URL + "-old",
            {"source": "reddit", "metric": "upvotes", "value": 5000, "delta": 90},
            bodyText=THREAD_BODY,
            contentHref="",
        ),
        3,
    )
    db.posts.insert_many([waiting, hidden, stale, old_thread])
    try:
        result = await daily_digest.generate_daily_digest(db=mongo._get_db(), now=NOW)

        assert [item["url"] for item in result["items"]] == [REPO_URL, THREAD_URL]
        repo = result["items"][0]
        assert repo["starsThisWeek"] == repo["signalDelta"] == 280
        assert repo["blurb"] == (
            "280 GitHub stars in the last 7 days (30 on the latest full day)."
        )
    finally:
        _cleanup(db)


JUNK = {
    "relevant": False,
    "useful": 1,
    "new": 1,
    "tryable": 1,
    "substance": 1,
    "reason": "Not for AI builders.",
}
GREAT = {
    "relevant": True,
    "useful": 5,
    "new": 5,
    "tryable": 5,
    "substance": 5,
    "reason": "Worth trying today.",
}


def _judge_with(monkeypatch, scores: dict[str, dict] | None):
    """The model at the network edge: scores by item title, or an outage for None.

    A title scored None gets no answer.
    """

    class Model:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def aclose(self):
            pass

        async def post(self, _url, json=None, **_kwargs):
            request = httpx.Request("POST", "https://model.test")
            if scores is None:
                return httpx.Response(503, request=request)
            entries = jsonlib.loads(json["messages"][1]["content"])
            rows = [
                {"id": e["id"], **JUNK, **(scores.get(e["title"], {}) or {})}
                for e in entries
                if scores.get(e["title"], {}) is not None
            ]
            message = {"content": jsonlib.dumps({"items": rows})}
            body = {"choices": [{"message": message}]}
            return httpx.Response(200, json=body, request=request)

    for name in ("GROVE_API_KEY", "GROVE_BASE_URL", "GROVE_MODEL"):
        monkeypatch.setenv(name, "https://model.test")
    monkeypatch.setattr(value_judge, "_RETRY_WAIT_SECONDS", 0)
    monkeypatch.setattr(httpx, "AsyncClient", Model)


def _seed_two_more_repos(db, monkeypatch):
    """A louder repo and one no AI word describes, beside the seeded ones."""
    _seed(db, monkeypatch)
    signal = {"source": "github", "metric": "github_stars", "value": 9000}
    db.posts.insert_many(
        [
            _post("@github-radar", "repo", "https://github.com/acme/loud", signal),
            _post("@hidden-gems", "repo", "https://github.com/acme/quiet", signal),
        ]
    )

    async def fake_batch(slugs, now=None, client=None):
        stars = {"acme/slot-test-repo": 280, "acme/loud": 9000, "acme/quiet": 150}
        return {
            slug: {"starsThisWeek": n, "starsToday": 30, "days": []}
            for slug, n in stars.items()
        }, {}

    monkeypatch.setattr(daily_digest, "fetch_stars_this_week_batch", fake_batch)


async def test_the_judge_leads_with_value_and_drops_what_is_not_worth_sending(
    db, monkeypatch
):
    _seed_two_more_repos(db, monkeypatch)
    fair = {**GREAT, "useful": 3, "new": 3, "tryable": 3, "substance": 3}
    _judge_with(monkeypatch, {"quiet": GREAT, "loud": fair})
    try:
        result = await daily_digest.generate_daily_digest(db=mongo._get_db(), now=NOW)

        assert [item["title"] for item in result["items"]] == ["quiet", "loud"]
        assert result["judged"] is True
        assert result["judgements"][0] == {
            "url": "https://github.com/acme/quiet",
            "value": 5.0,
            **GREAT,
        }
        # Items are served to the public as stored, so no reason goes in one.
        assert "reason" not in result["items"][0]
    finally:
        _cleanup(db)


async def test_a_judge_outage_still_sends_a_digest_by_the_word_rules(db, monkeypatch):
    _seed_two_more_repos(db, monkeypatch)
    _judge_with(monkeypatch, None)
    try:
        result = await daily_digest.generate_daily_digest(db=mongo._get_db(), now=NOW)

        titles = [item["title"] for item in result["items"]]
        assert titles == ["loud", "slot-test-repo", "slottest"]
        assert result["judged"] is False
    finally:
        _cleanup(db)


async def test_a_relevant_video_needs_no_value_score(db, monkeypatch):
    _seed(db, monkeypatch)
    views = {"source": "youtube", "metric": "views", "value": 90_000}
    db.posts.insert_many(
        [
            _post("@youtube-trends", "video", f"https://youtu.be/{name}", views)
            for name in ("model-news", "cooking")
        ]
    )
    _judge_with(monkeypatch, {"model-news": {"relevant": True}})
    try:
        result = await daily_digest.generate_daily_digest(db=mongo._get_db(), now=NOW)

        assert [item["title"] for item in result["items"]] == ["model-news"]
    finally:
        _cleanup(db)


NEWS_TITLE = "Lab will block pretraining research on its next model"


def _seed_news_thread(db, monkeypatch, link: str):
    _seed(db, monkeypatch)
    votes = {"source": "reddit", "metric": "upvotes", "value": 319, "delta": 150}
    post = _post(
        "@reddit-pulse",
        "thread",
        "https://www.reddit.com/r/LocalLLaMA/comments/newstest",
        votes,
        title=NEWS_TITLE,
        bodyText="",
        contentHref=link,
    )
    db.posts.insert_one(post)

    async def grove(entries):
        return [{"id": e["id"], "what": e["title"]} for e in entries]

    monkeypatch.setattr(daily_digest, "_call_grove", grove)


async def test_a_judged_thread_linking_a_news_article_can_take_a_slot(db, monkeypatch):
    _seed_news_thread(db, monkeypatch, "https://news.example.com/lab-blocks-research")
    _judge_with(monkeypatch, {NEWS_TITLE: GREAT})
    try:
        result = await daily_digest.generate_daily_digest(db=mongo._get_db(), now=NOW)

        assert [item["title"] for item in result["items"]] == [NEWS_TITLE]
        assert result["items"][0]["what"] == NEWS_TITLE
    finally:
        _cleanup(db)


async def test_an_image_thread_never_takes_a_slot(db, monkeypatch):
    _seed_news_thread(db, monkeypatch, "https://i.redd.it/meme.png")
    _judge_with(monkeypatch, {NEWS_TITLE: GREAT, "slottest": GREAT})
    try:
        result = await daily_digest.generate_daily_digest(db=mongo._get_db(), now=NOW)

        assert [item["title"] for item in result["items"]] == ["slottest"]
    finally:
        _cleanup(db)


async def test_without_the_judge_a_news_link_alone_is_not_enough(db, monkeypatch):
    _seed_news_thread(db, monkeypatch, "https://news.example.com/lab-blocks-research")
    try:
        result = await daily_digest.generate_daily_digest(db=mongo._get_db(), now=NOW)

        assert NEWS_TITLE not in [item["title"] for item in result["items"]]
    finally:
        _cleanup(db)


async def test_an_item_the_judge_cannot_read_falls_to_the_word_rule(db, monkeypatch):
    _seed_two_more_repos(db, monkeypatch)
    # @github-radar's posts passed its scope check; "quiet" has no AI word.
    unread = {"loud": None, "quiet": None}
    _judge_with(monkeypatch, {**unread, "slot-test-repo": GREAT, "slottest": GREAT})
    try:
        result = await daily_digest.generate_daily_digest(db=mongo._get_db(), now=NOW)

        titles = [item["title"] for item in result["items"]]
        assert titles == ["slot-test-repo", "loud", "slottest"]
    finally:
        _cleanup(db)


async def test_a_judge_that_rejects_everything_does_not_cancel_the_digest(
    db, monkeypatch
):
    _seed(db, monkeypatch)
    _judge_with(monkeypatch, {})
    try:
        result = await daily_digest.generate_daily_digest(db=mongo._get_db(), now=NOW)

        assert [item["url"] for item in result["items"]] == [REPO_URL, THREAD_URL]
        assert result["judged"] is False
    finally:
        _cleanup(db)


async def test_no_judgement_overrides_the_hard_rules(db, monkeypatch):
    _seed(db, monkeypatch)
    stars = {"source": "github", "metric": "github_stars", "value": 900}
    votes = {"source": "reddit", "metric": "upvotes", "value": 900, "delta": 90}
    awesome, nudes = "https://github.com/acme/awesome-agents", "An nsfw nudify app"
    link = "https://news.example.com/app"
    thread = "https://www.reddit.com/r/LocalLLaMA/comments/nudestest"
    db.posts.insert_many(
        [
            _post("@hidden-gems", "repo", awesome, stars),
            _post(
                "@reddit-pulse", "thread", thread, votes, title=nudes, contentHref=link
            ),
        ]
    )

    async def fake_batch(slugs, now=None, client=None):
        weekly = {"starsThisWeek": 500, "starsToday": 30, "days": []}
        return {"acme/awesome-agents": weekly, "acme/slot-test-repo": weekly}, {}

    monkeypatch.setattr(daily_digest, "fetch_stars_this_week_batch", fake_batch)
    good = ["awesome-agents", nudes, "slot-test-repo"]
    _judge_with(monkeypatch, dict.fromkeys(good, GREAT))
    try:
        result = await daily_digest.generate_daily_digest(db=mongo._get_db(), now=NOW)

        assert [item["title"] for item in result["items"]] == ["slot-test-repo"]
    finally:
        _cleanup(db)


async def test_a_judged_day_whose_items_cannot_be_written_still_goes_out(
    db, monkeypatch
):
    _seed_news_thread(db, monkeypatch, "https://news.example.com/lab-blocks-research")
    _judge_with(monkeypatch, {NEWS_TITLE: GREAT})

    async def grove_down(entries):
        raise RuntimeError("down")

    monkeypatch.setattr(daily_digest, "_call_grove", grove_down)
    try:
        result = await daily_digest.generate_daily_digest(db=mongo._get_db(), now=NOW)

        assert [item["title"] for item in result["items"]] == ["slot-test-repo"]
        assert result["judged"] is False
    finally:
        _cleanup(db)


@pytest.mark.parametrize(
    "repo, about, goes_out",
    [
        ("acme/imagegen", "Image generator", True),
        ("acme/awesome-llm", "Image generator", False),
        ("acme/nsfw-generator", "Image generator", False),
        ("acme/imagegen", "NSFW image generator", False),
    ],
)
async def test_a_thread_linking_a_barred_repo_never_takes_a_slot(
    db, monkeypatch, repo, about, goes_out
):
    _seed_news_thread(db, monkeypatch, f"https://github.com/{repo}")
    text = NEWS_TITLE + ". It explains the policy and its effect on open work." * 5
    db.posts.update_one(
        {"project.title": NEWS_TITLE}, {"$set": {"project.bodyText": text}}
    )

    async def lookup(*_args, **_kwargs):
        return {"description": about, "topics": []}

    monkeypatch.setattr(daily_digest, "_fetch_github_repo", lookup)
    _judge_with(monkeypatch, {NEWS_TITLE: GREAT, "slottest": GREAT})
    try:
        result = await daily_digest.generate_daily_digest(db=mongo._get_db(), now=NOW)

        titles = [item["title"] for item in result["items"]]
        assert (NEWS_TITLE in titles) is goes_out
    finally:
        _cleanup(db)
