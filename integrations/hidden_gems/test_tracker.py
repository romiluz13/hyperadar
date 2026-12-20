"""Tests for the hidden-gems daily snapshot tracker."""

import logging
from datetime import date, datetime, timezone

import pytest

from _shared import mongo


async def _no_backfill(db, project_id, current_stars, current_forks):
    """Hermetic stand-in for the star-history backfill (no network in tests)."""
    return 0


def test_discovery_bands_rotate_daily():
    """Four consecutive days use four different discovery bands, then cycle.

    Locks the fix for the closed discovery loop: a single fixed query
    re-tracked the same ~100 recently-updated repos forever.
    """
    from hidden_gems import tracker

    days = [date(2026, 9, 15), date(2026, 9, 16), date(2026, 9, 17),
            date(2026, 9, 18), date(2026, 9, 19)]
    bands = [
        tracker._band_for_date(datetime(d.year, d.month, d.day, tzinfo=timezone.utc))
        for d in days
    ]
    assert len(set(bands[:4])) == 4, "four consecutive days should use four different bands"
    assert bands[4] == bands[0], "the rotation should cycle back to the first band"
    assert all(b in tracker._DISCOVERY_BANDS for b in bands)


def test_discovery_bands_are_distinct_queries():
    """Every band must differ in star range, window, or sort — no duplicates."""
    from hidden_gems import tracker

    assert len(set(tracker._DISCOVERY_BANDS)) == len(tracker._DISCOVERY_BANDS)
    sorts = {b[2] for b in tracker._DISCOVERY_BANDS}
    assert sorts != {"updated"}, "bands must vary sort order, not just star ranges"


@pytest.mark.asyncio
async def test_search_candidates_logs_warning_on_exception(caplog):
    """A failed GitHub search logs a warning, not a silent swallow."""
    from hidden_gems import tracker

    class _BoomClient:
        async def get(self, *a, **kw):
            raise RuntimeError("network down")

    with caplog.at_level(logging.WARNING, logger="root"):
        result = await tracker._search_candidates(_BoomClient())

    assert result == [], "should return empty list on exception"
    assert any("GitHub search failed" in r.message for r in caplog.records), (
        "must log a warning with context when the search raises"
    )


@pytest.mark.asyncio
async def test_track_daily_snapshots_inserts_new_signals(db, monkeypatch):
    """New candidates get a signal snapshot with empty postId."""
    from hidden_gems import tracker

    fake_candidates = [
        {
            "url": "https://github.com/test/mock-ai-repo",
            "github_stars": 42,
            "github_forks": 5,
        },
        {
            "url": "https://github.com/test/mock-llm-tool",
            "github_stars": 100,
            "github_forks": 12,
        },
    ]

    async def fake_search(client):
        return fake_candidates

    monkeypatch.setattr(tracker, "_search_candidates", fake_search)
    monkeypatch.setattr(tracker, "backfill_star_history", _no_backfill)

    async_db = mongo._get_db()
    # Clean up any pre-existing data for our test repos
    async_db_sync = db
    async_db_sync.signals.delete_many(
        {"projectId": {"$in": [c["url"] for c in fake_candidates]}}
    )

    try:
        count = await tracker.track_daily_snapshots(async_db)
        assert count == 2

        stored = list(
            async_db_sync.signals.find(
                {"projectId": {"$in": [c["url"] for c in fake_candidates]}}
            )
        )
        assert len(stored) == 2
        for doc in stored:
            assert doc["postId"] == ""
            assert "github_stars" in doc
            assert "github_forks" in doc
            assert "capturedAt" in doc
    finally:
        async_db_sync.signals.delete_many(
            {"projectId": {"$in": [c["url"] for c in fake_candidates]}}
        )


@pytest.mark.asyncio
async def test_track_daily_snapshots_idempotent(db, monkeypatch):
    """Running twice on the same day does not duplicate snapshots."""
    from hidden_gems import tracker

    fake_candidates = [
        {
            "url": "https://github.com/test/idempotent-repo",
            "github_stars": 33,
            "github_forks": 3,
        },
    ]

    async def fake_search(client):
        return fake_candidates

    monkeypatch.setattr(tracker, "_search_candidates", fake_search)
    monkeypatch.setattr(tracker, "backfill_star_history", _no_backfill)

    async_db = mongo._get_db()
    async_db_sync = db
    async_db_sync.signals.delete_many(
        {"projectId": {"$in": [c["url"] for c in fake_candidates]}}
    )

    try:
        first_count = await tracker.track_daily_snapshots(async_db)
        assert first_count == 1

        second_count = await tracker.track_daily_snapshots(async_db)
        assert second_count == 0

        stored = list(
            async_db_sync.signals.find(
                {"projectId": "https://github.com/test/idempotent-repo"}
            )
        )
        assert len(stored) == 1
    finally:
        async_db_sync.signals.delete_many(
            {"projectId": {"$in": [c["url"] for c in fake_candidates]}}
        )


@pytest.mark.asyncio
async def test_track_daily_snapshots_empty_candidates(db, monkeypatch):
    """No candidates means zero snapshots and no errors."""
    from hidden_gems import tracker

    async def fake_search(client):
        return []

    monkeypatch.setattr(tracker, "_search_candidates", fake_search)
    monkeypatch.setattr(tracker, "backfill_star_history", _no_backfill)

    async_db = mongo._get_db()
    count = await tracker.track_daily_snapshots(async_db)
    assert count == 0


@pytest.mark.asyncio
async def test_track_daily_snapshots_backfills_cold_start_repo(db, monkeypatch):
    """A repo seen for the first time gets today's snapshot PLUS a
    star-history backfill — scoreable from day one instead of after 7+ days
    of our own snapshots."""
    from hidden_gems import tracker

    candidate = {
        "url": "https://github.com/test/cold-start-gem",
        "github_stars": 42,
        "github_forks": 5,
    }

    async def fake_search(client):
        return [candidate]

    monkeypatch.setattr(tracker, "_search_candidates", fake_search)

    backfill_calls = []

    async def fake_backfill(db_, project_id, current_stars, current_forks):
        backfill_calls.append((project_id, current_stars, current_forks))
        return 5  # pretend GitHub returned five weeks of history

    monkeypatch.setattr(tracker, "backfill_star_history", fake_backfill)

    async_db = mongo._get_db()
    db.signals.delete_many({"projectId": candidate["url"]})
    try:
        count = await tracker.track_daily_snapshots(async_db)
        assert count == 6, "1 snapshot for today + 5 backfilled days"
        assert backfill_calls == [
            (candidate["url"], candidate["github_stars"], candidate["github_forks"])
        ]
    finally:
        db.signals.delete_many({"projectId": candidate["url"]})


async def test_a_full_first_topic_does_not_starve_the_others():
    from hidden_gems import tracker

    class _Response:
        def __init__(self, items):
            self.items = items

        def raise_for_status(self):
            pass

        def json(self):
            return {"items": self.items}

    class _FullClient:
        async def get(self, _url, params, **_kwargs):
            topic = params["q"].split("topic:")[1].split()[0]
            return _Response(
                [
                    {"html_url": f"https://github.com/{topic}/{i}"}
                    for i in range(params["per_page"])
                ]
            )

    found = await tracker._search_candidates(_FullClient())

    owners = [c["url"].split("/")[-2] for c in found]
    assert {o: owners.count(o) for o in set(owners)} == {"ai": 33, "llm": 33, "agent": 33}


def test_one_band_reaches_the_gem_star_ceiling():
    from hidden_gems import source, tracker

    highest = max(int(b[0].split("..")[1]) for b in tracker._DISCOVERY_BANDS)
    assert highest == source.HIDDEN_GEM_MAX_STARS == 2000


async def test_the_search_skips_a_repo_marked_as_sexual_content():
    from hidden_gems.tracker import _search_candidates

    def item(name, about):
        return {
            "name": name,
            "html_url": f"https://github.com/acme/{name}",
            "description": about,
            "topics": ["ai"],
            "stargazers_count": 40,
            "forks_count": 4,
        }

    class _Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"items": [item("explicit", "AI porn maker"), item("fine", "A CLI")]}

    class _Client:
        async def get(self, *_args, **_kwargs):
            return _Response()

    found = await _search_candidates(_Client())

    assert [c["url"] for c in found] == ["https://github.com/acme/fine"]
