"""Release-schedule card for Wrapped: which shows keep to a schedule."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise
from statistics import median
from typing import Any

CLOCKWORK_MIN_RELEASES = 6
CLOCKWORK_MIN_GAP_SECONDS = 3600.0


@dataclass(frozen=True)
class _Rhythm:
    typical: float
    deviation: float
    shortest: float
    longest: float


def _rhythm(dates: list[datetime]) -> _Rhythm | None:
    """Gaps between releases, in seconds: median, mean absolute deviation
    from it, and the extremes."""
    ordered = sorted(dates)
    gaps = [(b - a).total_seconds() for a, b in pairwise(ordered)]
    typical = median(gaps)
    if typical < CLOCKWORK_MIN_GAP_SECONDS:
        return None
    return _Rhythm(
        typical=typical,
        deviation=sum(abs(g - typical) for g in gaps) / len(gaps),
        shortest=min(gaps),
        longest=max(gaps),
    )


def clockwork(
    releases: list[tuple[int, datetime]], shows: dict[int, dict[str, Any]]
) -> dict[str, Any] | None:
    """Steadiest and most erratic release schedules among the given shows.

    ``releases`` holds every release in the year for each show, downloaded or
    not, since a skipped episode would otherwise look like a missed week.
    Shows are scored by deviation relative to their own typical gap.
    """
    by_feed: dict[int, list[datetime]] = defaultdict(list)
    for feed_id, released in releases:
        by_feed[feed_id].append(released)

    scored = []
    for feed_id, dates in by_feed.items():
        if len(dates) < CLOCKWORK_MIN_RELEASES or feed_id not in shows:
            continue
        rhythm = _rhythm(dates)
        if rhythm is None:
            continue
        scored.append((rhythm.deviation / rhythm.typical, feed_id, rhythm, len(dates)))
    if not scored:
        return None
    scored.sort(key=lambda item: (item[0], shows[item[1]]["title"]))

    def describe(item: tuple[float, int, _Rhythm, int]) -> dict[str, Any]:
        _, feed_id, rhythm, count = item
        return {
            **shows[feed_id],
            "releases": count,
            "typical_gap_seconds": round(rhythm.typical),
            "typical_deviation_seconds": round(rhythm.deviation),
            "shortest_gap_seconds": round(rhythm.shortest),
            "longest_gap_seconds": round(rhythm.longest),
        }

    # Equal scores show no difference worth naming a least-predictable show.
    differs = scored[-1][0] > scored[0][0]
    return {
        "steadiest": describe(scored[0]),
        "most_erratic": describe(scored[-1]) if differs else None,
    }
