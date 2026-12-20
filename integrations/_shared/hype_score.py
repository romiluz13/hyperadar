"""Hype score: how hard a repo is breaking out this week (CONTEXT.md, Hype score).

It orders the daily digest's repo and gem candidates (ADR 0007, ADR 0009). It
applies to GitHub repos only: other kinds rank by their own signal (ADR 0008).
"""

import math
from datetime import datetime, timedelta

HYPE_NEW_REPO_AGE = timedelta(days=90)
HYPE_NEW_REPO_BOOST = 1.15
# A repo this small when the week began has no base to break out of, so
# relative growth is measured against at least this many stars.
_RELATIVE_GROWTH_MIN_BASE = 100
# Stars a day added to both sides of the pace ratio, so 1 -> 4 is not a surge.
_PACE_DAMPING = 20
# About 300 points; more HN says nothing more about the repo.
_HN_LOG_CAP = 2.5


def _log_count(count: int | None) -> float:
    # Star history reports net per-day deltas, so a day can lose stars.
    return math.log10(1 + max(0, count or 0))


def _acceleration(
    stars_this_week: int,
    stars_today: int,
    created_at: datetime | None,
    now: datetime,
) -> float:
    """-1 to 1: the latest day's pace against the days before it in the week.

    Only days the repo existed count, and a repo with fewer than 3 complete
    days before the latest one gets 0: a launch has no baseline to beat. An
    unknown ``created_at`` gets 0 too.
    """
    if created_at is None:
        return 0.0
    latest = now.date() - timedelta(days=1)
    days_before = min(6, (latest - created_at.date()).days)
    # The creation day is partial, so 3 complete days need 4 calendar days.
    if days_before < 4:
        return 0.0
    today = max(0, stars_today)
    baseline = max(0, stars_this_week - today) / days_before
    ratio = (today + _PACE_DAMPING) / (baseline + _PACE_DAMPING)
    return max(-1.0, min(1.0, math.log2(ratio)))


def hype_score(
    *,
    stars_this_week: int,
    stars_today: int,
    total_stars: int | None,
    hn_points: int | None,
    created_at: datetime | None,
    now: datetime,
) -> float:
    """The hype score, ×1.15 for a repo created under 90 days before ``now``.

    ``0.7·log10(1+starsThisWeek)
    + 0.2·min(1, starsThisWeek / max(total − starsThisWeek, 100))
    + 0.2·acceleration + 0.1·min(2.5, log10(1+hnPoints))``. Unknown
    ``total_stars`` earns no relative growth, and an unknown ``created_at`` no
    boost.
    """
    relative = 0.0
    if total_stars is not None:
        base = max(total_stars - stars_this_week, _RELATIVE_GROWTH_MIN_BASE)
        relative = min(1.0, stars_this_week / base)
    score = (
        0.7 * _log_count(stars_this_week)
        + 0.2 * relative
        + 0.2 * _acceleration(stars_this_week, stars_today, created_at, now)
        + 0.1 * min(_HN_LOG_CAP, _log_count(hn_points))
    )
    if created_at is not None and now - created_at < HYPE_NEW_REPO_AGE:
        score *= HYPE_NEW_REPO_BOOST
    return score
