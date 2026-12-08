"""Year-in-review ("Wrapped") summary of the episodes Podly processed.

An episode counts toward a user's Wrapped when it belongs to a feed they
subscribe to, was released in the chosen year, and Podly finished processing
it: it has processed audio, recorded chapter cuts, a completed processing job,
or was published uncut after ad detection failed. All but the first survive
retention cleanup deleting the audio. Download counts are reported but not required, since
podcast apps fetching the RSS enclosure do not increment them.

Ad time is estimated the same way as the episode stats page: refined ad
boundaries when present, otherwise the ad-labelled transcript segments,
merged across gaps of up to a second.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from flask import Blueprint, current_app, g, jsonify, request
from flask.typing import ResponseReturnValue

from app.extensions import db
from app.models import (
    Feed,
    Identification,
    ModelCall,
    Post,
    ProcessingJob,
    TranscriptSegment,
    User,
    UserFeed,
)
from app.routes.post_stats_utils import merge_time_windows, parse_refined_windows
from app.wrapped_ads import AdLine, feed_identity, most_repeated_ad, top_sponsors
from app.wrapped_rhythm import clockwork

wrapped_bp = Blueprint("wrapped", __name__)

TOP_LIMIT = 5
MIN_YEAR = 1900
MAX_YEAR = 2999
AD_HEAVY_MIN_EPISODES = 3


@dataclass(frozen=True)
class WrappedEpisode:
    post_id: int
    guid: str
    title: str
    feed_id: int
    feed_title: str
    feed_image_url: str | None
    image_url: str | None
    release_date: datetime
    downloads: int
    duration_seconds: float | None
    """Delivered runtime: the processed (ad-removed) length once processed."""
    ad_windows: list[tuple[float, float]] | None
    """Estimated ad windows on the source timeline; None when the episode was
    published without ad removal."""
    uncut: bool = False
    """Published with its ads left in, after ad detection failed."""

    @property
    def ad_seconds(self) -> float | None:
        if self.ad_windows is None:
            return None
        return sum(end - start for start, end in self.ad_windows)

    @property
    def source_seconds(self) -> float | None:
        """Pre-cut length, rebuilt as on the stats page: the delivered runtime
        plus the removed ad time."""
        if self.duration_seconds is None:
            return None
        return self.duration_seconds + (self.ad_seconds or 0.0)

    @property
    def ad_free_seconds(self) -> float:
        return 0.0 if self.uncut else float(self.duration_seconds or 0)


def _parse_chapter_cuts(raw: Any) -> list[tuple[float, float]] | None:
    """Chapters removed by chapter-based ad removal, as cut windows."""
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or "chapters_removed" not in data:
        return None
    windows = []
    for chapter in data["chapters_removed"] or []:
        try:
            start, end = float(chapter["start_time"]), float(chapter["end_time"])
        except (TypeError, ValueError, KeyError):
            continue
        if end > start:
            windows.append((start, end))
    # The cutter removes overlapping or touching chapters as one break.
    return merge_time_windows(windows, gap_seconds=0.0)


def _estimate_ad_windows(
    row: Any, segment_windows: list[tuple[float, float]]
) -> list[tuple[float, float]] | None:
    """Ad windows for one processed episode, estimated like the episode stats
    page; None when it was published without ad removal."""
    if row.processing_failed:
        return None
    chapter_cuts = _parse_chapter_cuts(row.chapter_data)
    if chapter_cuts is not None:
        return chapter_cuts
    windows = parse_refined_windows(row.refined_ad_boundaries or []) or segment_windows
    return merge_time_windows(windows, gap_seconds=1.0)


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _in_scope(query: Any, feed_ids: list[int] | None, year: int | None) -> Any:
    """Restrict a Post query to released episodes in scope (and year)."""
    query = query.filter(Post.release_date.isnot(None))
    if feed_ids is not None:
        query = query.filter(Post.feed_id.in_(feed_ids))
    if year is not None:
        # release_date is stored as naive UTC
        query = query.filter(
            Post.release_date >= datetime(year, 1, 1),
            Post.release_date < datetime(year + 1, 1, 1),
        )
    return query


def _shared_guids() -> set[str]:
    """GUIDs used by more than one episode; jobs keyed by them are ambiguous."""
    return {
        row[0]
        for row in db.session.query(Post.guid)
        .group_by(Post.guid)
        .having(db.func.count(Post.id) > 1)
        .all()
    }


def _completed_guids(feed_ids: list[int] | None, year: int | None) -> set[str]:
    """Unambiguous GUIDs of in-scope episodes with a completed processing job."""
    query = (
        db.session.query(ProcessingJob.post_guid)
        .join(Post, Post.guid == ProcessingJob.post_guid)
        .filter(ProcessingJob.status == "completed")
        .distinct()
    )
    completed = {row[0] for row in _in_scope(query, feed_ids, year).all()}
    return completed - _shared_guids()


_HAS_CHAPTER_CUTS = Post.chapter_data.like('%"chapters_removed"%')


def _was_processed(row: Any, completed: set[str]) -> bool:
    return bool(
        row.has_audio
        or row.has_chapter_cuts
        or row.processing_failed
        or row.guid in completed
    )


def _available_years(feed_ids: list[int] | None) -> list[int]:
    if feed_ids == []:
        return []
    completed = _completed_guids(feed_ids, None)
    rows = _in_scope(
        db.session.query(
            Post.guid,
            Post.release_date,
            Post.processed_audio_path.isnot(None).label("has_audio"),
            _HAS_CHAPTER_CUTS.label("has_chapter_cuts"),
            Post.processing_failed,
        ),
        feed_ids,
        None,
    ).all()
    return sorted(
        {
            _as_utc(row.release_date).year
            for row in rows
            if _was_processed(row, completed)
        },
        reverse=True,
    )


def _load_episode_rows(feed_ids: list[int] | None, year: int) -> list[Any]:
    if feed_ids == []:
        return []
    rows = _in_scope(
        db.session.query(
            Post.id.label("post_id"),
            Post.guid,
            Post.title,
            Post.feed_id,
            Feed.title.label("feed_title"),
            Feed.image_url.label("feed_image_url"),
            Post.image_url,
            Post.release_date,
            Post.download_count,
            Post.duration,
            Post.processed_audio_path.isnot(None).label("has_audio"),
            _HAS_CHAPTER_CUTS.label("has_chapter_cuts"),
            Post.processing_failed,
            Post.refined_ad_boundaries,
            Post.chapter_data,
        ).join(Feed, Feed.id == Post.feed_id),
        feed_ids,
        year,
    ).all()
    completed = _completed_guids(feed_ids, year)
    return [row for row in rows if _was_processed(row, completed)]


_ID_CHUNK = 900


def _chunks(values: list[Any]) -> Any:
    for i in range(0, len(values), _ID_CHUNK):
        yield values[i : i + _ID_CHUNK]


def _load_ad_segments(post_ids: set[int]) -> list[tuple[int, float, float, str]]:
    """(post id, start, end, text) of ad-labelled segments in these episodes,
    read per batch of episodes through the post_id index."""
    seen: set[int] = set()
    segments = []
    for chunk in _chunks(sorted(post_ids)):
        rows = (
            db.session.query(
                TranscriptSegment.id,
                TranscriptSegment.post_id,
                TranscriptSegment.start_time,
                TranscriptSegment.end_time,
                TranscriptSegment.text,
            )
            .join(
                Identification,
                Identification.transcript_segment_id == TranscriptSegment.id,
            )
            .filter(TranscriptSegment.post_id.in_(chunk), Identification.label == "ad")
            .all()
        )
        for segment_id, post_id, start, end, text in rows:
            # A segment labelled by more than one model call comes back once each.
            if segment_id not in seen:
                seen.add(segment_id)
                segments.append((post_id, float(start), float(end), text))
    return segments


def _load_year(
    feed_ids: list[int] | None, year: int
) -> tuple[list[WrappedEpisode], list[AdLine]]:
    rows = _load_episode_rows(feed_ids, year)
    feed_of = {row.post_id: row.feed_id for row in rows}
    segments = _load_ad_segments(set(feed_of))
    windows_by_post: dict[int, list[tuple[float, float]]] = defaultdict(list)
    for post_id, start, end, _text in segments:
        if end > start:
            windows_by_post[post_id].append((start, end))
    episodes = [
        WrappedEpisode(
            post_id=row.post_id,
            guid=row.guid,
            title=row.title,
            feed_id=row.feed_id,
            feed_title=row.feed_title,
            feed_image_url=row.feed_image_url,
            image_url=row.image_url,
            release_date=_as_utc(row.release_date),
            downloads=int(row.download_count or 0),
            # A feed refresh can overwrite the processed runtime with the source
            # runtime once the processed file is gone, so it is unknown then.
            duration_seconds=(
                float(row.duration)
                if row.has_audio and row.duration is not None
                else None
            ),
            ad_windows=_estimate_ad_windows(row, windows_by_post.get(row.post_id, [])),
            uncut=bool(row.processing_failed),
        )
        for row in rows
    ]
    ad_lines = [
        AdLine(post_id=post_id, feed_id=feed_of[post_id], text=text)
        for post_id, _start, _end, text in segments
    ]
    return episodes, ad_lines


def _load_year_releases(feed_ids: set[int], year: int) -> list[tuple[int, datetime]]:
    """Every release in the year for these shows, processed or not."""
    if not feed_ids:
        return []
    rows = (
        db.session.query(Post.feed_id, Post.release_date)
        .filter(
            Post.feed_id.in_(feed_ids),
            Post.release_date >= datetime(year, 1, 1),
            Post.release_date < datetime(year + 1, 1, 1),
        )
        .all()
    )
    return [(feed_id, _as_utc(released)) for feed_id, released in rows]


def _behind_the_scenes(
    in_year: list[WrappedEpisode], include_cost: bool
) -> dict[str, Any] | None:
    """Processing jobs and model spend behind this year's episodes."""
    if not in_year:
        return None
    guids = list({ep.guid for ep in in_year})
    # Jobs reference episodes by GUID, which can repeat across feeds; skip
    # GUIDs shared with any other episode rather than misattribute their jobs.
    shared = _shared_guids()
    jobs = 0
    seconds = 0.0
    for chunk in _chunks([guid for guid in guids if guid not in shared]):
        for started, completed in (
            db.session.query(ProcessingJob.started_at, ProcessingJob.completed_at)
            .filter(
                ProcessingJob.post_guid.in_(chunk),
                ProcessingJob.status == "completed",
                ProcessingJob.started_at.isnot(None),
                ProcessingJob.completed_at.isnot(None),
            )
            .all()
        ):
            jobs += 1
            seconds += max((completed - started).total_seconds(), 0.0)

    result: dict[str, Any] = {
        "jobs": jobs,
        "processing_seconds": round(seconds),
        "cost_usd": None,
        "model_calls": None,
        "priced_calls": None,
    }
    calls = 0
    if include_cost:
        cost = 0.0
        priced = 0
        for chunk in _chunks([ep.post_id for ep in in_year]):
            total, count, count_priced = (
                db.session.query(
                    db.func.coalesce(db.func.sum(ModelCall.estimated_cost_usd), 0.0),
                    db.func.count(ModelCall.id),
                    db.func.count(ModelCall.estimated_cost_usd),
                )
                .filter(ModelCall.post_id.in_(chunk))
                .one()
            )
            cost += float(total)
            calls += int(count)
            priced += int(count_priced)
        result.update(
            # Unknown spend stays null rather than reading as $0.00.
            cost_usd=round(cost, 2) if priced else None,
            model_calls=calls,
            priced_calls=priced,
        )
    if not jobs and not calls:
        return None
    return result


def _marathon(in_year: list[WrappedEpisode]) -> dict[str, Any] | None:
    timed = [(ep.source_seconds or 0.0, ep) for ep in in_year]
    seconds, ep = max(timed, key=lambda item: item[0], default=(0.0, None))
    if ep is None or seconds <= 0:
        return None
    return {
        "guid": ep.guid,
        "title": ep.title,
        "feed_title": ep.feed_title,
        "image_url": ep.image_url or ep.feed_image_url,
        "seconds": round(seconds),
    }


def _load_feed_identities(feed_ids: set[int]) -> dict[int, set[str]]:
    if not feed_ids:
        return {}
    rows = (
        db.session.query(Feed.id, Feed.title, Feed.author, Feed.rss_url)
        .filter(Feed.id.in_(feed_ids))
        .all()
    )
    return {row[0]: feed_identity(*row[1:]) for row in rows}


def build_wrapped(
    episodes: list[WrappedEpisode],
    year: int,
    ad_lines: list[AdLine] | None = None,
    identities: dict[int, set[str]] | None = None,
    year_releases: list[tuple[int, datetime]] | None = None,
) -> dict[str, Any]:
    """Summarize one release year of processed episodes.

    ``ad_lines`` must come from this year's episodes only.
    """
    in_year = [ep for ep in episodes if ep.release_date.year == year]
    ad_lines = ad_lines or []

    shows: dict[int, dict[str, Any]] = {}
    months = [
        {"month": m, "episodes": 0, "downloads": 0, "ad_seconds_removed": 0.0}
        for m in range(1, 13)
    ]
    show_cut_totals: dict[int, list[float]] = defaultdict(lambda: [0.0, 0.0, 0])
    longest_break: dict[str, Any] | None = None
    longest_seconds = 0.0
    ad_seconds_total = 0.0
    ad_breaks_total = 0
    episodes_with_cut_data = 0

    for ep in in_year:
        show = shows.setdefault(
            ep.feed_id,
            {
                "feed_id": ep.feed_id,
                "title": ep.feed_title,
                "image_url": ep.feed_image_url,
                "downloads": 0,
                "episodes": 0,
                "seconds": 0.0,
                "ad_seconds_removed": 0.0,
            },
        )
        show["downloads"] += ep.downloads
        show["episodes"] += 1
        show["seconds"] += ep.ad_free_seconds

        bucket = months[ep.release_date.month - 1]
        bucket["episodes"] += 1
        bucket["downloads"] += ep.downloads

        ad_seconds = ep.ad_seconds
        if ad_seconds is None or ep.ad_windows is None:
            continue
        episodes_with_cut_data += 1
        ad_seconds_total += ad_seconds
        ad_breaks_total += len(ep.ad_windows)
        show["ad_seconds_removed"] += ad_seconds
        bucket["ad_seconds_removed"] += ad_seconds
        source_seconds = ep.source_seconds
        if source_seconds:
            totals = show_cut_totals[ep.feed_id]
            totals[0] += ad_seconds
            totals[1] += source_seconds
            totals[2] += 1
        for start, end in ep.ad_windows:
            if end - start > longest_seconds:
                longest_seconds = end - start
                longest_break = {
                    "guid": ep.guid,
                    "title": ep.title,
                    "feed_title": ep.feed_title,
                    "image_url": ep.image_url or ep.feed_image_url,
                    "seconds": round(end - start, 1),
                    "starts_at": round(start, 1),
                }

    ad_heavy: dict[str, Any] | None = None
    best_share = 0.0
    for feed_id, (ad_sec, orig_sec, count) in show_cut_totals.items():
        if count < AD_HEAVY_MIN_EPISODES or orig_sec <= 0:
            continue
        share = ad_sec / orig_sec
        if share > best_share:
            best_share = share
            show = shows[feed_id]
            ad_heavy = {
                "feed_id": feed_id,
                "title": show["title"],
                "image_url": show["image_url"],
                "ad_share": round(share, 4),
                "ad_seconds_removed": round(ad_sec, 1),
                "episodes": int(count),
            }

    top_shows = sorted(
        shows.values(),
        key=lambda s: (-s["episodes"], -s["seconds"], -s["downloads"], s["title"]),
    )[:TOP_LIMIT]
    for show in top_shows:
        show["ad_seconds_removed"] = round(show["ad_seconds_removed"], 1)
        show["seconds"] = round(show["seconds"], 1)

    top_episodes = [
        {
            "guid": ep.guid,
            "title": ep.title,
            "feed_title": ep.feed_title,
            "image_url": ep.image_url or ep.feed_image_url,
            "downloads": ep.downloads,
            "release_date": ep.release_date.isoformat(),
        }
        for ep in sorted(
            (e for e in in_year if e.downloads > 0),
            key=lambda e: (-e.downloads, -e.release_date.timestamp()),
        )[:TOP_LIMIT]
    ]

    for bucket in months:
        bucket["ad_seconds_removed"] = round(bucket["ad_seconds_removed"], 1)
    busiest_month = max(months, key=lambda b: (b["episodes"], -b["month"]))

    return {
        "year": year,
        "totals": {
            "episodes": len(in_year),
            "downloads": sum(ep.downloads for ep in in_year),
            "shows": len(shows),
            "ad_free_seconds": round(sum(ep.ad_free_seconds for ep in in_year), 1),
            "ad_seconds_removed": round(ad_seconds_total, 1),
            "ad_breaks_removed": ad_breaks_total,
            "episodes_with_cut_data": episodes_with_cut_data,
        },
        "top_shows": top_shows,
        "top_episodes": top_episodes,
        "most_ad_heavy_show": ad_heavy,
        "longest_ad_break": longest_break,
        "months": months,
        "busiest_month": busiest_month["month"] if busiest_month["episodes"] else None,
        "sponsors": top_sponsors(
            ad_lines,
            identities or {},
            {ep.feed_id: ep.feed_title for ep in in_year},
        ),
        "most_repeated_ad": most_repeated_ad(ad_lines),
        "marathon_episode": _marathon(in_year),
        "release_times": sorted(int(ep.release_date.timestamp()) for ep in in_year),
        "clockwork": clockwork(
            year_releases or [],
            {
                feed_id: {
                    "feed_id": feed_id,
                    "title": show["title"],
                    "image_url": show["image_url"],
                }
                for feed_id, show in shows.items()
            },
        ),
    }


def _subscribed_feed_ids(user_id: int) -> list[int]:
    feed_ids = {
        row[0]
        for row in db.session.query(UserFeed.feed_id)
        .filter(UserFeed.user_id == user_id)
        .all()
    }
    # Matches the feed list, which treats feed 1 as every user's membership.
    if db.session.get(Feed, 1) is not None:
        feed_ids.add(1)
    return sorted(feed_ids)


@dataclass(frozen=True)
class _Scope:
    feed_ids: list[int] | None
    payload: dict[str, Any]
    users: list[dict[str, Any]] | None
    # Spend is admin information, like the cost dashboard.
    show_cost: bool = False


_EVERYONE = {"kind": "all", "user_id": None, "username": None}


def _error(message: str, status: int) -> ResponseReturnValue:
    return jsonify({"error": message}), status


def _resolve_scope(requested_user: str) -> _Scope | ResponseReturnValue:
    """Whose feeds to summarize: everyone when auth is off, else the viewer,
    or for admins any user (by id) or everyone (``all``)."""
    settings = current_app.config.get("AUTH_SETTINGS")
    if not (settings and settings.require_auth):
        return _Scope(feed_ids=None, payload=_EVERYONE, users=None, show_cost=True)

    current = getattr(g, "current_user", None)
    viewer = db.session.get(User, current.id) if current is not None else None
    if viewer is None:
        return _error("Authentication required.", 401)

    is_admin = viewer.role == "admin"
    users = (
        [
            {"id": u.id, "username": u.username}
            for u in User.query.order_by(User.username).all()
        ]
        if is_admin
        else None
    )

    if requested_user == "all":
        if not is_admin:
            return _error("Only admins can view everyone.", 403)
        return _Scope(feed_ids=None, payload=_EVERYONE, users=users, show_cost=True)

    target: User | None = viewer
    if requested_user:
        try:
            target_id = int(requested_user)
        except ValueError:
            return _error("Invalid user.", 400)
        if target_id != viewer.id:
            if not is_admin:
                return _error("Only admins can view other users.", 403)
            target = db.session.get(User, target_id)
            if target is None:
                return _error("User not found.", 404)

    assert target is not None
    return _Scope(
        feed_ids=_subscribed_feed_ids(target.id),
        payload={"kind": "user", "user_id": target.id, "username": target.username},
        users=users,
        show_cost=is_admin,
    )


@wrapped_bp.route("/api/wrapped", methods=["GET"])
def api_wrapped() -> ResponseReturnValue:
    scope = _resolve_scope(request.args.get("user", default="", type=str).strip())
    if not isinstance(scope, _Scope):
        return scope

    available_years = _available_years(scope.feed_ids)

    year = request.args.get("year", type=int)
    if year is not None and not MIN_YEAR <= year <= MAX_YEAR:
        return _error("Invalid year.", 400)
    if year is None:
        current_year = datetime.now(UTC).year
        year = (
            available_years[0]
            if available_years and current_year not in available_years
            else current_year
        )

    in_year, ad_lines = _load_year(scope.feed_ids, year)
    payload = build_wrapped(
        in_year,
        year,
        ad_lines=ad_lines,
        identities=_load_feed_identities({ep.feed_id for ep in in_year}),
        year_releases=_load_year_releases({ep.feed_id for ep in in_year}, year),
    )
    payload["behind_the_scenes"] = _behind_the_scenes(in_year, scope.show_cost)
    payload["available_years"] = available_years
    payload["scope"] = scope.payload
    payload["users"] = scope.users
    return jsonify(payload)
