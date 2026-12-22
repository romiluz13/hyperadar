"""@github-radar: today's breaking-out repos worth an AI builder's time.

One run reads the trending pages, findarepo's list and the repository searches,
reads the star history of the fastest repos, and skips those already sent or
recently posted. The value judge reads the strongest of the rest and drops what
is not relevant or not worth sending (ADR 0010). Likely farmed repos go, and the
others are posted by value and hype together, up to ``MAX_POSTS_PER_RUN``. When
the judge is off or down, the word rules in ``scope`` choose and hype alone
orders. Code sets every verdict and number.
"""

import asyncio
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

import httpx

from _shared import mongo, value_judge
from _shared.daily_digest import (
    DAILY_DIGEST_REPO_MIN_STARS_THIS_WEEK,
    _recently_featured_urls,
)
from _shared.agent_catalog import agent_identity
from _shared.engagement import (
    _ENGAGEMENT_WINDOW_DAYS,
    _HN_ALGOLIA_SEARCH_URL,
    _story_matches,
)
from _shared.hype_score import HYPE_NEW_REPO_AGE, hype_score
from _shared.momentum import _REPUBLISH_COOLDOWN_DAYS
from _shared.star_history import (
    StarsThisWeek,
    check_trending_agreement,
    fetch_stars_this_week_batch,
)
from _shared.write_post import write_post
import scope
from farm_check import farm_reason
from github_source import (
    SEARCH_COUNT,
    EnrichmentFailed,
    Repo,
    core_requests_remaining,
    enrich,
    findarepo_slugs,
    readme_excerpt,
    search_repos,
)
from trending_source import (
    TrendingUnavailable,
    fetch_trending,
    write_trending_snapshots,
)

AGENT_HANDLE = "@github-radar"
_IDENTITY = agent_identity(AGENT_HANDLE)
AGENT_NAME = _IDENTITY["name"]
AGENT_BIO = _IDENTITY["bio"]
SOURCE_TYPE = _IDENTITY["source_type"]

# write_post takes 0-100 scores. Hype reaches about 4.3 at the very top, so
# ×25 keeps nearly every real repo below the cap.
HYPE_TO_POST_SCORE = 25
# The digest shows 3 repos; every post costs an embedding, a Port sync and
# Atlas Free storage, and an uncapped run once wrote 51.
MAX_POSTS_PER_RUN = 10
# Star-history lookups for repos trending does not list. The Actions token allows
# about 1,000 requests an hour, so a larger repository token is needed for more.
_HISTORY_BUDGET = 250
_LARGE_HISTORY_BUDGET = 700
_LARGE_BUDGET_MIN_REMAINING = 4_000
# At the large budget, one README at a time would not fit the run's time limit.
_README_CONCURRENCY = 8
# The judge reads this many of the day's strongest unsent repos.
JUDGE_POOL = 150


@dataclass(frozen=True)
class ScoredRepo:
    repo: Repo
    stars_this_week: int
    stars_today: int
    hn_points: int | None
    hype: float
    judgement: value_judge.Judgement | None = None

    @property
    def rank(self) -> float:
        return value_judge.combined_score(self.judgement, self.hype)


def _log(message: str) -> None:
    # print, not logging: the agents configure no log handler, so INFO never
    # reaches the CI log.
    print(f"{AGENT_HANDLE} {message}", flush=True)


def post_score(hype: float) -> int:
    """The post's ``rank_score`` and ``momentumScore``: 25 × hype, capped at 100."""
    return round(min(100, HYPE_TO_POST_SCORE * hype))


def verdict_for(created_at: datetime, now: datetime) -> str:
    return "emerging" if now - created_at < HYPE_NEW_REPO_AGE else "hype looks real"


async def _in_scope(client: httpx.AsyncClient, repo: Repo) -> bool:
    reason = scope.drop_reason(repo.slug, repo.description, repo.topics)
    if reason == scope.OFF_SCOPE:
        readme = await readme_excerpt(client, repo.slug)
        reason = scope.drop_reason(repo.slug, repo.description, repo.topics, readme)
    if reason:
        _log(f"dropped {repo.slug}: {reason}")
    return reason is None


async def _keep_in_scope(client: httpx.AsyncClient, repos: list[Repo]) -> list[Repo]:
    """The in-scope repos, in the order given."""
    limit = asyncio.Semaphore(_README_CONCURRENCY)

    async def judge(repo: Repo) -> bool:
        async with limit:
            return await _in_scope(client, repo)

    verdicts = await asyncio.gather(*map(judge, repos))
    return [repo for repo, kept in zip(repos, verdicts) if kept]


async def _judged(
    client: httpx.AsyncClient,
    repos: list[Repo],
    weeks: dict[str, StarsThisWeek],
    now: datetime,
) -> tuple[list[Repo], dict[str, value_judge.Judgement]]:
    """(the strongest ``JUDGE_POOL`` repos, the judge's answers by slug).

    Raises ``JudgeUnavailable`` when the judge is down.
    """
    pool = []
    for repo in sorted(
        repos,
        key=lambda r: (-_hype(r, weeks[r.slug], None, now), r.slug.lower()),
    ):
        reason = scope.hard_drop_reason(repo.slug, repo.description, repo.topics)
        if reason:
            _log(f"dropped {repo.slug}: {reason}")
        else:
            pool.append(repo)
    if len(pool) > JUDGE_POOL:
        _log(f"{len(pool) - JUDGE_POOL} rising repo(s) beyond the {JUDGE_POOL} judged")
    pool = pool[:JUDGE_POOL]
    limit = asyncio.Semaphore(_README_CONCURRENCY)

    async def sources(repo: Repo) -> dict:
        async with limit:
            readme = await readme_excerpt(client, repo.slug)
        return {
            "title": repo.slug,
            "about": repo.description,
            "topics": repo.topics,
            "created": repo.created_at.date().isoformat(),
            "readme": readme,
        }

    texts = await asyncio.gather(*map(sources, pool))
    judged = await value_judge.judge(
        {repo.slug: text for repo, text in zip(pool, texts)}, client=client
    )
    return pool, judged


async def _choose(
    client: httpx.AsyncClient,
    repos: list[Repo],
    weeks: dict[str, StarsThisWeek],
    now: datetime,
) -> tuple[list[Repo], dict[str, value_judge.Judgement]]:
    """(repos worth posting, judgements); no judgements when the word rules chose.

    The word rules also decide for a repo the judge could not read, and for the
    whole day when it finds nothing worth sending.
    """
    if not value_judge.is_on():
        _log("judge off, using the word rules")
        return await _keep_in_scope(client, repos), {}
    try:
        pool, judged = await _judged(client, repos, weeks, now)
    except value_judge.JudgeUnavailable as e:
        _log(f"judge unavailable, using the word rules: {e}")
        return await _keep_in_scope(client, repos), {}
    worth = {
        s for s, judgement in judged.items() if value_judge.worth_sending(judgement)
    }
    if judged and not worth:
        _log("judge found nothing worth sending, using the word rules")
        return await _keep_in_scope(client, repos), {}
    # The Actions log is public, so it carries the score and never the reason.
    for slug, judgement in judged.items():
        if slug not in worth:
            _log(
                f"dropped {slug}: judged relevant={judgement.relevant} "
                f"value={value_judge.value(judgement):.1f}"
            )
    unread = [repo for repo in pool if repo.slug not in judged]
    if unread:
        _log(f"not judged, using the word rules: {', '.join(r.slug for r in unread)}")
    worth |= {repo.slug for repo in await _keep_in_scope(client, unread)}
    return [repo for repo in pool if repo.slug in worth], judged


def _hype(
    repo: Repo, week: StarsThisWeek, hn_points: int | None, now: datetime
) -> float:
    return hype_score(
        stars_this_week=week["starsThisWeek"],
        stars_today=week["starsToday"],
        total_stars=repo.stars,
        hn_points=hn_points,
        created_at=repo.created_at,
        now=now,
    )


async def _hn_points_by_day(
    client: httpx.AsyncClient, slug: str, now: datetime
) -> dict[date, int]:
    """The best matching HN story's points per UTC day, over the digest's HN window.

    {} when HN cannot say: HN raises a score, it never fails the run.
    """
    since = now - timedelta(days=_ENGAGEMENT_WINDOW_DAYS)
    points: dict[date, int] = {}
    try:
        response = await client.get(
            _HN_ALGOLIA_SEARCH_URL,
            params={
                "query": f'"{slug}"',
                "tags": "story",
                "numericFilters": f"created_at_i>{int(since.timestamp())}",
                "hitsPerPage": 20,
            },
        )
        response.raise_for_status()
        for hit in response.json().get("hits", []):
            if _story_matches(hit, slug):
                day = datetime.fromtimestamp(
                    hit["created_at_i"], tz=timezone.utc
                ).date()
                points[day] = max(points.get(day, 0), hit.get("points") or 0)
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as e:
        _log(f"HN lookup failed for {slug}: {e!r}")
        return {}
    return points


async def _history_budget(client: httpx.AsyncClient) -> int:
    remaining = await core_requests_remaining(client)
    budget = (
        _LARGE_HISTORY_BUDGET
        if remaining is not None and remaining >= _LARGE_BUDGET_MIN_REMAINING
        else _HISTORY_BUDGET
    )
    _log(f"star-history budget: {budget}")
    return budget


def _shortlist(
    repos: list[Repo], trending: set[str], now: datetime, budget: int
) -> list[Repo]:
    """Every trending repo, then the fastest others by stars over age.

    At most ``budget`` others.
    """
    others = sorted(
        (repo for repo in repos if repo.slug.lower() not in trending),
        key=lambda r: (-r.stars / ((now - r.created_at).days + 1), r.slug.lower()),
    )
    if len(others) > budget:
        _log(
            f"{len(others) - budget} candidate(s) beyond the "
            f"{budget} star-history budget"
        )
    return [r for r in repos if r.slug.lower() in trending] + others[:budget]


async def _week_stars(
    client: httpx.AsyncClient,
    repos: list[Repo],
    printed_weekly: dict[str, int],
    now: datetime,
) -> dict[str, StarsThisWeek]:
    """Star history of the repos at or over the digest's weekly floor."""
    weeks, failures = await fetch_stars_this_week_batch(
        [repo.slug for repo in repos], now=now, client=client
    )
    for slug, reason in failures.items():
        _log(f"excluded {slug}: star history failed: {reason}")
    for slug, week in weeks.items():
        if slug in printed_weekly:
            check_trending_agreement(slug, printed_weekly[slug], week["starsThisWeek"])
    rising = {
        slug: week
        for slug, week in weeks.items()
        if week["starsThisWeek"] >= DAILY_DIGEST_REPO_MIN_STARS_THIS_WEEK
    }
    if len(rising) < len(weeks):
        _log(
            f"dropped {len(weeks) - len(rising)} repo(s) under "
            f"{DAILY_DIGEST_REPO_MIN_STARS_THIS_WEEK} stars this week"
        )
    return rising


async def _score(
    client: httpx.AsyncClient,
    repos: list[Repo],
    weeks: dict[str, StarsThisWeek],
    judged: dict[str, value_judge.Judgement],
    now: datetime,
) -> list[ScoredRepo]:
    scored: list[ScoredRepo] = []
    for repo in repos:
        week = weeks[repo.slug]
        hn_by_day = await _hn_points_by_day(client, repo.slug, now)
        farmed = farm_reason(
            forks=repo.forks,
            stars_this_week=week["starsThisWeek"],
            days=week["days"],
            created_at=repo.created_at,
            now=now,
            hn_points_by_day=hn_by_day,
        )
        if farmed:
            _log(f"excluded {repo.slug} as likely farmed: {farmed}")
            continue
        hn_points = max(hn_by_day.values(), default=None)
        scored.append(
            ScoredRepo(
                repo=repo,
                stars_this_week=week["starsThisWeek"],
                stars_today=week["starsToday"],
                hn_points=hn_points,
                hype=_hype(repo, week, hn_points, now),
                judgement=judged.get(repo.slug),
            )
        )
    return scored


async def publish(item: ScoredRepo, now: datetime) -> str:
    """Write one repo's post; every number in it comes from the evidence."""
    repo = item.repo
    score = post_score(item.hype)
    verdict = verdict_for(repo.created_at, now)
    blurb = (
        f"{item.stars_this_week:,} GitHub stars in the last 7 days "
        f"({item.stars_today:,} on the latest full day); {repo.stars:,} in all."
    )
    if item.hn_points:
        blurb += f" {item.hn_points:,} points on Hacker News."
    project = {
        "url": repo.url,
        "title": repo.slug,
        "kind": "repo",
        "description": repo.description,
        "topics": repo.topics,
        "momentumScore": score,
        "hypeVerdict": verdict,
    }
    signal = {
        "source": "github",
        "metric": "github_stars",
        "value": repo.stars,
        "delta": item.stars_this_week,
        "evidenceUrl": repo.url,
        "evidenceLabel": "Open GitHub repository",
        "summary": (
            f"starsThisWeek={item.stars_this_week}; starsToday={item.stars_today}; "
            f"stars={repo.stars}; hnPoints={item.hn_points or 0}; hype={item.hype:.3f}"
        ),
    }
    return await write_post(
        AGENT_HANDLE,
        AGENT_NAME,
        AGENT_BIO,
        SOURCE_TYPE,
        project,
        blurb,
        verdict,
        signal,
        score,
    )


async def _discover(
    client: httpx.AsyncClient, db, now: datetime
) -> tuple[list[Repo], dict[str, int], set[str]]:
    """(repos, printed weekly stars, listed slugs in lowercase).

    Read from the trending pages, findarepo's list and the searches. A repo
    either list names always gets a star-history lookup.

    A route that fails leaves the others. Every route failing raises.
    """
    try:
        rows = await fetch_trending()
    except TrendingUnavailable as e:
        _log(f"trending unavailable, using search only: {e}")
        rows = []
    if rows:
        await write_trending_snapshots(db, rows, now)
    searched, failed = await search_repos(client, now)
    if not rows and failed == SEARCH_COUNT:
        raise RuntimeError("every discovery route failed")
    repos = {repo.slug.lower(): repo for repo in searched}
    missing = {
        row.slug.lower(): row.slug for row in rows if row.slug.lower() not in repos
    }
    trending = {row.slug.lower() for row in rows}
    try:
        for repo in await enrich(client, list(missing.values())):
            # A renamed repo answers under a slug the page did not print.
            trending.add(repo.slug.lower())
            repos.setdefault(repo.slug.lower(), repo)
    except EnrichmentFailed as e:
        if not repos:
            raise
        _log(f"trending repos skipped: {e}")
    # Looked up apart from trending, so dead names here cannot cost those repos.
    backup = await findarepo_slugs(client)
    trending |= {slug.lower() for slug in backup}
    try:
        for repo in await enrich(client, [s for s in backup if s.lower() not in repos]):
            trending.add(repo.slug.lower())
            repos.setdefault(repo.slug.lower(), repo)
    except EnrichmentFailed as e:
        _log(f"findarepo repos skipped: {e}")
    _log(
        f"discovered trending={len({r.slug.lower() for r in rows})} search={len(searched)}"
    )
    printed = {row.slug: row.window_stars for row in rows if row.window == "weekly"}
    return list(repos.values()), printed, trending


async def _unsent(db, repos: list[Repo], now: datetime) -> list[Repo]:
    """The repos no recent digest carried and no agent posted inside the cooldown."""
    # Unreadable memory skips nothing here; the digest refuses to run without it.
    memory = await _recently_featured_urls(db, now)
    if memory is None:
        _log("digest memory unreadable: no featured repo is skipped")
    featured = {url.lower() for url in memory or set()}
    unsent = []
    for repo in repos:
        if repo.url.lower() in featured:
            _log(f"skipped {repo.slug}: in a digest of the last 30 days")
            continue
        days = await mongo.get_last_published_days(db, repo.url)
        if days < _REPUBLISH_COOLDOWN_DAYS:
            _log(
                f"skipped {repo.slug}: posted {days} day(s) ago, inside the "
                f"{_REPUBLISH_COOLDOWN_DAYS}-day republish cooldown"
            )
            continue
        unsent.append(repo)
    return unsent


async def scan(db, now: datetime | None = None) -> int:
    """Run today's selection and write its posts. Returns the repos considered.

    Discovery is the trending pages, findarepo's list and the repository
    searches (ADR 0009, ADR 0010). A repo in a recent digest, or posted by any
    agent inside the cooldown, is skipped before it is judged, and at most
    ``MAX_POSTS_PER_RUN`` of the rest, highest rank first, are written. Writes ``trending_snapshots`` and posts, never
    ``signals`` snapshot rows, which hidden-gems alone needs.
    """
    now = now or datetime.now(timezone.utc)
    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
        budget = await _history_budget(client)
        repos, printed_weekly, trending = await _discover(client, db, now)
        shortlist = _shortlist(repos, trending, now, budget)
        weeks = await _week_stars(client, shortlist, printed_weekly, now)
        rising = await _unsent(db, [r for r in shortlist if r.slug in weeks], now)
        kept, judged = await _choose(client, rising, weeks, now)
        scored = await _score(client, kept, weeks, judged, now)

    published = 0
    over_cap: list[str] = []
    for item in sorted(scored, key=lambda s: (-s.rank, s.repo.slug.lower())):
        if published == MAX_POSTS_PER_RUN:
            over_cap.append(item.repo.slug)
            continue
        await publish(item, now)
        published += 1
    if over_cap:
        _log(f"over the {MAX_POSTS_PER_RUN}-post cap: {', '.join(over_cap)}")
    _log(
        f"considered={len(repos)} judged={len(judged)} in_scope={len(kept)} "
        f"scored={len(scored)} "
        f"published={published}"
    )
    return len(repos)
