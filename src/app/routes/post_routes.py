import json
import logging
import math
import os
from pathlib import Path
from typing import Any

import flask
from flask import Blueprint, g, jsonify, request, send_file
from flask.blueprints import BlueprintSetupState
from flask.typing import ResponseReturnValue
from sqlalchemy import func

from app.auth.guards import require_admin
from app.auth.service import update_user_last_active
from app.extensions import db
from app.feeds import build_post_feed_description_html
from app.guid_urls import GuidConverter, post_download_api_path
from app.jobs_manager import get_jobs_manager
from app.model_call_utils import whisper_model_call_filter
from app.models import (
    Feed,
    Identification,
    ModelCall,
    Post,
    TranscriptSegment,
)
from app.posts import (
    clear_post_processing_data,
    clear_post_processing_data_keep_transcript,
)
from app.routes.post_stats_utils import (
    count_model_calls,
    count_primary_labels,
    group_identifications_by_segment,
    is_mixed_segment,
    merge_time_windows,
    parse_refined_windows,
)
from app.routes.post_utils import (
    ensure_whitelisted_for_download,
    increment_download_count,
    missing_processed_audio_response,
)
from app.runtime_config import config as runtime_config
from app.writer.client import writer_client
from podcast_processor.chapter_filter import parse_filter_strings
from podcast_processor.transcription_manager import TranscriptionManager
from shared import defaults as DEFAULTS
from shared.processing_paths import (
    get_in_root,
    get_processed_audio_path_candidates,
    get_srv_root,
)

logger = logging.getLogger("global_logger")


post_bp = Blueprint("post", __name__)


@post_bp.record
def _register_guid_converter(state: BlueprintSetupState) -> None:
    # Must stay above the routes: recorded functions run in definition order.
    state.app.url_map.converters["guid"] = GuidConverter


def _current_user_is_admin() -> bool:
    current_user = getattr(g, "current_user", None)
    if current_user is None:
        return False

    role = getattr(current_user, "role", None)
    if role == "admin":
        return True

    user_id = getattr(current_user, "id", None)
    if user_id is None:
        return False

    from app.models import User

    user = db.session.get(User, int(user_id))
    return bool(user and user.role == "admin")


def _llm_costs_by_call_id(post_id: int) -> dict[int, float]:
    """Map of ``ModelCall.id`` → persisted ``estimated_cost_usd`` for a post.

    Whisper rows are priced by audio duration (computed elsewhere) and keep a
    NULL column. Pure SQL, so it never imports litellm.
    """
    rows = (
        db.session.query(ModelCall.id, ModelCall.estimated_cost_usd)
        .filter(
            ModelCall.post_id == post_id,
            ModelCall.status.like("success%"),
            ModelCall.estimated_cost_usd.isnot(None),
        )
        .all()
    )
    return {int(call_id): float(cost) for call_id, cost in rows}


def _maybe_add_admin_cost_estimate(stats_data: dict[str, Any], post: Post) -> None:
    """Populate ``processing_stats.estimated_cost`` and per-call costs.

    Billable LLM rows use the persisted ``estimated_cost_usd``. Whisper rows
    share ``whisper_cost_rate_per_hour * hours`` evenly across the post's
    successful Whisper calls.
    """
    if not _current_user_is_admin():
        return
    processing_stats = stats_data.get("processing_stats")
    if not isinstance(processing_stats, dict):
        return

    from app.config_store import read_combined
    from app.llm_pricing import is_whisper_call

    whisper_rate = float(
        read_combined()
        .get("app", {})
        .get("whisper_cost_rate_per_hour", DEFAULTS.APP_WHISPER_COST_RATE_PER_HOUR)
        or 0.0
    )
    transcript_end = (
        db.session.query(db.func.max(TranscriptSegment.end_time))
        .filter(TranscriptSegment.post_id == post.id)
        .scalar()
    )
    # post.duration is the cut length; the transcript covers the full audio.
    duration_hours = (
        max(float(post.duration or 0.0), float(transcript_end or 0.0)) / 3600.0
    )

    calls = [c for c in stats_data.get("model_calls") or [] if isinstance(c, dict)]
    whisper_success_count = sum(
        1
        for c in calls
        if (c.get("status") or "").startswith("success")
        and is_whisper_call(c.get("model_name") or "", c.get("prompt"))
    )
    whisper_total = whisper_rate * duration_hours if whisper_success_count else 0.0
    whisper_per_call = (
        whisper_total / whisper_success_count if whisper_success_count else 0.0
    )

    llm_costs = _llm_costs_by_call_id(int(post.id))

    llm_total = 0.0
    for call in calls:
        if not (call.get("status") or "").startswith("success"):
            call["estimated_cost_usd"] = 0.0
        elif is_whisper_call(call.get("model_name") or "", call.get("prompt")):
            call["estimated_cost_usd"] = round(whisper_per_call, 6)
        else:
            cost = float(llm_costs.get(int(call.get("id", 0)), 0.0))
            call["estimated_cost_usd"] = round(cost, 6)
            llm_total += cost

    processing_stats["estimated_cost"] = round(llm_total + whisper_total, 4)


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _build_file_debug(path_value: str | None) -> dict[str, Any]:
    info: dict[str, Any] = {
        "path": path_value,
        "absolute_path": None,
        "exists": False,
        "is_file": False,
        "size_bytes": None,
    }
    if not path_value:
        return info

    path_obj = Path(path_value)
    try:
        info["absolute_path"] = str(path_obj.resolve())
        exists = path_obj.exists()
        is_file = path_obj.is_file()
        info["exists"] = exists
        info["is_file"] = is_file
        if exists and is_file:
            info["size_bytes"] = path_obj.stat().st_size
    except OSError as exc:
        info["error"] = str(exc)
    return info


def _build_candidate_file_debug(candidates: list[Path]) -> list[dict[str, Any]]:
    candidate_details: list[dict[str, Any]] = []
    for candidate in candidates:
        detail = {
            "path": str(candidate),
            "exists": False,
            "size_bytes": None,
        }
        try:
            exists = candidate.exists() and candidate.is_file()
            detail["exists"] = exists
            if exists:
                detail["size_bytes"] = candidate.stat().st_size
        except OSError as exc:
            detail["error"] = str(exc)
        candidate_details.append(detail)
    return candidate_details


@post_bp.route("/api/feeds/<int:feed_id>/posts", methods=["GET"])
def api_feed_posts(feed_id: int) -> flask.Response:
    """Return a paginated JSON list of posts for a specific feed."""

    # Ensure we have fresh data
    db.session.expire_all()

    feed = Feed.query.get_or_404(feed_id)

    # Pagination and filtering
    try:
        page = int(request.args.get("page", 1))
    except (TypeError, ValueError):
        page = 1
    page = max(page, 1)

    try:
        page_size = int(request.args.get("page_size", 25))
    except (TypeError, ValueError):
        page_size = 25
    page_size = max(1, min(page_size, 200))

    whitelisted_only = str(request.args.get("whitelisted_only", "false")).lower() in {
        "1",
        "true",
        "yes",
        "on",
    }

    # Query posts directly to avoid stale relationship cache
    base_query = Post.query.filter_by(feed_id=feed.id)
    if whitelisted_only:
        base_query = base_query.filter_by(whitelisted=True)

    ordered_query = base_query.order_by(
        Post.release_date.desc().nullslast(), Post.id.desc()
    )

    total_posts = ordered_query.count()
    whitelisted_total = Post.query.filter_by(feed_id=feed.id, whitelisted=True).count()

    db_posts = ordered_query.offset((page - 1) * page_size).limit(page_size).all()

    posts = [
        {
            "id": post.id,
            "guid": post.guid,
            "title": post.title,
            "description": post.description,
            "podly_description_html": build_post_feed_description_html(post),
            "release_date": (
                post.release_date.isoformat() if post.release_date else None
            ),
            "duration": post.duration,
            "whitelisted": post.whitelisted,
            "has_processed_audio": post.processed_audio_path is not None,
            "processing_failed": bool(post.processing_failed),
            "has_unprocessed_audio": post.unprocessed_audio_path is not None,
            "download_url": post.download_url,
            "image_url": post.image_url,
            "download_count": post.download_count,
        }
        for post in db_posts
    ]

    total_pages = math.ceil(total_posts / page_size) if total_posts else 0

    return flask.jsonify(
        {
            "items": posts,
            "page": page,
            "page_size": page_size,
            "total": total_posts,
            "total_pages": total_pages,
            "whitelisted_total": whitelisted_total,
        }
    )


@post_bp.route("/api/posts/<guid:p_guid>/processing-estimate", methods=["GET"])
def api_post_processing_estimate(p_guid: str) -> ResponseReturnValue:
    post = Post.query.filter_by(guid=p_guid).first()
    if post is None:
        return flask.make_response(flask.jsonify({"error": "Post not found"}), 404)

    feed = db.session.get(Feed, post.feed_id)
    if feed is None:
        return flask.make_response(flask.jsonify({"error": "Feed not found"}), 404)

    _, error = require_admin("estimate processing costs")
    if error:
        return error

    minutes = max(1.0, float(post.duration or 0) / 60.0) if post.duration else 60.0

    return flask.jsonify(
        {
            "post_guid": post.guid,
            "estimated_minutes": minutes,
            "can_process": True,
            "reason": None,
        }
    )


@post_bp.route("/post/<guid:p_guid>/json", methods=["GET"])
def get_post_json(p_guid: str) -> flask.Response:
    logger.info(f"API request for post details with GUID: {p_guid}")
    post = Post.query.filter_by(guid=p_guid).first()
    if post is None:
        return flask.make_response(jsonify({"error": "Post not found"}), 404)

    segment_count = post.segments.count()
    transcript_segments = []

    if segment_count > 0:
        sample_segments = post.segments.limit(5).all()
        for segment in sample_segments:
            transcript_segments.append(
                {
                    "id": segment.id,
                    "sequence_num": segment.sequence_num,
                    "start_time": segment.start_time,
                    "end_time": segment.end_time,
                    "text": (
                        segment.text[:100] + "..."
                        if len(segment.text) > 100
                        else segment.text
                    ),
                }
            )

    whisper_model_calls = []
    for model_call in post.model_calls.filter(whisper_model_call_filter()).all():
        whisper_model_calls.append(
            {
                "id": model_call.id,
                "model_name": model_call.model_name,
                "status": model_call.status,
                "first_segment": model_call.first_segment_sequence_num,
                "last_segment": model_call.last_segment_sequence_num,
                "timestamp": (
                    model_call.timestamp.isoformat() if model_call.timestamp else None
                ),
                "response": (
                    model_call.response[:100] + "..."
                    if model_call.response and len(model_call.response) > 100
                    else model_call.response
                ),
                "error": model_call.error_message,
                "service_tier": model_call.service_tier,
            }
        )

    post_data = {
        "id": post.id,
        "guid": post.guid,
        "title": post.title,
        "feed_id": post.feed_id,
        "unprocessed_audio_path": post.unprocessed_audio_path,
        "processed_audio_path": post.processed_audio_path,
        "has_unprocessed_audio": post.unprocessed_audio_path is not None,
        "has_processed_audio": post.processed_audio_path is not None,
        "processing_failed": bool(post.processing_failed),
        "transcript_segment_count": segment_count,
        "transcript_sample": transcript_segments,
        "model_call_count": post.model_calls.count(),
        "whisper_model_calls": whisper_model_calls,
        "whitelisted": post.whitelisted,
        "download_count": post.download_count,
    }

    return flask.jsonify(post_data)


@post_bp.route("/post/<guid:p_guid>/debug", methods=["GET"])
def post_debug(p_guid: str) -> flask.Response:
    """Debug view for a post, showing model calls, transcript segments, and identifications."""
    post = Post.query.filter_by(guid=p_guid).first()
    if post is None:
        return flask.make_response(("Post not found", 404))

    model_calls = (
        ModelCall.query.filter_by(post_id=post.id)
        .order_by(ModelCall.model_name, ModelCall.first_segment_sequence_num)
        .all()
    )

    transcript_segments = post.segments.all()

    identifications = (
        Identification.query.join(TranscriptSegment)
        .filter(TranscriptSegment.post_id == post.id)
        .order_by(TranscriptSegment.sequence_num)
        .all()
    )

    model_call_statuses, model_types = count_model_calls(model_calls)

    identifications_by_segment = group_identifications_by_segment(identifications)
    content_segments, ad_segments = count_primary_labels(
        transcript_segments, identifications_by_segment
    )

    stats = {
        "total_segments": len(transcript_segments),
        "total_model_calls": len(model_calls),
        "total_identifications": len(identifications),
        "content_segments": content_segments,
        "ad_segments_count": ad_segments,
        "model_call_statuses": model_call_statuses,
        "model_types": model_types,
        "download_count": post.download_count,
    }

    return flask.make_response(
        flask.render_template(
            "post_debug.html",
            post=post,
            model_calls=model_calls,
            transcript_segments=transcript_segments,
            identifications=identifications,
            stats=stats,
        ),
        200,
    )


def _get_chapter_stats(post: Post, feed: Feed) -> dict[str, Any]:
    """Get chapter statistics for chapter-based processing."""

    # Try to read stored chapter data first (set during processing)
    if post.chapter_data:
        try:
            data = json.loads(post.chapter_data)
            chapters_kept = [
                {**ch, "label": "content"} for ch in data.get("chapters_kept", [])
            ]
            chapters_removed = [
                {**ch, "label": "ad"} for ch in data.get("chapters_removed", [])
            ]
            if not chapters_kept and not chapters_removed:
                chapters_for_output = data.get("chapters_for_output", [])
                if isinstance(chapters_for_output, list):
                    chapters_kept = [
                        {**ch, "label": "content"} for ch in chapters_for_output
                    ]
            # Sort by original start time to maintain order from the file
            all_chapters = sorted(
                chapters_kept + chapters_removed, key=lambda c: c["start_time"]
            )
            return {
                "total_chapters": len(chapters_kept) + len(chapters_removed),
                "chapters_kept": len(chapters_kept),
                "chapters_removed": len(chapters_removed),
                "filter_strings": data.get("filter_strings", []),
                "chapters": all_chapters,
            }
        except (json.JSONDecodeError, TypeError):
            pass

    # Fallback: read from processed audio (only shows kept chapters)
    from podcast_processor.chapter_reader import read_chapters

    chapters = read_chapters(post.processed_audio_path or "")
    filter_csv = feed.chapter_filter_strings or DEFAULTS.CHAPTER_FILTER_DEFAULT_STRINGS
    filter_strings = parse_filter_strings(filter_csv)

    chapters_kept = [
        {
            "title": ch.title,
            "start_time": round(ch.start_time_ms / 1000.0, 1),
            "end_time": round(ch.end_time_ms / 1000.0, 1),
            "label": "content",
        }
        for ch in chapters
    ]

    return {
        "total_chapters": len(chapters_kept),
        "chapters_kept": len(chapters_kept),
        "chapters_removed": 0,
        "filter_strings": filter_strings,
        "chapters": chapters_kept,
        "note": "Removed chapters not available (processed before this feature)",
    }


@post_bp.route("/api/posts/<guid:p_guid>/stats", methods=["GET"])
def api_post_stats(p_guid: str) -> flask.Response:
    """Get processing statistics for a post in JSON format."""
    post = Post.query.filter_by(guid=p_guid).first()
    if post is None:
        return flask.make_response(flask.jsonify({"error": "Post not found"}), 404)

    feed = db.session.get(Feed, post.feed_id)
    ad_detection_strategy = feed.ad_detection_strategy if feed else "llm"

    model_calls = (
        ModelCall.query.filter_by(post_id=post.id)
        .order_by(ModelCall.model_name, ModelCall.first_segment_sequence_num)
        .all()
    )

    transcript_segments = post.segments.all()

    identifications = (
        Identification.query.join(TranscriptSegment)
        .filter(TranscriptSegment.post_id == post.id)
        .order_by(TranscriptSegment.sequence_num)
        .all()
    )

    model_call_statuses: dict[str, int] = {}
    model_types: dict[str, int] = {}

    for call in model_calls:
        if call.status not in model_call_statuses:
            model_call_statuses[call.status] = 0
        model_call_statuses[call.status] += 1

        if call.model_name not in model_types:
            model_types[call.model_name] = 0
        model_types[call.model_name] += 1

    identifications_by_segment = group_identifications_by_segment(identifications)
    content_segments, ad_segments = count_primary_labels(
        transcript_segments, identifications_by_segment
    )

    # Refined ad windows are written by boundary refinement and are used for precise
    # cutting. We also derive a UI-only "mixed" flag for segments that overlap a
    # refined ad window but are not fully contained by it (i.e., segment contains
    # both content and ad).
    raw_refined = getattr(post, "refined_ad_boundaries", None) or []
    refined_windows = parse_refined_windows(raw_refined)

    model_call_details = []
    for call in model_calls:
        model_call_details.append(
            {
                "id": call.id,
                "model_name": call.model_name,
                "status": call.status,
                "segment_range": f"{call.first_segment_sequence_num}-{call.last_segment_sequence_num}",
                "first_segment_sequence_num": call.first_segment_sequence_num,
                "last_segment_sequence_num": call.last_segment_sequence_num,
                "timestamp": call.timestamp.isoformat() if call.timestamp else None,
                "retry_attempts": call.retry_attempts,
                "error_message": call.error_message,
                "prompt": call.prompt,
                "response": call.response,
                "service_tier": call.service_tier,
                "prompt_tokens": call.prompt_tokens,
                "cached_prompt_tokens": call.cached_prompt_tokens,
                "completion_tokens": call.completion_tokens,
                "total_tokens": call.total_tokens,
            }
        )

    transcript_segments_data = []
    segment_mixed_by_id: dict[int, bool] = {}
    ad_windows_from_segments: list[tuple[float, float]] = []
    for segment in transcript_segments:
        segment_identifications = identifications_by_segment.get(segment.id, [])

        has_ad_label = any(i.label == "ad" for i in segment_identifications)
        primary_label = "ad" if has_ad_label else "content"

        seg_start = float(segment.start_time)
        seg_end = float(segment.end_time)
        if has_ad_label:
            ad_windows_from_segments.append((seg_start, seg_end))
        mixed = bool(has_ad_label) and is_mixed_segment(
            seg_start=seg_start, seg_end=seg_end, refined_windows=refined_windows
        )
        segment_mixed_by_id[int(segment.id)] = mixed

        transcript_segments_data.append(
            {
                "id": segment.id,
                "sequence_num": segment.sequence_num,
                "start_time": round(segment.start_time, 1),
                "end_time": round(segment.end_time, 1),
                "text": segment.text,
                "primary_label": primary_label,
                "mixed": mixed,
                "identifications": [
                    {
                        "id": ident.id,
                        "label": ident.label,
                        "confidence": (
                            round(ident.confidence, 2) if ident.confidence else None
                        ),
                        "model_call_id": ident.model_call_id,
                    }
                    for ident in segment_identifications
                ],
            }
        )

    identifications_data = []
    for identification in identifications:
        segment = identification.transcript_segment
        identifications_data.append(
            {
                "id": identification.id,
                "transcript_segment_id": identification.transcript_segment_id,
                "label": identification.label,
                "confidence": (
                    round(identification.confidence, 2)
                    if identification.confidence
                    else None
                ),
                "model_call_id": identification.model_call_id,
                "segment_sequence_num": segment.sequence_num,
                "segment_start_time": round(segment.start_time, 1),
                "segment_end_time": round(segment.end_time, 1),
                "segment_text": segment.text,
                "mixed": bool(segment_mixed_by_id.get(int(segment.id), False)),
            }
        )

    # Build chapter data for chapter-based processing
    chapters_data = None
    if (
        ad_detection_strategy in ("chapter", "chapter_insert")
        and post.processed_audio_path
        and feed
    ):
        chapters_data = _get_chapter_stats(post, feed)

    # Calculate ad blocks and statistics for LLM-based processing
    ad_windows_source = refined_windows or ad_windows_from_segments
    ad_blocks = merge_time_windows(ad_windows_source, gap_seconds=1.0)
    ad_time_seconds = sum(end - start for start, end in ad_blocks if end > start)

    cut_duration_seconds = float(post.duration or 0)
    if cut_duration_seconds <= 0 and transcript_segments:
        cut_duration_seconds = max(float(seg.end_time) for seg in transcript_segments)

    # post.duration is the cut (ad-removed) audio length; reconstruct original by adding
    # back the removed ad time so the percentage uses the correct denominator.
    # An episode published without ad removal still has its full length.
    original_duration_seconds = cut_duration_seconds
    if not post.processing_failed:
        original_duration_seconds += ad_time_seconds

    ad_percentage = (
        (ad_time_seconds / original_duration_seconds) * 100
        if original_duration_seconds > 0
        else 0.0
    )

    stats_data = {
        "post": {
            "guid": post.guid,
            "title": post.title,
            "duration": post.duration,
            "release_date": (
                post.release_date.isoformat() if post.release_date else None
            ),
            "whitelisted": post.whitelisted,
            "has_processed_audio": post.processed_audio_path is not None,
            "processing_failed": bool(post.processing_failed),
            "download_count": post.download_count,
        },
        "ad_detection_strategy": ad_detection_strategy,
        "processing_stats": {
            "total_segments": len(transcript_segments),
            "total_model_calls": len(model_calls),
            "total_identifications": len(identifications),
            "content_segments": content_segments,
            "ad_segments_count": ad_segments,
            "ad_percentage": round(ad_percentage, 1),
            "estimated_ad_time_seconds": round(ad_time_seconds, 1),
            "original_duration_seconds": round(original_duration_seconds, 1),
            "ad_blocks": [
                {
                    "start_time": round(start, 1),
                    "end_time": round(end, 1),
                }
                for start, end in ad_blocks
            ],
            "model_call_statuses": model_call_statuses,
            "model_types": model_types,
        },
        "model_calls": model_call_details,
        "transcript_segments": transcript_segments_data,
        "identifications": identifications_data,
        "chapters": chapters_data,
    }

    if _env_bool("PODLY_STATS_DEBUG", default=False):
        candidates = get_processed_audio_path_candidates(
            processed_audio_path=post.processed_audio_path,
            unprocessed_audio_path=post.unprocessed_audio_path,
            feed_title=feed.title if feed else None,
            post_title=post.title,
        )
        stats_data["debug_info"] = {
            "post_id": post.id,
            "feed_id": post.feed_id,
            "guid": post.guid,
            "download_url": post.download_url,
            "download_count": post.download_count,
            "has_processed_audio": post.processed_audio_path is not None,
            "has_unprocessed_audio": post.unprocessed_audio_path is not None,
            "processed_audio": _build_file_debug(post.processed_audio_path),
            "unprocessed_audio": _build_file_debug(post.unprocessed_audio_path),
            "processed_audio_path_candidates": _build_candidate_file_debug(candidates),
            "processing_roots": {
                "in_root": str(get_in_root()),
                "srv_root": str(get_srv_root()),
            },
            "record_counts": {
                "transcript_segments": len(transcript_segments),
                "model_calls": len(model_calls),
                "identifications": len(identifications),
            },
        }

    _maybe_add_admin_cost_estimate(stats_data, post)
    return flask.jsonify(stats_data)


@post_bp.route("/api/posts/<guid:p_guid>/whitelist", methods=["POST"])
def api_toggle_whitelist(p_guid: str) -> ResponseReturnValue:
    """Toggle whitelist status for a post via API (admins only)."""
    post = Post.query.filter_by(guid=p_guid).first()
    if post is None:
        return flask.make_response(flask.jsonify({"error": "Post not found"}), 404)

    feed = db.session.get(Feed, post.feed_id)
    if feed is None:
        return flask.make_response(flask.jsonify({"error": "Feed not found"}), 404)

    user, error = require_admin("whitelist this episode")
    if error:
        return error
    if user is not None and user.role != "admin":
        return (
            flask.jsonify(
                {
                    "error": "FORBIDDEN",
                    "message": "Only admins can change whitelist status.",
                }
            ),
            403,
        )

    data = request.get_json()
    if data is None or "whitelisted" not in data:
        return flask.make_response(
            flask.jsonify({"error": "Missing whitelisted field"}), 400
        )

    try:
        writer_client.update(
            "Post", post.id, {"whitelisted": bool(data["whitelisted"])}, wait=True
        )
        # Refresh post object
        db.session.expire(post)
    except Exception as e:  # noqa: BLE001
        logger.error(f"Failed to toggle whitelist: {e}")
        return (
            flask.jsonify(
                {
                    "error": "Failed to update post",
                }
            ),
            500,
        )

    response_body: dict[str, Any] = {
        "guid": post.guid,
        "whitelisted": post.whitelisted,
        "message": "Whitelist status updated successfully",
    }

    trigger_processing = bool(data.get("trigger_processing"))
    if post.whitelisted and trigger_processing:
        billing_user_id = getattr(user, "id", None)
        job_response = get_jobs_manager().start_post_processing(
            post.guid,
            priority="interactive",
            requested_by_user_id=billing_user_id,
            billing_user_id=billing_user_id,
        )
        response_body["processing_job"] = job_response

    return flask.jsonify(response_body)


def _whitelist_counts(feed_id: int) -> tuple[int, int]:
    """Return (total, whitelisted) post counts for a feed."""
    total, whitelisted = (
        db.session.query(
            func.count(Post.id),
            func.count(Post.id).filter(Post.whitelisted.is_(True)),
        )
        .filter(Post.feed_id == feed_id)
        .one()
    )
    return total, whitelisted


@post_bp.route("/api/feeds/<int:feed_id>/toggle-whitelist-all", methods=["POST"])
def api_toggle_whitelist_all(feed_id: int) -> ResponseReturnValue:
    """Intelligently toggle whitelist status for all posts in a feed.

    Admin only.
    """
    feed = Feed.query.get_or_404(feed_id)

    _, error = require_admin("toggle whitelist for all posts")
    if error:
        return error

    total, whitelisted = _whitelist_counts(feed.id)
    if not total:
        return flask.jsonify(
            {
                "message": "No posts found in this feed",
                "whitelisted_count": 0,
                "total_count": 0,
            }
        )

    all_whitelisted = whitelisted == total
    new_status = not all_whitelisted

    try:
        result = writer_client.action(
            "toggle_whitelist_all_for_feed",
            {"feed_id": feed.id, "new_status": new_status},
            wait=True,
        )
        if not result or not result.success:
            raise RuntimeError(getattr(result, "error", "Unknown writer error"))
        updated = int((result.data or {}).get("updated_count") or 0)
    except Exception:  # noqa: BLE001
        return (
            flask.jsonify(
                {
                    "error": "Database busy, please retry",
                    "retry_after_seconds": 1,
                }
            ),
            503,
        )

    total_count, whitelisted_count = _whitelist_counts(feed.id)

    return flask.jsonify(
        {
            "message": f"{'Whitelisted' if new_status else 'Unwhitelisted'} all posts",
            "whitelisted_count": whitelisted_count,
            "total_count": total_count,
            "all_whitelisted": new_status,
            "updated_count": updated,
        }
    )


@post_bp.route("/api/posts/<guid:p_guid>/process", methods=["POST"])
def api_process_post(p_guid: str) -> ResponseReturnValue:
    """Start processing a post and return immediately.

    Admin only.
    """
    post = Post.query.filter_by(guid=p_guid).first()
    if not post:
        return (
            flask.jsonify(
                {
                    "status": "error",
                    "error_code": "NOT_FOUND",
                    "message": "Post not found",
                }
            ),
            404,
        )

    feed = db.session.get(Feed, post.feed_id)
    if feed is None:
        return (
            flask.jsonify(
                {
                    "status": "error",
                    "error_code": "FEED_NOT_FOUND",
                    "message": "Feed not found",
                }
            ),
            404,
        )

    user, error = require_admin("process this episode")
    if error:
        return error

    if not post.whitelisted:
        return (
            flask.jsonify(
                {
                    "status": "error",
                    "error_code": "NOT_WHITELISTED",
                    "message": "Post not whitelisted",
                }
            ),
            400,
        )

    if post.processed_audio_path and os.path.exists(post.processed_audio_path):
        return flask.jsonify(
            {
                "status": "completed",
                "message": "Post already processed",
                "download_url": post_download_api_path(p_guid),
            }
        )

    billing_user_id = getattr(user, "id", None)

    try:
        result = get_jobs_manager().start_post_processing(
            p_guid,
            priority="interactive",
            requested_by_user_id=billing_user_id,
            billing_user_id=billing_user_id,
        )
        status_code = 200 if result.get("status") in ("started", "completed") else 400
        return flask.jsonify(result), status_code
    except Exception as e:  # noqa: BLE001
        logger.error(f"Failed to start processing job for {p_guid}: {e}")
        return (
            flask.jsonify(
                {
                    "status": "error",
                    "error_code": "JOB_START_FAILED",
                    "message": f"Failed to start processing job: {e!s}",
                }
            ),
            500,
        )


@post_bp.route("/api/posts/<guid:p_guid>/reprocess", methods=["POST"])
def api_reprocess_post(p_guid: str) -> ResponseReturnValue:
    """Clear all processing data for a post and start processing from scratch.

    Admin only.
    """
    logger.info("[API] Reprocess requested for post_guid=%s", p_guid)

    post = Post.query.filter_by(guid=p_guid).first()
    if not post:
        logger.warning("[API] Reprocess: post not found for guid=%s", p_guid)
        return (
            flask.jsonify(
                {
                    "status": "error",
                    "error_code": "NOT_FOUND",
                    "message": "Post not found",
                }
            ),
            404,
        )

    feed = db.session.get(Feed, post.feed_id)
    if feed is None:
        logger.warning(
            "[API] Reprocess: feed not found for guid=%s feed_id=%s",
            p_guid,
            getattr(post, "feed_id", None),
        )
        return (
            flask.jsonify(
                {
                    "status": "error",
                    "error_code": "FEED_NOT_FOUND",
                    "message": "Feed not found",
                }
            ),
            404,
        )

    user, error = require_admin("reprocess this episode")
    if error:
        logger.warning("[API] Reprocess: auth error for guid=%s", p_guid)
        return error
    if user and user.role != "admin":
        logger.warning(
            "[API] Reprocess: non-admin user attempted reprocess guid=%s user_id=%s role=%s",
            p_guid,
            getattr(user, "id", None),
            getattr(user, "role", None),
        )
        return (
            flask.jsonify(
                {
                    "status": "error",
                    "error_code": "REPROCESS_FORBIDDEN",
                    "message": "Only admins can reprocess episodes.",
                }
            ),
            403,
        )

    if not post.whitelisted:
        logger.info(
            "[API] Reprocess: post not whitelisted guid=%s post_id=%s",
            p_guid,
            getattr(post, "id", None),
        )
        return (
            flask.jsonify(
                {
                    "status": "error",
                    "error_code": "NOT_WHITELISTED",
                    "message": "Post not whitelisted",
                }
            ),
            400,
        )

    billing_user_id = getattr(user, "id", None)

    try:
        logger.info(
            "[API] Reprocess: cancelling jobs and clearing processing data guid=%s post_id=%s",
            p_guid,
            getattr(post, "id", None),
        )
        get_jobs_manager().cancel_post_jobs(p_guid)
        clear_post_processing_data(post)
        logger.info(
            "[API] Reprocess: starting post processing guid=%s post_id=%s",
            p_guid,
            getattr(post, "id", None),
        )
        result = get_jobs_manager().start_post_processing(
            p_guid,
            priority="interactive",
            requested_by_user_id=billing_user_id,
            billing_user_id=billing_user_id,
        )
        status_code = 200 if result.get("status") in ("started", "completed") else 400
        if result.get("status") == "started":
            result["message"] = "Post cleared and reprocessing started"
        logger.info(
            "[API] Reprocess: completed guid=%s status=%s code=%s",
            p_guid,
            result.get("status"),
            status_code,
        )
        return flask.jsonify(result), status_code
    except Exception as e:
        logger.error(f"Failed to reprocess post {p_guid}: {e}", exc_info=True)
        return (
            flask.jsonify(
                {
                    "status": "error",
                    "error_code": "REPROCESS_FAILED",
                    "message": f"Failed to reprocess post: {e!s}",
                }
            ),
            500,
        )


@post_bp.route(
    "/api/posts/<guid:p_guid>/reprocess/keep-transcript",
    methods=["POST"],
)
def api_reprocess_post_keep_transcript(p_guid: str) -> ResponseReturnValue:
    """Clear processing outputs but preserve transcript, then reprocess."""
    logger.info(
        "[API] Reprocess (keep transcript) requested for post_guid=%s",
        p_guid,
    )

    post = Post.query.filter_by(guid=p_guid).first()
    if not post:
        logger.warning(
            "[API] Reprocess (keep transcript): post not found for guid=%s", p_guid
        )
        return (
            flask.jsonify(
                {
                    "status": "error",
                    "error_code": "NOT_FOUND",
                    "message": "Post not found",
                }
            ),
            404,
        )

    feed = db.session.get(Feed, post.feed_id)
    if feed is None:
        logger.warning(
            "[API] Reprocess (keep transcript): feed not found for guid=%s feed_id=%s",
            p_guid,
            getattr(post, "feed_id", None),
        )
        return (
            flask.jsonify(
                {
                    "status": "error",
                    "error_code": "FEED_NOT_FOUND",
                    "message": "Feed not found",
                }
            ),
            404,
        )

    user, error = require_admin("reprocess this episode (keep transcript)")
    if error:
        logger.warning(
            "[API] Reprocess (keep transcript): auth error for guid=%s",
            p_guid,
        )
        return error
    if user and user.role != "admin":
        return (
            flask.jsonify(
                {
                    "status": "error",
                    "error_code": "REPROCESS_FORBIDDEN",
                    "message": "Only admins can reprocess episodes.",
                }
            ),
            403,
        )

    if not post.whitelisted:
        return (
            flask.jsonify(
                {
                    "status": "error",
                    "error_code": "NOT_WHITELISTED",
                    "message": "Post not whitelisted",
                }
            ),
            400,
        )

    transcription_manager = TranscriptionManager(
        logger=logger,
        config=runtime_config,
        db_session=db.session,
    )
    reusable_transcript_segments = transcription_manager.get_reusable_transcription(
        post
    )
    if reusable_transcript_segments is None:
        transcript_count = (
            db.session.query(TranscriptSegment.id).filter_by(post_id=post.id).count()
        )
        logger.warning(
            "[API] Reprocess (keep transcript): no reusable transcript for guid=%s "
            "post_id=%s transcript_count=%s active_whisper_model=%s",
            p_guid,
            post.id,
            transcript_count,
            transcription_manager.transcriber.model_name,
        )
        return (
            flask.jsonify(
                {
                    "status": "error",
                    "error_code": "NO_REUSABLE_TRANSCRIPT",
                    "message": (
                        "No reusable transcript found for the currently configured "
                        "transcription model. Use full reprocess instead."
                    ),
                }
            ),
            400,
        )

    billing_user_id = getattr(user, "id", None)

    try:
        logger.info(
            "[API] Reprocess (keep transcript): cancelling jobs and clearing outputs "
            "guid=%s post_id=%s",
            p_guid,
            post.id,
        )
        get_jobs_manager().cancel_post_jobs(p_guid)
        clear_post_processing_data_keep_transcript(post)

        logger.info(
            "[API] Reprocess (keep transcript): starting post processing "
            "guid=%s post_id=%s",
            p_guid,
            post.id,
        )
        result = get_jobs_manager().start_post_processing(
            p_guid,
            priority="interactive",
            requested_by_user_id=billing_user_id,
            billing_user_id=billing_user_id,
        )
        status_code = 200 if result.get("status") in ("started", "completed") else 400
        if result.get("status") == "started":
            result["message"] = "Post reprocessing started (keeping transcript)"
        logger.info(
            "[API] Reprocess (keep transcript): completed guid=%s status=%s code=%s",
            p_guid,
            result.get("status"),
            status_code,
        )
        return flask.jsonify(result), status_code
    except Exception as e:
        logger.error(
            "Failed to reprocess post (keep transcript) %s: %s",
            p_guid,
            e,
            exc_info=True,
        )
        return (
            flask.jsonify(
                {
                    "status": "error",
                    "error_code": "REPROCESS_FAILED",
                    "message": f"Failed to reprocess post (keep transcript): {e!s}",
                }
            ),
            500,
        )


@post_bp.route("/api/posts/<guid:p_guid>/status", methods=["GET"])
def api_post_status(p_guid: str) -> ResponseReturnValue:
    """Get the current processing status of a post via JobsManager."""
    result = get_jobs_manager().get_post_status(p_guid)
    status_code = (
        200
        if result.get("status") != "error"
        else (404 if result.get("error_code") == "NOT_FOUND" else 400)
    )
    return flask.jsonify(result), status_code


@post_bp.route("/api/posts/<guid:p_guid>/audio", methods=["GET"])
def api_get_post_audio(p_guid: str) -> ResponseReturnValue:
    """API endpoint to serve processed audio files with proper CORS headers."""
    current_user = getattr(g, "current_user", None)
    if current_user:
        update_user_last_active(current_user.id)

    logger.info(f"API request for audio file with GUID: {p_guid}")

    post = Post.query.filter_by(guid=p_guid).first()
    if post is None:
        logger.warning(f"Post with GUID: {p_guid} not found")
        return flask.make_response(
            jsonify({"error": "Post not found", "error_code": "NOT_FOUND"}), 404
        )

    whitelist_response = ensure_whitelisted_for_download(post, p_guid)
    if whitelist_response:
        return whitelist_response

    if not post.processed_audio_path or not Path(post.processed_audio_path).exists():
        return missing_processed_audio_response(post, p_guid)

    try:
        response = send_file(
            path_or_file=Path(post.processed_audio_path).resolve(),
            mimetype="audio/mpeg",
            as_attachment=False,
            conditional=True,
        )
        response.headers["Accept-Ranges"] = "bytes"
        return response
    except Exception as e:  # noqa: BLE001
        logger.error(f"Error serving audio file for {p_guid}: {e}")
        return flask.make_response(
            jsonify(
                {"error": "Error serving audio file", "error_code": "SERVER_ERROR"}
            ),
            500,
        )


@post_bp.route("/api/posts/<guid:p_guid>/download", methods=["GET"])
def api_download_post(p_guid: str) -> flask.Response:
    """API endpoint to download processed audio files."""
    current_user = getattr(g, "current_user", None)
    if current_user:
        update_user_last_active(current_user.id)

    logger.info(f"Request to download post with GUID: {p_guid}")
    post = Post.query.filter_by(guid=p_guid).first()
    if post is None:
        logger.warning(f"Post with GUID: {p_guid} not found")
        return flask.make_response(("Post not found", 404))

    whitelist_response = ensure_whitelisted_for_download(post, p_guid)
    if whitelist_response:
        return whitelist_response

    if not post.processed_audio_path or not Path(post.processed_audio_path).exists():
        return missing_processed_audio_response(post, p_guid)

    try:
        response = send_file(
            path_or_file=Path(post.processed_audio_path).resolve(),
            mimetype="audio/mpeg",
            as_attachment=True,
            download_name=f"{post.title}.mp3",
            conditional=True,
        )
        response.headers["Accept-Ranges"] = "bytes"
    except Exception as e:  # noqa: BLE001
        logger.error(f"Error serving file for {p_guid}: {e}")
        return flask.make_response(("Error serving file", 500))

    increment_download_count(post)
    return response


@post_bp.route("/api/posts/<guid:p_guid>/download/original", methods=["GET"])
def api_download_original_post(p_guid: str) -> flask.Response:
    """API endpoint to download original (unprocessed) audio files."""
    logger.info(f"Request to download original post with GUID: {p_guid}")
    post = Post.query.filter_by(guid=p_guid).first()
    if post is None:
        logger.warning(f"Post with GUID: {p_guid} not found")
        return flask.make_response(("Post not found", 404))

    if not post.whitelisted:
        logger.warning(f"Post: {post.title} is not whitelisted")
        return flask.make_response(("Post not whitelisted", 403))

    if (
        not post.unprocessed_audio_path
        or not Path(post.unprocessed_audio_path).exists()
    ):
        logger.warning(f"Original audio not found for post: {post.id}")
        return flask.make_response(("Original audio not found", 404))

    try:
        response = send_file(
            path_or_file=Path(post.unprocessed_audio_path).resolve(),
            mimetype="audio/mpeg",
            as_attachment=True,
            download_name=f"{post.title}_original.mp3",
        )
    except Exception as e:  # noqa: BLE001
        logger.error(f"Error serving original file for {p_guid}: {e}")
        return flask.make_response(("Error serving file", 500))

    increment_download_count(post)
    return response


# Legacy endpoints for backward compatibility
@post_bp.route("/post/<guid:p_guid>.mp3", methods=["GET"])
def download_post_legacy(p_guid: str) -> ResponseReturnValue:
    return api_get_post_audio(p_guid)


@post_bp.route("/post/<guid:p_guid>/original.mp3", methods=["GET"])
def download_original_post_legacy(p_guid: str) -> flask.Response:
    return api_download_original_post(p_guid)
