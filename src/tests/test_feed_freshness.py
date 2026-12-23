"""Writes that change a feed's XML must end the 304s its readers get (#308)."""

import datetime as dt
from collections.abc import Callable
from typing import Any
from unittest import mock

import pytest
from werkzeug.http import http_date
from werkzeug.test import TestResponse

from app.extensions import db
from app.models import Feed, Post
from app.routes.feed_routes import feed_bp
from app.runtime_config import config as runtime_config
from app.writer.actions.cleanup import (
    cleanup_missing_audio_paths_action,
    cleanup_processed_post_action,
    cleanup_processed_post_files_only_action,
    clear_post_processing_data_action,
    clear_post_processing_data_keep_transcript_action,
)
from app.writer.actions.feeds import (
    toggle_whitelist_all_for_feed_action,
    whitelist_latest_post_for_feed_action,
    whitelist_post_action,
)
from app.writer.client import writer_client

LONG_AGO = dt.datetime(2026, 1, 1)


@pytest.fixture
def only_processed_episodes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Default setup: the feed lists only whitelisted, processed episodes."""
    monkeypatch.setattr(runtime_config, "autoprocess_on_download", False)


def _make_post(**post_fields: Any) -> Post:
    feed = Feed(title="Feed", rss_url="https://example.com/feed.xml")
    db.session.add(feed)
    db.session.flush()
    post = Post(
        feed_id=feed.id,
        guid="old-episode",
        title="Old episode",
        download_url="https://example.com/old.mp3",
        release_date=dt.datetime(2020, 1, 1, tzinfo=dt.UTC),
        **post_fields,
    )
    db.session.add(post)
    feed.last_changed_at = LONG_AGO
    db.session.commit()
    return post


def _last_changed(feed_id: int) -> dt.datetime:
    db.session.expire_all()
    feed = db.session.get(Feed, feed_id)
    assert feed is not None
    return feed.last_changed_at


def _get_feed(
    app: Any, feed_id: int, headers: dict[str, str] | None = None
) -> TestResponse:
    app.testing = True
    if "feed" not in app.blueprints:
        app.register_blueprint(feed_bp)
    # The writer runs in another process; drop what this session has cached.
    db.session.expire_all()
    with mock.patch("app.routes.feed_routes._spawn_async_refresh"):
        return app.test_client().get(f"/feed/{feed_id}", headers=headers)


@pytest.mark.parametrize("validator", ["etag", "last_modified", "both"])
@pytest.mark.usefixtures("only_processed_episodes")
def test_whitelisting_an_old_episode_reaches_a_polling_reader(
    app: Any, validator: str
) -> None:
    post = _make_post(processed_audio_path="/tmp/old.mp3")
    feed_id = post.feed_id

    first = _get_feed(app, feed_id)
    assert b"old-episode" not in first.data
    headers = {}
    if validator in {"etag", "both"}:
        headers["If-None-Match"] = first.headers["ETag"]
    if validator in {"last_modified", "both"}:
        headers["If-Modified-Since"] = first.headers["Last-Modified"]
    assert _get_feed(app, feed_id, headers).status_code == 304

    result = writer_client.update("Post", post.id, {"whitelisted": True})
    assert result is not None and result.success

    second = _get_feed(app, feed_id, headers)
    assert second.status_code == 200
    assert b"old-episode" in second.data
    assert second.headers["ETag"] != first.headers["ETag"]


@pytest.mark.usefixtures("only_processed_episodes")
def test_finished_processing_reaches_a_polling_reader(app: Any) -> None:
    post = _make_post(whitelisted=True)
    first = _get_feed(app, post.feed_id)
    assert b"old-episode" not in first.data

    writer_client.update(
        "Post",
        post.id,
        {"processed_audio_path": "/tmp/old.mp3", "unprocessed_audio_path": None},
    )

    second = _get_feed(app, post.feed_id, {"If-None-Match": first.headers["ETag"]})
    assert second.status_code == 200
    assert b"old-episode" in second.data


def test_stale_etag_wins_over_same_second_if_modified_since(app: Any) -> None:
    post = _make_post()
    feed_id = post.feed_id
    first = _get_feed(app, feed_id)
    feed = db.session.get(Feed, feed_id)
    assert feed is not None
    feed.last_changed_at = LONG_AGO + dt.timedelta(milliseconds=5)
    db.session.commit()

    second = _get_feed(
        app,
        feed_id,
        {
            "If-None-Match": first.headers["ETag"],
            "If-Modified-Since": http_date(LONG_AGO),
        },
    )

    assert second.headers["Last-Modified"] == first.headers["Last-Modified"]
    assert second.status_code == 200


@pytest.mark.parametrize(
    ("action", "params", "post_fields"),
    [
        (whitelist_post_action, {"post_id": 1}, {}),
        (whitelist_latest_post_for_feed_action, {"feed_id": 1}, {}),
        (toggle_whitelist_all_for_feed_action, {"feed_id": 1, "new_status": True}, {}),
        (
            toggle_whitelist_all_for_feed_action,
            {"feed_id": 1, "new_status": False},
            {"whitelisted": True},
        ),
        (clear_post_processing_data_action, {"post_id": 1}, {}),
        (clear_post_processing_data_keep_transcript_action, {"post_id": 1}, {}),
        (cleanup_processed_post_action, {"post_id": 1}, {"whitelisted": True}),
        (
            cleanup_processed_post_files_only_action,
            {"post_id": 1},
            {"whitelisted": True},
        ),
        (
            cleanup_missing_audio_paths_action,
            {},
            {"whitelisted": True, "processed_audio_path": "/nonexistent/old.mp3"},
        ),
    ],
)
def test_actions_that_change_the_feed_bump_last_changed_at(
    app: Any,
    action: Callable[[dict[str, Any]], Any],
    params: dict[str, Any],
    post_fields: dict[str, Any],
) -> None:
    post = _make_post(**post_fields)
    assert (post.id, post.feed_id) == (1, 1)

    action(params)
    db.session.commit()

    assert _last_changed(1) > LONG_AGO


@pytest.mark.parametrize(
    ("model", "data", "bumps"),
    [
        ("Post", {"whitelisted": True}, True),
        ("Post", {"chapter_data": "{}"}, True),
        ("Post", {"whitelisted": False}, False),
        ("Post", {"unprocessed_audio_path": "/tmp/in.mp3"}, False),
        ("Feed", {"episode_title_exclude_strings": "trailer"}, True),
        ("Feed", {"ad_detection_strategy": "chapter"}, False),
    ],
)
def test_generic_updates_bump_only_when_the_feed_xml_changes(
    app: Any, model: str, data: dict[str, Any], bumps: bool
) -> None:
    post = _make_post()

    result = writer_client.update(model, 1, data)

    assert result is not None and result.success
    assert (_last_changed(post.feed_id) > LONG_AGO) is bumps


def test_whitelisting_again_or_a_missing_post_changes_nothing(app: Any) -> None:
    post = _make_post(whitelisted=True)

    assert whitelist_post_action({"post_id": post.id})["updated"] == 1
    assert whitelist_post_action({"post_id": 999})["updated"] == 0
    db.session.commit()

    assert _last_changed(post.feed_id) == LONG_AGO
