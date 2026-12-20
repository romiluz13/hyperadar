"""Hidden gems source — HN candidates + breakout prediction pipeline.

@hidden-gems finds things BEFORE they blow up: HN Show HN posts linking to
novel repos and repos identified by the momentum-score breakout gate.

arXiv paper discovery was removed: export.arxiv.org inconsistently rejects
the Python HTTP client with 406 (while accepting curl), so the source could
not be made reliable.

Each Show HN candidate keeps Algolia's ``story_text`` (the post's own text, as
HTML; empty for a URL post, whose hit omits the key) as ``story_text``; the
agent stores it as ``project.storyText``, which the daily digest's HN gate reads.
"""

import logging
import os
from datetime import datetime, timedelta, timezone

import httpx

from _shared.engagement import engagement_boost, fetch_hn_engagement, repo_slug
from _shared.momentum import (
    _acceleration,
    _engagement_depth,
    _is_monotonic_growth,
    _velocity,
    compute_momentum_score,
    passes_fake_star_filter,
    publish_score_threshold,
    should_publish_hidden_gem,
)
from _shared.mongo import (
    NEVER_POSTED_DAYS,
    get_last_published_days,
    load_active_star_histories,
)
from _shared.run_notes import add_run_note
from _shared.scope_keywords import marked_sexual
from hidden_gems.tracker import track_daily_snapshots

_github_token = os.environ.get("GITHUB_TOKEN", "")
_headers = (
    {"Authorization": f"token {_github_token}", "Accept": "application/vnd.github+json"}
    if _github_token
    else {}
)

_MIN_HISTORY_DAYS = 7
# A gem is hidden: past this many stars the crowd has already found it
# (audit 2026-11-09: median gem had 4,018 stars, some over 100k).
HIDDEN_GEM_MAX_STARS = 2000
HIDDEN_GEMS_MAX_PER_RUN = 5
_SHOW_HN_SHARE = 2
SHOW_HN_WINDOW_HOURS = 72
SHOW_HN_MIN_POINTS = 30
# Show HN launches fetched before the gem rules filter them down to the run's slots.
SHOW_HN_POOL = 15


def normalize_hn_story(story: dict, story_id: int) -> dict:
    """Keep Hacker News evidence labeled as Hacker News evidence."""
    url = story.get("url", "")
    title = story.get("title", "")
    return {
        "url": url or f"https://news.ycombinator.com/item?id={story_id}",
        "title": title[:200],
        "kind": "repo" if "github.com" in url else "thread",
        "description": title,
        "topics": ["hn", "hidden-gem", "ai"],
        "discovery_source": "hacker_news",
        "evidence_url": f"https://news.ycombinator.com/item?id={story_id}",
        "hn_points": story.get("score", 0),
        "hn_comments": story.get("descendants", 0),
    }


async def fetch_hn_candidates(
    max_results: int = 5, client: httpx.AsyncClient | None = None
) -> list[dict]:
    """Fetch Show HN launches from the last 72 hours with traction, strongest first.

    Algolia's ``search_by_date`` with a ``created_at_i`` floor returns only
    fresh launches; the relevance-ranked ``search`` index returned all-time
    classics from 2012 (audit 2026-11-09). Show HN posts surface GitHub repos
    24-48h before they trend.
    """
    since = int(
        (datetime.now(timezone.utc) - timedelta(hours=SHOW_HN_WINDOW_HOURS)).timestamp()
    )
    candidates: list[dict] = []
    owns_client = client is None
    if client is None:
        client = httpx.AsyncClient(timeout=30)
    try:
        r = await client.get(
            "https://hn.algolia.com/api/v1/search_by_date",
            params={
                "tags": "show_hn",
                "numericFilters": f"created_at_i>{since},points>{SHOW_HN_MIN_POINTS}",
                "hitsPerPage": 50,
            },
        )
        r.raise_for_status()
        hits = r.json().get("hits", [])
    finally:
        if owns_client:
            await client.aclose()
    if not hits:
        add_run_note(
            f"HN Algolia returned 0 Show HN stories over {SHOW_HN_MIN_POINTS} points "
            f"in the last {SHOW_HN_WINDOW_HOURS}h"
        )
    hits.sort(key=lambda hit: hit.get("points") or 0, reverse=True)
    for hit in hits:
        if len(candidates) >= max_results:
            break
        url = hit.get("url") or ""
        title = hit.get("title") or ""
        story_id = hit.get("objectID") or ""
        if not title:
            continue
        candidates.append(
            {
                "url": url or f"https://news.ycombinator.com/item?id={story_id}",
                "title": title[:200],
                "kind": "repo" if "github.com" in url else "thread",
                "description": title,
                "topics": ["hn", "hidden-gem", "ai"],
                "discovery_source": "hacker_news",
                "evidence_url": f"https://news.ycombinator.com/item?id={story_id}",
                "hn_points": hit.get("points", 0),
                "hn_comments": hit.get("num_comments", 0),
                "story_text": hit.get("story_text") or "",
            }
        )
    return candidates


async def fetch_low_star_github_candidates(max_results: int = 15) -> list[dict]:
    """Recently created GitHub repos with 10–200 stars (true hidden gems).

    Searches across ai, llm, and agent topics to find niche tools.
    """
    since = (datetime.now(timezone.utc) - timedelta(days=90)).strftime("%Y-%m-%d")
    all_candidates = []
    async with httpx.AsyncClient(timeout=30) as client:
        for topic in ["ai", "llm", "agent"]:
            if len(all_candidates) >= max_results:
                break
            params = {
                "q": f"created:>{since} stars:10..200 topic:{topic} sort:updated",
                "sort": "updated",
                "order": "desc",
                "per_page": min(max_results - len(all_candidates), 30),
            }
            try:
                r = await client.get(
                    "https://api.github.com/search/repositories",
                    params=params,
                    headers=_headers,
                )
                r.raise_for_status()
                items = r.json().get("items", [])
            except Exception as e:
                logging.warning("GitHub search failed for topic '%s': %s", topic, e)
                continue
            for it in items:
                stars = it.get("stargazers_count", 0)
                if stars == 0:
                    continue
                all_candidates.append(
                    {
                        "url": it["html_url"],
                        "title": it["full_name"],
                        "kind": "repo",
                        "description": it.get("description") or "",
                        "topics": it.get("topics") or [],
                        "discovery_source": "github",
                        "evidence_url": it["html_url"],
                        "github_stars": stars,
                        "created_at": it.get("created_at"),
                        "owner": it["owner"]["login"],
                        "repo": it["name"],
                    }
                )
    seen = set()
    unique = []
    for c in all_candidates:
        if c["url"] not in seen:
            seen.add(c["url"])
            unique.append(c)
    return unique[:max_results]


async def fetch_breakout_candidates(db) -> list[dict]:
    """Find repos that pass the breakout prediction gate.

    1. Store today's snapshots via track_daily_snapshots.
    2. Query the signals time-series for repos snapshotted this week with
       >=7 days of history, in batch queries.
    3. Score every repo in the pool, then scale the publish threshold to the
       pool's 80th percentile (``publish_score_threshold``).
    4. Apply the publishing gate (with cross-agent cooldown) against that
       threshold, keep only hidden repos (at most ``HIDDEN_GEM_MAX_STARS``,
       never published before by any agent) and return them strongest first.
    """
    await track_daily_snapshots(db)

    histories, post_counts = await load_active_star_histories(db, _MIN_HISTORY_DAYS)

    # First pass: score every repo in the pool so the publish threshold can
    # scale to today's distribution instead of a hardcoded cutoff that only
    # already-trending repos could clear.
    scored: list[dict] = []
    for doc in histories:
        project_url = doc["_id"]
        history = doc["history"]
        prior_count = post_counts.get(project_url, 0)
        score = compute_momentum_score(history, prior_post_count=prior_count)
        velocity = _velocity(history, 7)
        acceleration = _acceleration(history)
        stars = history[-1].get("github_stars", 0)
        forks = history[-1].get("github_forks", 0)
        fork_star_ratio = _engagement_depth(history)

        if not passes_fake_star_filter(stars, forks):
            continue

        scored.append(
            {
                "project_url": project_url,
                "score": score,
                "velocity": velocity,
                "acceleration": acceleration,
                "stars": stars,
                "forks": forks,
                "fork_star_ratio": fork_star_ratio,
                "is_monotonic": _is_monotonic_growth(history),
            }
        )

    threshold = publish_score_threshold([row["score"] for row in scored])

    # Second pass: behavioral gates + cross-agent cooldown, against the
    # pool-scaled threshold.
    results: list[dict] = []
    for row in scored:
        project_url = row["project_url"]
        if row["stars"] > HIDDEN_GEM_MAX_STARS or post_counts.get(project_url, 0):
            continue
        last_pub_days = await get_last_published_days(db, project_url)
        if not should_publish_hidden_gem(
            row["score"],
            row["velocity"],
            row["acceleration"],
            row["fork_star_ratio"],
            last_pub_days,
            row["is_monotonic"],
            score_threshold=threshold,
        ):
            continue

        # Post-gate engagement weighting: HN attention on the same repo
        # raises the published Momentum Score (never the gate decision, so
        # the pool-scaled threshold stays GitHub-native).
        published_score = row["score"]
        engagement = await fetch_hn_engagement(project_url)
        if engagement is not None:
            published_score = min(
                100, published_score + engagement_boost(
                    engagement["points"], engagement["comments"]
                )
            )

        candidate = {
            "url": project_url,
            "title": project_url.rsplit("/", 1)[-1],
            "kind": "repo",
            "description": "",
            "topics": ["ai", "hidden-gem"],
            "discovery_source": "breakout",
            "evidence_url": project_url,
            "github_stars": row["stars"],
            "github_forks": row["forks"],
            "momentumScore": published_score,
            "velocity": row["velocity"],
            "acceleration": row["acceleration"],
        }
        if engagement is not None:
            candidate["hn_points"] = engagement["points"]
            candidate["hn_comments"] = engagement["comments"]
            candidate["hn_story_url"] = engagement["story_url"]
            candidate["hn_top_comment"] = engagement["top_comment"]
        results.append(candidate)
    return results


async def keep_hidden_show_hn(
    db,
    candidates: list[dict],
    limit: int = HIDDEN_GEMS_MAX_PER_RUN,
    client: httpx.AsyncClient | None = None,
) -> list[dict]:
    """Up to ``limit`` Show HN launches that obey the gem rules.

    Never posted, at most 2,000 stars and not marked as sexual content.

    A GitHub repo whose stars cannot be read (rate limit, outage) is dropped:
    the star ceiling must hold, not be assumed.
    """
    owns_client = client is None
    if client is None:
        client = httpx.AsyncClient(timeout=30)
    kept = []
    try:
        for candidate in candidates:
            if len(kept) >= limit:
                break
            url = candidate["url"]
            if await get_last_published_days(db, url) < NEVER_POSTED_DAYS:
                continue
            slug = repo_slug(url)
            if slug:
                try:
                    r = await client.get(f"https://api.github.com/repos/{slug}", headers=_headers)
                    data = r.json() if r.status_code == 200 else {}
                    stars = data.get("stargazers_count")
                except (httpx.HTTPError, ValueError):
                    stars = None
                if stars is None:
                    logging.warning("Show HN %s skipped: GitHub star count unavailable", url)
                    continue
                if stars > HIDDEN_GEM_MAX_STARS:
                    continue
                if marked_sexual(
                    data.get("name"), data.get("description"), data.get("topics")
                ):
                    logging.warning("Show HN %s skipped: sexual content", url)
                    continue
            kept.append(candidate)
    finally:
        if owns_client:
            await client.aclose()
    return kept


async def keep_safe_breakouts(
    candidates: list[dict], client: httpx.AsyncClient | None = None
) -> list[dict]:
    """The candidates, less any breakout GitHub marks as sexual content.

    A repo tracked before the rule, or marked since, is still in the pool. One
    that GitHub cannot describe is dropped, as an unreadable Show HN repo is.
    """
    owns_client = client is None
    if client is None:
        client = httpx.AsyncClient(timeout=30, follow_redirects=True)
    kept = []
    try:
        for candidate in candidates:
            url = candidate["url"]
            slug = repo_slug(url)
            if candidate.get("discovery_source") != "breakout" or not slug:
                kept.append(candidate)
                continue
            try:
                r = await client.get(
                    f"https://api.github.com/repos/{slug}", headers=_headers
                )
                data = r.json() if r.status_code == 200 else None
            except (httpx.HTTPError, ValueError):
                data = None
            if data is None:
                logging.warning("Breakout %s skipped: GitHub profile unavailable", url)
            elif marked_sexual(
                data.get("name"), data.get("description"), data.get("topics")
            ):
                logging.warning("Breakout %s skipped: sexual content", url)
            else:
                kept.append(candidate)
    finally:
        if owns_client:
            await client.aclose()
    return kept


def select_hidden_gems(
    breakout: list[dict], hn: list[dict], limit: int = HIDDEN_GEMS_MAX_PER_RUN
) -> list[dict]:
    """At most ``limit`` gems a run: the strongest breakouts plus fresh Show HN launches.

    Show HN takes up to two slots; either side fills the other's unused slots.
    Breakouts are ranked here by momentum; Show HN arrives strongest first.
    """
    breakout = sorted(breakout, key=lambda c: c.get("momentumScore", 0), reverse=True)
    hn_slots = min(_SHOW_HN_SHARE, len(hn))
    picked = breakout[: limit - hn_slots]
    return picked + hn[: limit - len(picked)]


async def fetch_hidden_gems(max_results: int = 8) -> list[dict]:
    """Combine HN + low-star GitHub to find hidden gems before they blow up.

    Kept for backward compatibility — prefer fetch_breakout_candidates.
    """
    hn = await fetch_hn_candidates(max_results=10)
    gh = await fetch_low_star_github_candidates(max_results=15)
    return (hn + gh)[:max_results]
