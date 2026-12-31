"""@github-radar's run as plain code (ticket 03), with fixture pages and faked GitHub.

Trending pages come from the 2026-11-26 fixtures. GitHub's REST answers, star
history and HN are faked per repo; every repo not named below answers with an
empty About line and no README, so the scope filter drops it.
"""

import asyncio
import base64
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

import agent
from _shared.write_post import validate_publication_input

_NOW = datetime(2026, 11, 26, 12, tzinfo=timezone.utc)
# Sunday 2026-11-22 00:00 UTC: the week holding _NOW.
_THIS_WEEK = 1_795_305_600
_DAY = 86_400
# Held before the site fixture makes asyncio.sleep return without yielding.
_REAL_SLEEP = asyncio.sleep
_FIXTURES = Path(__file__).parent / "testdata" / "trending"
_PAGES = {
    "https://github.com/trending?since=daily": "trending-daily.html",
    "https://github.com/trending?since=weekly": "trending-weekly.html",
    "https://github.com/trending/python?since=daily": "trending-python-daily.html",
    "https://github.com/trending/typescript?since=daily": "trending-typescript-daily.html",
}
# Distinct slugs across the four fixture pages, counted by hand from the pages:
# 16 daily, 13 more weekly, 17 more python, 13 more typescript.
_FIXTURE_SLUGS = 59
_FIXTURE_ROWS = 16 + 15 + 24 + 17
_JUNK = {
    "relevant": False,
    "useful": 1,
    "new": 1,
    "tryable": 1,
    "substance": 1,
    "reason": "Not for AI builders.",
}
_GREAT = {"relevant": True, "useful": 5, "new": 5, "tryable": 5, "substance": 5}
_FAIR = {"relevant": True, "useful": 3, "new": 3, "tryable": 3, "substance": 3}
_SEARCH_URL = "https://api.github.com/search/repositories"
# Ages 14-30, 31-60, 61-90, 91-180 and 181-365 days before _NOW, counted by hand.
_AGE_WINDOWS = (
    "2026-10-27..2026-11-12",
    "2026-09-27..2026-10-26",
    "2026-08-28..2026-09-26",
    "2026-05-30..2026-08-27",
    "2025-11-26..2026-05-29",
)
_AGE_KEYS = [f"created:{window}" for window in _AGE_WINDOWS]


def _history(days: list[int]) -> list[dict]:
    """Star-history buckets whose last 7 complete days before _NOW are ``days``, newest first."""
    return [
        {"week": _THIS_WEEK, "total": sum(days[:4]), "days": [*days[3::-1], 0, 0, 0]},
        {
            "week": _THIS_WEEK - 7 * _DAY,
            "total": sum(days[4:]),
            "days": [0, 0, 0, 0, days[6], days[5], days[4]],
        },
    ]


def _repo(slug, *, created, stars, forks, topics=(), description=""):
    return {
        "full_name": slug,
        "html_url": f"https://github.com/{slug}",
        "description": description,
        "topics": list(topics),
        "stargazers_count": stars,
        "forks_count": forks,
        "created_at": created,
    }


class _Response:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code = status
        self._payload = payload
        self.text = text
        self.headers = {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}",
                request=None,
                response=httpx.Response(self.status_code, headers=self.headers),
            )


class _Site:
    """Answers every URL the run reads, and records the requests."""

    def __init__(self):
        self.pages = {
            url: (_FIXTURES / name).read_text() for url, name in _PAGES.items()
        }
        self.repos: dict[str, dict] = {}
        self.repo_status: int | None = None
        self.histories: dict[str, list[dict]] = {}
        self.readmes: dict[str, str] = {}
        self.hn: dict[str, list[dict]] = {}
        self.search: dict[str, list[dict]] = {}
        self.searches: list[dict] = []
        self.failing_searches: set[str] = set()
        self.looked_up: list[str] = []
        self.requested: list[str] = []
        self.rate_limit: _Response | Exception = _Response(404, {})
        self.findarepo: list[str] | int = []
        # Judge scores by slug: None for all is an outage, for one no answer.
        self.scores: dict[str, dict] | None = None
        self.judged: list[str] = []
        self.missing: set[str] = set()

    def judge(self, payload):
        if self.scores is None:
            return _Response(503)
        entries = json.loads(payload["messages"][1]["content"])
        self.judged += [e["title"] for e in entries]
        rows = [
            {"id": e["id"], **_JUNK, **(self.scores.get(e["title"], {}) or {})}
            for e in entries
            if self.scores.get(e["title"], {}) is not None
        ]
        message = {"content": json.dumps({"items": rows})}
        return _Response(payload={"choices": [{"message": message}]})

    def answer(self, url, params):
        self.requested.append(f"{url} {params.get('query', '')}")
        if url in self.pages:
            page = self.pages[url]
            return _Response(page) if isinstance(page, int) else _Response(text=page)
        if url == "https://api.github.com/rate_limit":
            if isinstance(self.rate_limit, Exception):
                raise self.rate_limit
            return self.rate_limit
        if url == "https://findarepo.com/data/trending.json":
            if isinstance(self.findarepo, int):
                return _Response(self.findarepo)
            return _Response(payload={"items": [{"repo": r} for r in self.findarepo]})
        if url == _SEARCH_URL:
            self.searches.append(params)
            first = params["q"].split()[0]
            if "topic:" in first:
                topic = first.removeprefix("topic:")
            else:
                topic = "fresh" if first.startswith("created:>") else first
            if topic in self.failing_searches:
                return _Response(422, {"message": "boom"})
            return _Response(payload={"items": self.search.get(topic, [])})
        if url.startswith("https://hn.algolia.com/"):
            slug = params["query"].strip('"')
            return _Response(payload={"hits": self.hn.get(slug, [])})
        slug, _, rest = url.removeprefix("https://api.github.com/repos/").partition("/")
        slug = f"{slug}/{rest.split('/')[0]}"
        if url.endswith("/stargazers/history"):
            self.looked_up.append(slug)
            return _Response(payload=self.histories.get(slug, _history([0] * 7)))
        if url.endswith("/readme"):
            if slug not in self.readmes:
                return _Response(404, {"message": "Not Found"})
            content = base64.b64encode(self.readmes[slug].encode()).decode()
            return _Response(payload={"content": content, "encoding": "base64"})
        if slug in self.missing:
            return _Response(404, {"message": "Not Found"})
        if self.repo_status:
            return _Response(self.repo_status, {"message": "boom"})
        return _Response(
            payload=self.repos.get(
                slug, _repo(slug, created="2020-01-01T00:00:00Z", stars=1000, forks=10)
            )
        )


class _Collection:
    def __init__(self, posted=None):
        self.posted = posted or {}
        self.inserted: list[dict] = []

    async def insert_many(self, docs):
        self.inserted += docs

        class _Result:
            inserted_ids = list(range(len(docs)))

        return _Result()

    async def find_one(self, query, *_args, **_kwargs):
        days_ago = self.posted.get(query["project.url"])
        if days_ago is None:
            return None
        return {"postedAt": datetime.now(timezone.utc) - timedelta(days=days_ago)}


class _Digests:
    def __init__(self, featured):
        self.featured = featured

    def find(self, *_args, **_kwargs):
        docs = [{"servedUrls": self.featured}]

        class _Cursor:
            async def to_list(self, _length):
                return docs

        return _Cursor()


class _Db:
    """Only the collections @github-radar may touch exist; reading any other raises."""

    def __init__(self, posted=None, featured=()):
        self._collections = {
            "digests": _Digests(list(featured)),
            "trending_snapshots": _Collection(),
            "posts": _Collection(posted),
        }
        self.touched: set[str] = set()

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        self.touched.add(name)
        return self._collections[name]


@pytest.fixture
def site(monkeypatch):
    import github_source
    import trending_source

    site = _Site()

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def aclose(self):
            pass

        async def get(self, url, params=None, **_kwargs):
            return site.answer(url, params or {})

        async def post(self, _url, json=None, **_kwargs):
            return site.judge(json)

    async def no_sleep(_seconds):
        pass

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(trending_source.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(github_source.asyncio, "sleep", no_sleep)
    return site


@pytest.fixture
def written(monkeypatch):
    posts: list[dict] = []

    async def fake_write_post(
        handle, name, bio, source_type, project, blurb, verdict, signal, rank_score
    ):
        validate_publication_input(project, verdict, rank_score)
        posts.append(
            {
                "handle": handle,
                "project": project,
                "blurb": blurb,
                "verdict": verdict,
                "signal": signal,
                "rank_score": rank_score,
            }
        )
        return f"post-{len(posts)}"

    monkeypatch.setattr(agent, "write_post", fake_write_post)
    return posts


def _trending_day(site):
    """Six named fixture repos: three qualify, one each is on cooldown, off scope and farmed."""
    site.repos.update(
        {
            "elementalsouls/Claude-BugHunter": _repo(
                "elementalsouls/Claude-BugHunter",
                created="2026-11-01T00:00:00Z",
                stars=24_333,
                forks=2_476,
                description="A Claude Code skill bundle for bug hunting",
            ),
            "firecrawl/firecrawl": _repo(
                "firecrawl/firecrawl",
                created="2022-04-15T00:00:00Z",
                stars=210_817,
                forks=11_046,
                topics=["ai", "scraper"],
            ),
            "obra/superpowers": _repo(
                "obra/superpowers",
                created="2025-10-09T00:00:00Z",
                stars=327_351,
                forks=29_029,
                description="An agentic skills framework",
            ),
            "cursor/plugins": _repo(
                "cursor/plugins",
                created="2025-08-01T00:00:00Z",
                stars=19_755,
                forks=2_136,
                topics=["ai", "plugins"],
            ),
            "nginx/nginx": _repo(
                "nginx/nginx",
                created="2015-03-27T00:00:00Z",
                stars=33_501,
                forks=8_418,
                topics=["nginx", "http", "web-server"],
                description="The official NGINX Open Source repository.",
            ),
            "mvanhorn/last30days-skill": _repo(
                "mvanhorn/last30days-skill",
                created="2025-06-01T00:00:00Z",
                stars=75_649,
                forks=6_671,
                description="AI agent skill that researches any topic",
            ),
        }
    )
    site.readmes["nginx/nginx"] = "NGINX is an HTTP web server and reverse proxy."
    site.histories.update(
        {
            "elementalsouls/Claude-BugHunter": _history(
                [1600, 1500, 1400, 1300, 1200, 1100, 900]
            ),
            "firecrawl/firecrawl": _history([1042, 1000, 1000, 1000, 1000, 1000, 958]),
            "obra/superpowers": _history([853, 857, 860, 850, 860, 860, 860]),
            "cursor/plugins": _history([268, 250, 250, 250, 250, 250, 232]),
            "mvanhorn/last30days-skill": _history([5000, 50, 50, 50, 50, 50, 50]),
            "nginx/nginx": _history([100] * 7),
        }
    )
    # A 300-point story lifts superpowers past firecrawl.
    site.hn["obra/superpowers"] = [
        {
            "objectID": "1",
            "points": 300,
            "num_comments": 40,
            "title": "Superpowers: an agentic skills framework",
            "url": "https://github.com/obra/superpowers",
            "created_at_i": _THIS_WEEK + 2 * _DAY,
        }
    ]


async def test_a_run_writes_qualifying_trending_repos_in_hype_order(
    site, written, capsys
):
    _trending_day(site)
    db = _Db(posted={"https://github.com/cursor/plugins": 3})

    considered = await agent.scan(db, now=_NOW)

    assert [post["project"]["url"] for post in written] == [
        "https://github.com/elementalsouls/Claude-BugHunter",
        "https://github.com/obra/superpowers",
        "https://github.com/firecrawl/firecrawl",
    ]
    assert considered == _FIXTURE_SLUGS
    assert {post["handle"] for post in written} == {"@github-radar"}
    first = written[0]
    # Hype 3.403 (9,000 this week on a 15,333 base, 1,600 yesterday, 25 days old) × 25.
    assert first["rank_score"] == first["project"]["momentumScore"] == 85
    assert first["verdict"] == "emerging"
    assert [post["verdict"] for post in written[1:]] == ["hype looks real"] * 2
    assert first["signal"]["delta"] == 9_000
    assert "9,000" in first["blurb"]
    out = capsys.readouterr().out
    assert "cursor/plugins" in out and "cooldown" in out


async def test_off_scope_and_farmed_repos_are_dropped_with_their_reasons(
    site, written, capsys
):
    _trending_day(site)

    await agent.scan(_Db(), now=_NOW)

    urls = {post["project"]["url"] for post in written}
    assert "https://github.com/nginx/nginx" not in urls
    assert "https://github.com/mvanhorn/last30days-skill" not in urls
    out = capsys.readouterr().out
    nginx = next(line for line in out.splitlines() if "nginx/nginx" in line)
    assert "off-scope" in nginx
    farmed = next(
        line for line in out.splitlines() if "mvanhorn/last30days-skill" in line
    )
    assert "5000 of 5300" in farmed


async def test_a_run_writes_no_signals_snapshot_rows(site, written):
    _trending_day(site)
    db = _Db()

    await agent.scan(db, now=_NOW)

    assert db.touched == {"trending_snapshots", "posts", "digests"}
    assert len(db.trending_snapshots.inserted) == _FIXTURE_ROWS


async def test_when_trending_fails_rest_search_supplies_candidates_scored_the_same_way(
    site, written
):
    site.pages["https://github.com/trending?since=daily"] = 503
    young = _repo(
        "acme/young-agent",
        created="2026-10-01T00:00:00Z",
        stars=1_100,
        forks=40,
        topics=["agent"],
    )
    older = _repo(
        "acme/older-llm",
        created="2026-09-01T00:00:00Z",
        stars=5_000,
        forks=90,
        topics=["llm"],
    )
    site.search = {"ai": [older], "llm": [older, young]}
    site.histories["acme/young-agent"] = _history([100, 150, 150, 150, 150, 150, 150])
    site.histories["acme/older-llm"] = _history([20, 20, 20, 20, 20, 20, 30])
    db = _Db()

    considered = await agent.scan(db, now=_NOW)

    assert [s["q"] for s in site.searches] == [
        "created:>2026-11-12 stars:>100",
        *(
            f"topic:{topic} created:>2026-08-28 stars:>100"
            for topic in ("ai", "llm", "agent")
        ),
        *(f"created:{window} stars:>100" for window in _AGE_WINDOWS),
    ]
    assert {s["sort"] for s in site.searches} == {"stars"}
    assert considered == 2
    assert [post["project"]["url"] for post in written] == [
        "https://github.com/acme/young-agent",
        "https://github.com/acme/older-llm",
    ]
    # Hype 2.530 (1,000 this week on a 100 floor base, 100 yesterday, 56 days old) × 25.
    assert written[0]["rank_score"] == 63
    assert written[0]["verdict"] == "emerging"
    assert db.trending_snapshots.inserted == []


async def test_more_than_half_the_repo_lookups_failing_raises(site, written):
    site.repo_status = 500

    import github_source

    with pytest.raises(github_source.EnrichmentFailed):
        await agent.scan(_Db(), now=_NOW)
    assert written == []


@pytest.mark.parametrize(
    "hype, score", [(0.0, 0), (1.234, 31), (2.0, 50), (3.99, 100), (4.3, 100)]
)
def test_post_score_is_25_times_hype_capped_at_100(hype, score):
    assert agent.post_score(hype) == score


@pytest.mark.parametrize(
    "age_days, verdict",
    [
        (1, "emerging"),
        (89, "emerging"),
        (90, "hype looks real"),
        (400, "hype looks real"),
    ],
)
def test_verdict_is_emerging_under_90_days_old(age_days, verdict):
    assert agent.verdict_for(_NOW - timedelta(days=age_days), _NOW) == verdict


@pytest.mark.parametrize("considered, active", [(3, True), (0, False)])
async def test_the_runner_runs_the_plain_scan_without_an_agent_or_checkpointer(
    monkeypatch, considered, active
):
    from unittest.mock import AsyncMock

    from _shared import port_client, write_post
    from _shared import runner as runner_module

    async def no_preflight(_handle):
        return []

    seen = {}

    async def fake_summarize(_handle, thread_id, _start, *, agent_was_active):
        seen["active"] = agent_was_active
        return {
            "thread_id": thread_id,
            "posts_today": 0,
            "posts_written": 0,
            "synced_this_run": 0,
            "pending_port_syncs": 0,
            "ok": agent_was_active,
        }

    monkeypatch.setattr(runner_module.doctor, "preflight", no_preflight)
    monkeypatch.setattr(port_client, "upsert_agent", lambda *_args: {"ok": True})
    monkeypatch.setattr(
        port_client, "record_agent_success", lambda *_args: {"ok": True}
    )
    monkeypatch.setattr(write_post, "repair_pending_posts", AsyncMock(return_value=0))
    monkeypatch.setattr(runner_module, "summarize_run", fake_summarize)
    run_ids = []

    async def plain_scan():
        run_ids.append(write_post.current_run_id.get())
        return considered

    record: dict = {}
    summary = await runner_module._run_agent_cycle(
        "@github-radar",
        "GitHub Radar",
        "bio",
        "github",
        None,
        record,
        plain_scan=plain_scan,
    )

    assert run_ids == [record["threadId"]]
    assert record["candidatesConsidered"] == considered
    assert seen["active"] is active
    assert summary["ok"] is active


async def test_main_hands_the_runner_the_plain_scan_and_no_agent(monkeypatch):
    import main

    calls = {}
    database = object()

    async def fake_run_agent(*args, **kwargs):
        calls["args"], calls["kwargs"] = args, kwargs
        calls["considered"] = await kwargs["plain_scan"]()
        return {"ok": True}

    async def fake_scan(db, now=None):
        calls["db"] = db
        return 7

    monkeypatch.setattr(main, "run_agent", fake_run_agent)
    monkeypatch.setattr(main.mongo, "_get_db", lambda: database)
    monkeypatch.setattr(agent, "scan", fake_scan)

    await main.run_once()

    assert calls["args"] == (
        agent.AGENT_HANDLE,
        agent.AGENT_NAME,
        agent.AGENT_BIO,
        agent.SOURCE_TYPE,
    )
    assert set(calls["kwargs"]) == {"plain_scan"}
    assert calls["db"] is database and calls["considered"] == 7


async def test_a_plain_scan_past_the_runner_deadline_is_stopped(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock

    from _shared import port_client, write_post
    from _shared import runner as runner_module

    async def no_preflight(_handle):
        return []

    async def hanging_scan():
        await asyncio.Event().wait()

    monkeypatch.setattr(runner_module, "AGENT_INVOCATION_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(runner_module.doctor, "preflight", no_preflight)
    monkeypatch.setattr(port_client, "upsert_agent", lambda *_args: {"ok": True})
    monkeypatch.setattr(write_post, "repair_pending_posts", AsyncMock(return_value=0))

    cycle = asyncio.create_task(
        runner_module._run_agent_cycle(
            "@github-radar",
            "GitHub Radar",
            "bio",
            "github",
            None,
            {},
            plain_scan=hanging_scan,
        )
    )
    done, _ = await asyncio.wait({cycle}, timeout=1)
    cycle.cancel()

    assert cycle in done, "the runner let a hung plain scan run past its deadline"
    assert isinstance(cycle.exception(), TimeoutError)


async def _eligible_day(site, count: int) -> list[str]:
    """``count`` in-scope fixture repos with flat weeks, strongest first."""
    import trending_source

    rows = await trending_source.fetch_trending()
    slugs = list(dict.fromkeys(row.slug for row in rows))[:count]
    for i, slug in enumerate(slugs):
        site.repos[slug] = _repo(
            slug,
            created="2020-01-01T00:00:00Z",
            stars=50_000,
            forks=5_000,
            description="An AI agent framework",
        )
        site.histories[slug] = _history([1_000 - 50 * i] * 7)
    return [f"https://github.com/{slug}" for slug in slugs]


async def test_a_run_writes_only_the_top_ten_repos_by_hype(site, written):
    urls = await _eligible_day(site, 12)

    considered = await agent.scan(_Db(), now=_NOW)

    assert [post["project"]["url"] for post in written] == urls[:10]
    assert considered == _FIXTURE_SLUGS


async def test_a_repo_in_cooldown_does_not_take_one_of_the_ten_places(site, written):
    urls = await _eligible_day(site, 12)

    await agent.scan(_Db(posted={urls[0]: 3}), now=_NOW)

    assert [post["project"]["url"] for post in written] == urls[1:11]


async def test_a_launch_missing_from_healthy_trending_is_found_by_search(
    site, written, capsys
):
    launch = _repo(
        "acme/voice-agent",
        created="2026-11-20T00:00:00Z",
        stars=30_000,
        forks=4_000,
        description="Desktop voice agent",
    )
    site.search = {"fresh": [launch], "llm": [{**launch, "full_name": "Acme/Voice-Agent"}]}
    site.histories["acme/voice-agent"] = _history([9_000, 9_000, 8_000, 0, 0, 0, 0])
    site.failing_searches = {"ai"}

    considered = await agent.scan(_Db(), now=_NOW)

    assert [p["project"]["url"] for p in written] == [
        "https://github.com/acme/voice-agent"
    ]
    assert considered == _FIXTURE_SLUGS + 1
    assert site.searches[0]["q"] == "created:>2026-11-12 stars:>100"
    assert site.searches[0]["per_page"] == 100
    assert "search ai failed" in capsys.readouterr().out


async def test_every_discovery_route_failing_raises(site, written):
    site.pages["https://github.com/trending?since=daily"] = 503
    site.failing_searches = {"fresh", "ai", "llm", "agent", *_AGE_KEYS}

    with pytest.raises(RuntimeError, match="every discovery route failed"):
        await agent.scan(_Db(), now=_NOW)


async def test_a_licence_text_repo_is_not_in_scope(site, written):
    repo = _repo(
        "acme/nc-licence",
        created="2026-11-20T00:00:00Z",
        stars=4_000,
        forks=300,
        description="MIT + NO CLAUDE License (MITNC-1.0): terms except for Anthropic",
    )
    site.search = {"fresh": [repo]}
    site.histories["acme/nc-licence"] = _history([500] * 7)

    await agent.scan(_Db(), now=_NOW)

    assert written == []


async def test_a_licence_mention_in_the_readme_alone_is_not_in_scope(site, written):
    repo = _repo(
        "acme/night-club",
        created="2026-11-20T00:00:00Z",
        stars=3_000,
        forks=300,
        description="A shop",
    )
    site.search = {"fresh": [repo]}
    site.readmes["acme/night-club"] = "MIT licence. Copyright (c) 2026 Claude Dupont."
    site.histories["acme/night-club"] = _history([400] * 7)

    await agent.scan(_Db(), now=_NOW)

    assert written == []


async def test_a_featured_repo_leaves_its_place_to_the_next_and_overflow_is_logged(
    site, written, capsys
):
    urls = await _eligible_day(site, 12)

    await agent.scan(_Db(featured=[urls[0]]), now=_NOW)

    assert [post["project"]["url"] for post in written] == urls[1:11]
    out = capsys.readouterr().out
    assert f"over the 10-post cap: {urls[11].removeprefix('https://github.com/')}" in out


async def test_one_age_search_failing_leaves_the_others(site, written, capsys):
    launch = _repo(
        "acme/summer-agent",
        created="2026-07-01T00:00:00Z",
        stars=9_000,
        forks=900,
        description="AI agent for the terminal",
    )
    site.search = {_AGE_KEYS[3]: [launch]}
    site.histories["acme/summer-agent"] = _history([300] * 7)
    site.failing_searches = {_AGE_KEYS[0]}

    await agent.scan(_Db(), now=_NOW)

    assert [p["project"]["url"] for p in written] == [launch["html_url"]]
    assert f"search {_AGE_KEYS[0]} failed" in capsys.readouterr().out


async def test_trending_repos_are_always_looked_up_and_the_251st_other_is_not(
    site, written, capsys
):
    # Same age, so stars order them: other-250 is the slowest of 251.
    others = [
        _repo(
            f"acme/other-{i:03}",
            created="2026-07-01T00:00:00Z",
            stars=10_000 - i,
            forks=10,
        )
        for i in range(251)
    ]
    site.search = {_AGE_KEYS[3]: others[::-1]}

    await agent.scan(_Db(), now=_NOW)

    looked_up = set(site.looked_up)
    assert "acme/other-249" in looked_up and "acme/other-250" not in looked_up
    assert len(looked_up) == _FIXTURE_SLUGS + 250
    assert "1 candidate(s) beyond the 250 star-history budget" in capsys.readouterr().out


async def test_a_repo_under_100_stars_this_week_costs_no_readme_or_hn_request(
    site, written
):
    quiet = _repo("acme/quiet", created="2026-11-20T00:00:00Z", stars=500, forks=5)
    site.search = {"fresh": [quiet]}
    site.histories["acme/quiet"] = _history([99, 0, 0, 0, 0, 0, 0])

    await agent.scan(_Db(), now=_NOW)

    assert "acme/quiet" in site.looked_up
    assert not [u for u in site.requested if "acme/quiet" in u and "history" not in u]


async def test_unreadable_digest_memory_still_lets_the_scan_post(site, written, capsys):
    urls = await _eligible_day(site, 2)
    db = _Db()

    def broken(*_args, **_kwargs):
        raise RuntimeError("read failed")

    db.digests.find = broken

    await agent.scan(db, now=_NOW)

    assert [post["project"]["url"] for post in written] == urls
    assert "digest memory unreadable" in capsys.readouterr().out


async def test_the_over_cap_log_names_only_publishable_repos(site, written, capsys):
    urls = await _eligible_day(site, 13)

    await agent.scan(_Db(posted={urls[11]: 3}), now=_NOW)

    over = next(
        line for line in capsys.readouterr().out.splitlines() if "over the" in line
    )
    slugs = [url.removeprefix("https://github.com/") for url in urls]
    assert over.endswith(f"cap: {slugs[10]}, {slugs[12]}")


def _quota(remaining):
    return _Response(payload={"resources": {"core": {"remaining": remaining}}})


class _NotJson(_Response):
    def json(self):
        raise ValueError("not JSON")


@pytest.mark.parametrize(
    "answer, budget",
    [
        (_quota(4999), 700),
        (_quota(4000), 700),
        (_quota(3999), 250),
        (_quota(60), 250),
        (_quota("5000"), 250),
        (_quota(None), 250),
        (_Response(payload={}), 250),
        (_Response(payload=[]), 250),
        (_Response(500, {}), 250),
        (_Response(401, {"resources": {"core": {"remaining": 5000}}}), 250),
        (_NotJson(), 250),
        (httpx.ConnectError("boom"), 250),
    ],
)
async def test_the_token_quota_picks_the_history_budget(
    site, written, capsys, answer, budget
):
    site.rate_limit = answer
    site.search["fresh"] = [
        _repo(f"many/repo-{i}", created="2026-11-20T00:00:00Z", stars=200, forks=10)
        for i in range(800)
    ]

    await agent.scan(_Db(), _NOW)

    assert sum(slug.startswith("many/") for slug in site.looked_up) == budget
    assert f"star-history budget: {budget}" in capsys.readouterr().out


async def test_readmes_are_read_eight_at_once_and_repos_keep_their_order(
    site, written, monkeypatch
):
    slugs = [f"many/repo-{i:02}" for i in range(20)]
    site.search["fresh"] = [
        _repo(slug, created="2026-11-20T00:00:00Z", stars=200, forks=10)
        for slug in slugs
    ]
    for slug in slugs:
        site.histories[slug] = _history([100] * 7)
        site.readmes[slug] = "A CLI for developers."
    reading: list[str] = []
    most_at_once = 0

    async def slow_readmes(_client, url, params=None, **_kwargs):
        nonlocal most_at_once
        if not url.endswith("/readme"):
            return site.answer(url, params or {})
        reading.append(url)
        most_at_once = max(most_at_once, len(reading))
        # Later repos answer first, so completion order is not request order.
        number = url.split("repo-")[-1].split("/")[0] if "repo-" in url else "19"
        for _ in range(20 - int(number)):
            await _REAL_SLEEP(0)
        reading.remove(url)
        return site.answer(url, params or {})

    monkeypatch.setattr(httpx.AsyncClient, "get", slow_readmes)

    await agent.scan(_Db(), _NOW)

    asked_hn = [
        request.split('"')[1]
        for request in site.requested
        if request.startswith("https://hn.algolia.com/") and '"many/' in request
    ]
    assert most_at_once == 8
    assert asked_hn == slugs


@pytest.fixture
def judge_on(monkeypatch):
    from _shared import value_judge

    for name in ("GROVE_API_KEY", "GROVE_BASE_URL", "GROVE_MODEL"):
        monkeypatch.setenv(name, "https://model.test")
    monkeypatch.setattr(value_judge, "_RETRY_WAIT_SECONDS", 0)


async def test_the_judge_decides_what_is_posted_and_value_can_beat_stars(
    site, written, judge_on
):
    _trending_day(site)
    # nginx has no AI keyword and Claude-BugHunter has the most stars.
    site.scores = {"nginx/nginx": _GREAT, "elementalsouls/Claude-BugHunter": _FAIR}

    await agent.scan(_Db(), now=_NOW)

    assert [p["project"]["title"] for p in written] == [
        "nginx/nginx",
        "elementalsouls/Claude-BugHunter",
    ]


async def test_the_judge_cannot_override_the_hard_rules(site, written, judge_on):
    _trending_day(site)
    site.repos["nginx/nginx"]["topics"] = ["nsfw"]
    site.repos["cursor/plugins"]["full_name"] = "cursor/awesome-plugins"
    site.histories["cursor/awesome-plugins"] = site.histories["cursor/plugins"]
    # last30days-skill took 5,000 of its 5,300 stars in one day.
    names = ["nginx/nginx", "cursor/awesome-plugins", "mvanhorn/last30days-skill"]
    site.scores = dict.fromkeys(names, _GREAT)

    await agent.scan(_Db(), now=_NOW)

    assert written == []
    assert "nginx/nginx" not in site.judged
    assert "cursor/awesome-plugins" not in site.judged


async def test_a_repo_already_sent_is_not_judged_again(site, written, judge_on):
    _trending_day(site)
    site.scores = {"nginx/nginx": _GREAT, "firecrawl/firecrawl": _GREAT}

    await agent.scan(_Db(featured=["https://github.com/nginx/nginx"]), now=_NOW)

    assert [p["project"]["title"] for p in written] == ["firecrawl/firecrawl"]
    assert "nginx/nginx" not in site.judged


async def test_a_judge_outage_falls_back_to_the_word_rules(
    site, written, judge_on, capsys
):
    _trending_day(site)
    site.scores = None

    await agent.scan(_Db(), now=_NOW)

    titles = [p["project"]["title"] for p in written]
    assert "elementalsouls/Claude-BugHunter" in titles
    assert "nginx/nginx" not in titles
    assert "judge unavailable" in capsys.readouterr().out


async def test_findarepo_adds_a_repo_no_other_route_found(site, written):
    site.findarepo = ["old/agent-tool", "not a slug"]
    site.repos["old/agent-tool"] = _repo(
        "old/agent-tool",
        created="2023-01-01T00:00:00Z",
        stars=90_000,
        forks=900,
        topics=["ai"],
    )
    site.histories["old/agent-tool"] = _history([400] * 7)

    await agent.scan(_Db(), now=_NOW)

    assert [p["project"]["title"] for p in written] == ["old/agent-tool"]
    assert written[0]["signal"]["delta"] == 2800


async def test_findarepo_failing_costs_nothing_else(site, written):
    _trending_day(site)
    site.findarepo = 500

    await agent.scan(_Db(), now=_NOW)

    assert written


async def test_dead_findarepo_names_do_not_cost_the_trending_repos(site, written):
    _trending_day(site)
    site.findarepo = [f"gone/repo-{n}" for n in range(100)]
    site.missing = set(site.findarepo)

    await agent.scan(_Db(), now=_NOW)

    assert "elementalsouls/Claude-BugHunter" in [p["project"]["title"] for p in written]


async def test_a_repo_the_judge_cannot_read_falls_to_the_word_rules(
    site, written, judge_on
):
    _trending_day(site)
    site.scores = {
        "firecrawl/firecrawl": _GREAT,
        "elementalsouls/Claude-BugHunter": None,
        "nginx/nginx": None,
    }

    await agent.scan(_Db(), now=_NOW)

    assert [p["project"]["title"] for p in written] == [
        "firecrawl/firecrawl",
        "elementalsouls/Claude-BugHunter",
    ]


async def test_the_judge_s_reasons_stay_out_of_the_public_log(
    site, written, judge_on, capsys
):
    _trending_day(site)
    site.scores = {"firecrawl/firecrawl": _GREAT}

    await agent.scan(_Db(), now=_NOW)

    assert _JUNK["reason"] not in capsys.readouterr().out
