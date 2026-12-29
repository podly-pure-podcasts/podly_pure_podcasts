"""Keep an episode download open until its audio has been processed.

Podcast apps read the 202 for an unprocessed episode as a broken audio file. With
``HOLD_DOWNLOADS`` on, the feed's enclosure URL answers right away and sends the audio
once the job is done.
"""

import logging
import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import flask

from app.extensions import db
from app.jobs_manager import get_jobs_manager
from app.models import Post

logger = logging.getLogger("global_logger")

POLL_SECONDS = 10
MAX_WAIT_SECONDS = 3600
RETRY_BLOCK_SECONDS = 120
CHUNK_BYTES = 64 * 1024

# Apps drop idle connections (Audiobookshelf after 30s), so the wait trickles the padding
# of an empty ID3 tag, which players skip. One byte per poll: keep it above
# MAX_WAIT_SECONDS / POLL_SECONDS.
PADDING_BYTES = 1024
ID3_HEADER = b"ID3\x04\x00\x00" + bytes(
    [0, 0, PADDING_BYTES >> 7, PADDING_BYTES & 0x7F]
)

_lock = threading.Lock()
_active = 0
_failed_at: dict[str, float] = {}


def _applies() -> bool:
    enabled = os.environ.get("HOLD_DOWNLOADS", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    return (
        enabled
        and flask.request.method == "GET"
        and flask.request.endpoint == "post.download_post_legacy"
    )


def _acquire_slot() -> bool:
    """Take a server thread for a held download, always leaving one free."""
    global _active
    try:
        threads = int(os.environ.get("SERVER_THREADS") or 1)
    except ValueError:
        threads = 1
    with _lock:
        if _active >= threads - 1:
            return False
        _active += 1
        return True


def _release_slot() -> None:
    global _active
    with _lock:
        _active -= 1


def recent_failure_response(guid: str) -> flask.Response | None:
    """Refuse the instant retry after a failed hold, which would re-queue the job."""
    failed_at = _failed_at.get(guid)
    if not _applies() or failed_at is None:
        return None
    if time.monotonic() - failed_at >= RETRY_BLOCK_SECONDS:
        _failed_at.pop(guid, None)
        return None
    return flask.make_response(("Processing failed, try again later", 502))


def hold_download(post: Post) -> flask.Response | None:
    """Return a response that waits for the queued job, or None to answer as usual."""
    if not _applies():
        return None
    if not _acquire_slot():
        logger.warning(
            "Not holding the download of post %s: no spare server thread, "
            "raise SERVER_THREADS",
            post.id,
        )
        return None
    app = flask.current_app._get_current_object()  # type: ignore[attr-defined]
    response = flask.Response(
        _audio_when_ready(app, post.id, post.guid), mimetype="audio/mpeg"
    )
    # Runs even if the client leaves before the first byte, unlike a finally block in
    # a generator that never started.
    response.call_on_close(_release_slot)
    return response


def _audio_when_ready(app: flask.Flask, post_id: int, guid: str) -> Iterator[bytes]:
    deadline = time.monotonic() + MAX_WAIT_SECONDS
    padding = PADDING_BYTES
    status = None
    yield ID3_HEADER
    while time.monotonic() < deadline:
        time.sleep(POLL_SECONDS)
        yield b"\0"
        padding -= 1
        status = get_jobs_manager().get_post_status(guid).get("status")
        if status not in {"pending", "running"}:
            break

    if status in {"completed", "skipped"}:
        with app.app_context():
            post = db.session.get(Post, post_id)
            audio_path = post.processed_audio_path if post else None
        if audio_path and Path(audio_path).exists():
            yield bytes(padding)
            with Path(audio_path).open("rb") as audio:
                while chunk := audio.read(CHUNK_BYTES):
                    yield chunk
            return

    # The 200 is already sent, so ending without audio is what tells the app it failed.
    _failed_at[guid] = time.monotonic()
    logger.warning("Held download of post %s ended without audio: %s", post_id, status)
