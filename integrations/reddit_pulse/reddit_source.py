"""Reddit source — each subreddit's top posts of the past day, free through Monid.

Monid's ``sft /free/reddit/subreddit-posts`` endpoint ($0 per call; 50 an hour
and 200 a day for the workspace) answers with each post's title, text, score,
comment count and creation time. Reddit answers 403 to the feed address the
earlier free-fetch route read; see ADR 0006.

Each candidate keeps the post's self-text as ``body_text`` (the endpoint cuts it
at 1,000 characters), which the agent stores as ``project.bodyText`` for the
daily digest's Reddit gate. The endpoint does not say where a link post points,
so ``content_href`` is empty.

Requires: ``MONID_API_KEY`` (a Monid API key; the free endpoint bills $0).
"""

import asyncio
import logging
import os
import re
from datetime import datetime, timezone

import httpx

from _shared.heat import (
    REDDIT_MIN_BODY_CHARS,
    REDDIT_MIN_COMMENTS,
    REDDIT_MIN_UPVOTES,
    compute_heat_score,
    should_publish_heat,
)
from _shared.mongo import _get_db

# Target subreddits for AI developer discourse.
# Launch communities post a repo with 3-5 upvotes, so a 10-upvote floor hides the
# very posts that corroborate @github-radar. They are kept down to 1 upvote as
# snapshot rows only: the publish gate (heat.py) still wants 20 upvotes, and
# posts under DEFAULT_NOISE_FLOOR stay out of the heat baseline.
LAUNCH_SUBREDDITS = ("OpenSourceAI", "mcp", "ollama")
DEFAULT_NOISE_FLOOR = 10
LAUNCH_NOISE_FLOOR = 1
SUBREDDITS = [
    "LocalLLaMA",
    "LLMDevs",
    "AI_Agents",
    "ClaudeAI",
    "ChatGPTCoding",
    "artificial",
    "ExperiencedDevs",
    "softwarearchitecture",
    "devops",
    "mongodb",
    "LangChain",
    "Rag",
    "SaaS",
    "startups",
    "singularity",
    "MachineLearning",
    *LAUNCH_SUBREDDITS,
]
MONID_API_URL = "https://api.monid.ai"
MONID_PROVIDER = "sft"
MONID_ENDPOINT = "/free/reddit/subreddit-posts"
POSTS_PER_SUBREDDIT = 25  # the endpoint's maximum
MONID_CONCURRENCY = 5
MONID_HTTP_TIMEOUT_SECONDS = 60  # a call typically takes 5 s
FETCH_RETRIES = 1  # two passes over 19 feeds stay under 50 calls an hour
FETCH_RETRY_DELAY_SECONDS = 5
MONID_RUN_DEADLINE_SECONDS = 60
MONID_POLL_INTERVAL_SECONDS = 3
COOLDOWN_DAYS = 7
REDDIT_BODY_MAX_CHARS = 1000
_PERMALINK = re.compile(r"/r/([^/]+)/comments/([^/]+)")


def _noise_floor(subreddit: str) -> int:
    if subreddit.lower() in {name.lower() for name in LAUNCH_SUBREDDITS}:
        return LAUNCH_NOISE_FLOOR
    return DEFAULT_NOISE_FLOOR


def _meets_digest_bar(post: dict) -> bool:
    return (
        post["num_upvotes"] >= REDDIT_MIN_UPVOTES
        and post["num_comments"] >= REDDIT_MIN_COMMENTS
    )


def _visibility_from_upvotes(upvotes: int, comments: int) -> float:
    """Map upvotes + comments to a 0-100 visibility score.

    Upvotes dominate; comments add discourse signal. Capped at 100.
    """
    score = min(upvotes / 10, 80) + min(comments / 5, 20)
    return round(max(score, 20), 1)


def _normalize_reddit_url(url: str) -> str:
    """Normalize a Reddit URL for dedup/cooldown matching.

    Strips query params and trailing slashes so that:
    - https://www.reddit.com/r/LocalLLaMA/comments/abc/
    - https://www.reddit.com/r/LocalLLaMA/comments/abc/?utm_source=share
    - https://www.reddit.com/r/LocalLLaMA/comments/abc
    all match the same post.
    """
    # Strip query params
    if "?" in url:
        url = url.split("?")[0]
    # Strip trailing slash
    url = url.rstrip("/")
    return url


def _post_age_hours(post: dict) -> float:
    """Hours since the Reddit post was created. Falls back to 1 if unknown.

    A post without a creation time scores velocity as upvotes/1 = upvotes, so
    the ranking degrades to sort-by-upvotes rather than failing.
    """
    for key in ("created_utc", "created_at"):
        raw = post.get(key)
        if raw is None:
            continue
        try:
            if isinstance(raw, (int, float)):
                created = datetime.fromtimestamp(raw, tz=timezone.utc)
            else:
                created = datetime.fromisoformat(str(raw))
                if created.tzinfo is None:
                    created = created.replace(tzinfo=timezone.utc)
        except (ValueError, OSError, OverflowError):
            continue
        return max(1.0, (datetime.now(timezone.utc) - created).total_seconds() / 3600)
    return 1.0


async def _last_posted_days(db, project_url: str) -> int:
    """Days since the most recent post for this project URL. 999 if never posted."""
    normalized = _normalize_reddit_url(project_url)
    post = await db.posts.find_one(
        {"project.url": normalized},
        {"postedAt": 1},
        sort=[("postedAt", -1)],
    )
    if not post or not post.get("postedAt"):
        return 999
    posted = post["postedAt"]
    if posted.tzinfo is None:
        posted = posted.replace(tzinfo=timezone.utc)
    delta = datetime.now(timezone.utc) - posted
    return max(0, delta.days)


async def _save_reddit_snapshot(
    db,
    url: str,
    upvotes: int,
    comments: int,
    title: str = "",
    description: str = "",
    subreddit: str = "",
) -> None:
    """Save a per-run engagement snapshot for delta-based discovery.

    The snapshot doubles as the cross-source corroboration corpus: title +
    description let the @github-radar gate match repos mentioned in threads
    (including threads that never became posts), so the text fields are part
    of the contract, not decoration.
    """
    await db.reddit_post_snapshots.insert_one(
        {
            "url": _normalize_reddit_url(url),
            "upvotes": upvotes,
            "comments": comments,
            "title": title[:200],
            "description": description[:500],
            "subreddit": subreddit,
            "capturedAt": datetime.now(timezone.utc),
        }
    )


async def _last_reddit_snapshot(db, url: str) -> dict | None:
    """Get the most recent per-run snapshot for a URL."""
    return await db.reddit_post_snapshots.find_one(
        {"url": _normalize_reddit_url(url)},
        sort=[("capturedAt", -1)],
    )


def parse_posts(items: list[dict]) -> list[dict]:
    """Candidate dicts from one subreddit's ``posts`` list.

    Posts with no title or thread address cannot be cited and are dropped. An
    empty list is a quiet subreddit. Raises ValueError when there are posts but
    none can be read (renamed fields): that is a broken source.
    """
    results = {}
    readable = 0
    for item in items:
        try:
            title = item["title"].strip()
            identity = _PERMALINK.search(item["url"])
            upvotes = int(item["likes"])
            comments = int(item["comments"] or 0)
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        if not title or not identity:
            continue
        readable += 1
        subreddit = identity[1]
        if upvotes < _noise_floor(subreddit):
            continue
        # Same canonical form as every earlier post and snapshot (no slug), so
        # cooldown and upvote-delta lookups keep matching history.
        url = f"https://www.reddit.com/r/{subreddit}/comments/{identity[2]}"
        body = (item.get("text") or "").strip()
        age_hours = _post_age_hours({"created_at": item.get("postedAt")})
        results[url] = {
            "url": url,
            "title": title[:200],
            "kind": "thread",
            "description": f"{title} {body}".strip()[:500],
            "body_text": body[:REDDIT_BODY_MAX_CHARS],
            "content_href": "",
            "topics": ["reddit", "ai", subreddit],
            "subreddit": subreddit,
            "num_upvotes": upvotes,
            "num_comments": comments,
            "age_hours": age_hours,
            "serp_rank": 1,  # back-compat: no longer SERP, keep field
            "visibility_score": _visibility_from_upvotes(upvotes, comments),
            "engagement_velocity": round(upvotes / max(age_hours, 1), 2),
            "evidence_url": url,
        }
    if items and not readable:
        raise ValueError("no readable posts in the reply")
    return list(results.values())


class _MonidRefused(RuntimeError):
    """Monid turned the call down (balance, rate limit, outage): do not retry."""


def _run_record(response: httpx.Response) -> dict:
    """The run in a Monid reply.

    A provider's own error arrives with the provider's HTTP status and the run's
    record; a reply with no record is Monid refusing the call.
    """
    try:
        run = response.json()
    except ValueError:
        run = None
    if not isinstance(run, dict) or not (
        response.status_code in (200, 202) or "providerResponse" in run
    ):
        raise _MonidRefused(
            f"Monid run refused: HTTP {response.status_code} {response.text[:200]}"
        )
    return run


async def _monid_subreddit_posts(client: httpx.AsyncClient, subreddit: str) -> list[dict]:
    """One subreddit's top posts of the past day, as the endpoint returns them.

    Sync providers answer the POST; async ones answer 202 with a run id to
    poll (monid.ai/docs/api/run).
    """
    headers = {"Authorization": f"Bearer {os.environ['MONID_API_KEY']}"}
    response = await client.post(
        f"{MONID_API_URL}/v1/run",
        headers=headers,
        json={
            "provider": MONID_PROVIDER,
            "endpoint": MONID_ENDPOINT,
            "input": {
                "subreddit": subreddit,
                "sort": "top",
                "postedWithin": "yesterday",
                "limit": POSTS_PER_SUBREDDIT,
            },
        },
    )
    run = _run_record(response)
    if run.get("status") != "COMPLETED" and not run.get("runId"):
        raise RuntimeError(f"Monid run {run.get('status')} without a run id")
    while run.get("status") in ("READY", "RUNNING", "STOPPING"):
        await asyncio.sleep(MONID_POLL_INTERVAL_SECONDS)
        poll = await client.get(f"{MONID_API_URL}/v1/runs/{run['runId']}", headers=headers)
        run = _run_record(poll)
    provider_status = (run.get("providerResponse") or {}).get("httpStatus") or 200
    # "Nothing was found": a subreddit with no post in the past day.
    if run.get("status") == "COMPLETED" and provider_status == 404:
        return []
    if run.get("status") != "COMPLETED" or provider_status >= 400:
        error = _MonidRefused if provider_status in (402, 429) else RuntimeError
        raise error(
            f"Monid run {run.get('runId')} ended {run.get('status')} "
            f"(provider HTTP {provider_status}): {run.get('reason') or ''}".strip()
        )
    posts = (run.get("output") or {}).get("posts")
    if not isinstance(posts, list):
        raise RuntimeError(f"Monid run {run.get('runId')} returned no post list")
    return posts


# Why the last fetch was degraded; main.py fails the run on it after publishing.
source_alerts: list[str] = []


async def _fetch_all_subreddits(
    client: httpx.AsyncClient,
) -> tuple[list[dict], list[str], set[str]]:
    """Parsed posts, one failure message per failed subreddit, and the subreddits read.

    A subreddit whose run failed gets ``FETCH_RETRIES`` more passes. A call
    Monid refuses outright (402, 429, outage) is not retried: the allowance or
    the service is gone.
    """
    posts: list[dict] = []
    failures: dict[str, str] = {}
    read: set[str] = set()
    returned = 0
    limit = asyncio.Semaphore(MONID_CONCURRENCY)
    pending = list(SUBREDDITS)

    async def fetch(name: str, retry: list[str]) -> None:
        nonlocal returned
        try:
            async with limit:
                items = await asyncio.wait_for(
                    _monid_subreddit_posts(client, name), MONID_RUN_DEADLINE_SECONDS
                )
            posts.extend(parse_posts(items))
        except _MonidRefused as error:
            failures[name] = f"r/{name}: {error}"
            return
        except asyncio.TimeoutError:
            failures[name] = f"r/{name}: timed out"
            retry.append(name)
            return
        # Any other shape of bad reply fails this subreddit only.
        except Exception as error:
            failures[name] = f"r/{name}: {str(error) or type(error).__name__}"
            retry.append(name)
            return
        if not items:
            print(f"@reddit-pulse source: r/{name} had no post in the past day", flush=True)
        returned += len(items)
        failures.pop(name, None)
        read.add(name)

    for attempt in range(1 + FETCH_RETRIES):
        if attempt:
            await asyncio.sleep(FETCH_RETRY_DELAY_SECONDS)
        retry: list[str] = []
        await asyncio.gather(*(fetch(name, retry) for name in pending))
        pending = retry
        if not pending:
            break
    # One quiet subreddit is normal; every one of them empty is a broken source.
    if read and not returned:
        failures.update({name: f"r/{name}: no posts" for name in read})
        read.clear()
    return posts, list(failures.values()), read


async def fetch_reddit_candidates(
    max_results: int = 10, db=None, client: httpx.AsyncClient | None = None
) -> list[dict]:
    """Discover trending Reddit AI posts from each subreddit's past day.

    One free Monid call per subreddit (200 a day). Skips Reddit threads that were posted
    (published as HypeRadar posts) in the last ``COOLDOWN_DAYS`` days. When
    *db* is not provided, connects via ``_get_db()``.
    """
    if not os.environ.get("MONID_API_KEY", "").strip():
        raise RuntimeError("MONID_API_KEY not set — required for the Reddit source")

    if db is None:
        db = _get_db()

    owns_client = client is None
    if client is None:
        client = httpx.AsyncClient(timeout=MONID_HTTP_TIMEOUT_SECONDS)
    try:
        all_posts, failures, read = await _fetch_all_subreddits(client)
    finally:
        if owns_client:
            await client.aclose()
    for failure in failures:
        logging.warning("reddit_source fetch failed: %s", failure)

    # Over half the subreddits failing (an exhausted allowance, changed
    # fields, a source losing its reach) is not a quiet day: the run ends as a
    # failure so the refresh alert fires, after the posts that were read go out.
    source_alerts.clear()
    failed = len(SUBREDDITS) - len(read)
    if failed * 2 > len(SUBREDDITS):
        alert = (
            f"Reddit source down: {failed} of {len(SUBREDDITS)} subreddit fetches "
            f"failed; last error: {failures[-1] if failures else 'Monid returned no posts'}"
        )
        if not read:
            raise RuntimeError(alert)
        source_alerts.append(alert)

    # Deduplicate by URL
    seen = set()
    unique = []
    for c in all_posts:
        if c["url"] not in seen:
            seen.add(c["url"])
            unique.append(c)

    # Delta-based discovery: compute the upvote delta since the last run's
    # snapshot. Items that gained the most since last run surface higher — this
    # is what makes day-to-day results actually change. Save the current
    # snapshot for the next run's delta.
    for c in unique:
        prior = await _last_reddit_snapshot(db, c["url"])
        prior_upvotes = prior.get("upvotes", 0) if prior else 0
        c["upvotes_delta"] = max(0, c["num_upvotes"] - prior_upvotes)
        await _save_reddit_snapshot(
            db,
            c["url"],
            c["num_upvotes"],
            c["num_comments"],
            title=c["title"],
            description=c["description"],
            subreddit=c.get("subreddit", ""),
        )

    # Heat and the publish gate see only posts that cleared the default floor:
    # snapshot-only launch posts would drag their subreddit's baseline down.
    unique = [c for c in unique if c["num_upvotes"] >= DEFAULT_NOISE_FLOOR]
    attach_reddit_heat(unique)

    # Publish gate: cooldown + threshold + noise floor + outperform.
    # Replaces the old simple cooldown check with the full gate.
    gated: list[dict] = []
    for c in unique:
        heat_result = {
            "heat_score": c["heat_score"],
            "outperform_ratio": c["outperform_ratio"],
            "baseline_confidence": c["baseline_confidence"],
        }
        item = {
            "upvotes": c["num_upvotes"],
            "comments": c["num_comments"],
            "age_hours": c["age_hours"],
        }
        last_days = await _last_posted_days(db, c["url"])
        # The list is already the day's top posts, so the outperform rule would
        # keep little beyond each subreddit's leader.
        if last_days >= COOLDOWN_DAYS and (
            _meets_digest_bar(c)
            or should_publish_heat("reddit", heat_result, item, last_days)
        ):
            gated.append(c)

    # Threads the digest can use come first, then heat, then the upvote delta.
    gated.sort(
        key=lambda c: (
            _meets_digest_bar(c) and len(c["body_text"]) >= REDDIT_MIN_BODY_CHARS,
            _meets_digest_bar(c),
            c["heat_score"],
            c.get("upvotes_delta", 0),
        ),
        reverse=True,
    )
    print(
        f"@reddit-pulse source: candidates_returned={len(unique)} "
        f"gate_passed={len(gated)}",
        flush=True,
    )
    return gated[:max_results]


def attach_reddit_heat(candidates: list[dict]) -> list[dict]:
    """Attach a shared heat_score to each candidate (beside existing fields).

    Expand phase: adds ``heat_score``, ``outperform_ratio``, and
    ``baseline_confidence`` without removing the existing visibility_score /
    engagement_velocity fields. The baseline for each post is the other recent
    posts from the same subreddit (their ``num_upvotes`` + age), passed to the
    shared scorer. The scored post is excluded from its own baseline.
    """
    if not candidates:
        return candidates
    by_subreddit: dict[str, list[dict]] = {}
    for c in candidates:
        by_subreddit.setdefault(c.get("subreddit", ""), []).append(c)
    for c in candidates:
        subreddit = c.get("subreddit", "")
        baseline = [
            {
                "upvotes": other.get("num_upvotes", 0),
                "age_hours": other.get("age_hours", 0.0),
            }
            for other in by_subreddit.get(subreddit, [])
            if other is not c
        ]
        item = {
            "upvotes": c.get("num_upvotes", 0),
            "comments": c.get("num_comments", 0),
            "age_hours": c.get("age_hours", 0.0),
        }
        result = compute_heat_score("reddit", item, baseline, prior_posts=0)
        c["heat_score"] = result["heat_score"]
        c["outperform_ratio"] = result["outperform_ratio"]
        c["baseline_confidence"] = result["baseline_confidence"]
    return candidates
