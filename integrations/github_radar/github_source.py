"""GitHub's REST API for @github-radar: repo enrichment, README excerpts and the
repository searches that run beside the trending pages (ADR 0009).
"""

import asyncio
import base64
import binascii
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta

import httpx

from _shared.engagement import is_repo_segment

_token = os.environ.get("GITHUB_TOKEN", "")
_headers = (
    {"Authorization": f"token {_token}", "Accept": "application/vnd.github+json"}
    if _token
    else {}
)

_RETRY_MAX_ATTEMPTS = 3
_README_EXCERPT_CHARS = 2_000
_SEARCH_URL = "https://api.github.com/search/repositories"
_RATE_LIMIT_URL = "https://api.github.com/rate_limit"
SEARCH_TOPICS = ("ai", "llm", "agent")
TOPIC_SEARCH_MAX_AGE = timedelta(days=90)
SEARCH_MIN_STARS = 100
_PER_TOPIC_QUERY = 30
# The launch search names no topic, so an untagged launch is still found.
FRESH_LAUNCH_AGE = timedelta(days=14)
_FRESH_PER_QUERY = 100
# Creation age in days, any topic. 14 meets the launch search, which is strict.
_AGE_WINDOWS = ((14, 30), (31, 60), (61, 90), (91, 180), (181, 365))
SEARCH_COUNT = 1 + len(SEARCH_TOPICS) + len(_AGE_WINDOWS)
_RETRY_AFTER_MAX_SECONDS = 30
# findarepo's published daily list. Only the names are used: every number is
# measured here.
_FINDAREPO_URL = "https://findarepo.com/data/trending.json"
_FINDAREPO_MAX = 100


class EnrichmentFailed(RuntimeError):
    """More than half of a run's repo lookups failed."""


@dataclass(frozen=True)
class Repo:
    slug: str
    url: str
    description: str
    topics: list[str]
    stars: int
    forks: int
    created_at: datetime


def _repo(data: dict) -> Repo:
    """A repo from a ``/repos/{o}/{r}`` answer or a search item (same fields)."""
    return Repo(
        slug=data["full_name"],
        url=data["html_url"],
        description=(data.get("description") or "").strip(),
        topics=data.get("topics") or [],
        stars=data["stargazers_count"],
        forks=data["forks_count"],
        created_at=datetime.fromisoformat(data["created_at"].replace("Z", "+00:00")),
    )


async def _get_with_retry(
    client: httpx.AsyncClient, url: str, params: dict | None = None
) -> httpx.Response | None:
    """GET a GitHub API URL with simple retry on 429/5xx (exponential backoff).

    Returns the response on success, or None if all retries are exhausted.
    """
    for attempt in range(_RETRY_MAX_ATTEMPTS):
        try:
            r = await client.get(url, headers=_headers, params=params)
        except httpx.HTTPError as e:
            logging.warning(
                "GitHub API request failed (attempt %d/%d): %s",
                attempt + 1,
                _RETRY_MAX_ATTEMPTS,
                e,
            )
            if attempt < _RETRY_MAX_ATTEMPTS - 1:
                await asyncio.sleep(2**attempt)
            continue
        if r.status_code == 429 or r.status_code >= 500:
            logging.warning(
                "GitHub API returned %d (attempt %d/%d) for %s",
                r.status_code,
                attempt + 1,
                _RETRY_MAX_ATTEMPTS,
                url,
            )
            if attempt < _RETRY_MAX_ATTEMPTS - 1:
                retry_after = r.headers.get("Retry-After")
                if retry_after:
                    try:
                        await asyncio.sleep(
                            min(float(retry_after), _RETRY_AFTER_MAX_SECONDS)
                        )
                    except (TypeError, ValueError):
                        await asyncio.sleep(2**attempt)
                else:
                    await asyncio.sleep(2**attempt)
            continue
        return r
    return None


async def core_requests_remaining(client: httpx.AsyncClient) -> int | None:
    """The core API requests left this hour, or None when GitHub cannot say.

    One try, and no error text in the log: the request carries the token.
    """
    try:
        response = await client.get(_RATE_LIMIT_URL, headers=_headers)
        response.raise_for_status()
        remaining = response.json()["resources"]["core"]["remaining"]
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        return None
    return remaining if type(remaining) is int else None


async def enrich(client: httpx.AsyncClient, slugs: list[str]) -> list[Repo]:
    """One ``GET /repos/{o}/{r}`` per slug, in order.

    A failed lookup is logged and skipped. More than half failing raises
    ``EnrichmentFailed``, so a GitHub outage is never mistaken for a quiet day.
    The client must follow redirects: a renamed repo answers with a 301.
    """
    repos: list[Repo] = []
    for slug in slugs:
        response = await _get_with_retry(client, f"https://api.github.com/repos/{slug}")
        try:
            if response is None or response.status_code != 200:
                raise ValueError(
                    "no answer" if response is None else f"HTTP {response.status_code}"
                )
            repos.append(_repo(response.json()))
        except (KeyError, TypeError, ValueError) as e:
            logging.warning("Repo lookup failed for '%s': %s", slug, e)
    failed = len(slugs) - len(repos)
    if failed * 2 > len(slugs):
        raise EnrichmentFailed(f"repo lookup failed for {failed} of {len(slugs)} repos")
    return repos


async def readme_excerpt(client: httpx.AsyncClient, slug: str) -> str:
    """The start of a repo's README as text; "" when it has none or GitHub cannot say."""
    response = await _get_with_retry(
        client, f"https://api.github.com/repos/{slug}/readme"
    )
    if response is None or response.status_code != 200:
        return ""
    try:
        content = base64.b64decode(response.json()["content"])
    except (KeyError, TypeError, ValueError, binascii.Error) as e:
        logging.warning("README for '%s' could not be read: %s", slug, e)
        return ""
    return content.decode("utf-8", errors="replace")[:_README_EXCERPT_CHARS]


async def findarepo_slugs(client: httpx.AsyncClient) -> list[str]:
    """The repos on findarepo's daily list; [] when it cannot say.

    A backup route: it names fast risers over a year old, which the searches
    do not cover. One try, since the other routes do not depend on it.
    """
    try:
        response = await client.get(_FINDAREPO_URL)
        response.raise_for_status()
        slugs = [item["repo"] for item in response.json()["items"]]
        return [
            slug
            for slug in slugs[:_FINDAREPO_MAX]
            if slug.count("/") == 1 and all(map(is_repo_segment, slug.split("/")))
        ]
    except (
        httpx.HTTPError,
        AttributeError,
        KeyError,
        TypeError,
        ValueError,
    ) as e:
        logging.warning("findarepo list unavailable: %r", e)
        return []


async def search_repos(
    client: httpx.AsyncClient, now: datetime
) -> tuple[list[Repo], int]:
    """(repos, failed searches): launches, young AI repos, then repos by age.

    One launch search, one search per topic in ``SEARCH_TOPICS`` (each its
    own query, so no OR syntax) and one per window in ``_AGE_WINDOWS``.
    Only the first page of each is read. A failed search is logged and counted,
    and the others still count. Repos are unique by lowercase ``owner/repo``.
    """
    launched = (now - FRESH_LAUNCH_AGE).date().isoformat()
    young = (now - TOPIC_SEARCH_MAX_AGE).date().isoformat()
    fresh = f"created:>{launched} stars:>{SEARCH_MIN_STARS}"
    queries = [("fresh", fresh, _FRESH_PER_QUERY)]
    queries += [
        (
            topic,
            f"topic:{topic} created:>{young} stars:>{SEARCH_MIN_STARS}",
            _PER_TOPIC_QUERY,
        )
        for topic in SEARCH_TOPICS
    ]
    for low, high in _AGE_WINDOWS:
        window = (
            f"{(now - timedelta(days=high)).date()}.."
            f"{(now - timedelta(days=low)).date()}"
        )
        queries.append(
            (
                f"created:{window}",
                f"created:{window} stars:>{SEARCH_MIN_STARS}",
                _FRESH_PER_QUERY,
            )
        )
    repos: dict[str, Repo] = {}
    failed = 0
    for name, query, limit in queries:
        response = await _get_with_retry(
            client,
            _SEARCH_URL,
            params={"q": query, "sort": "stars", "order": "desc", "per_page": limit},
        )
        try:
            if response is None:
                raise ValueError("no answer")
            response.raise_for_status()
            payload = response.json()
            found = [_repo(item) for item in payload["items"]]
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as e:
            logging.warning("search %s failed: %s", name, e)
            print(f"@github-radar search {name} failed: {e}", flush=True)
            failed += 1
            continue
        total = payload.get("total_count", len(found))
        truncated = f", truncated from {total}" if total > len(found) else ""
        fresh = sum(repo.slug.lower() not in repos for repo in found)
        print(
            f"@github-radar search {name}: {len(found)} repos, {fresh} new{truncated}",
            flush=True,
        )
        for repo in found:
            repos.setdefault(repo.slug.lower(), repo)
    return list(repos.values()), failed
