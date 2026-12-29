import datetime
import json
from types import SimpleNamespace
from unittest import mock
from urllib.parse import quote

import pytest
from flask import g
from sqlalchemy import event

from app.extensions import db
from app.models import Feed, ModelCall, Post, TranscriptSegment, User
from app.routes.main_routes import main_bp
from app.routes.post_routes import post_bp
from app.runtime_config import config as runtime_config
from shared.config import LocalWhisperConfig


def _encoded_guid(guid: str) -> str:
    return quote(guid, safe="")


def test_processing_estimate_accepts_guid_with_slashes(app):
    app.testing = True
    app.register_blueprint(post_bp)

    with app.app_context():
        feed = Feed(title="Slash GUID Feed", rss_url="https://example.com/feed.xml")
        db.session.add(feed)
        db.session.commit()

        post = Post(
            feed_id=feed.id,
            guid="tag:audioboom.com,2026-03-26:/posts/8879470",
            download_url="https://example.com/audio.mp3",
            title="Slash GUID Episode",
            duration=1800,
            whitelisted=True,
        )
        db.session.add(post)
        db.session.commit()
        guid = post.guid

    response = app.test_client().get(
        f"/api/posts/{_encoded_guid(guid)}/processing-estimate"
    )

    assert response.status_code == 200
    payload = response.get_json()
    assert payload is not None
    assert payload["post_guid"] == guid
    assert payload["estimated_minutes"] == 30.0


def test_process_post_accepts_guid_with_slashes(app):
    app.testing = True
    app.register_blueprint(post_bp)

    with app.app_context():
        feed = Feed(title="Slash GUID Feed", rss_url="https://example.com/feed.xml")
        db.session.add(feed)
        db.session.commit()

        post = Post(
            feed_id=feed.id,
            guid="tag:audioboom.com,2026-03-26:/posts/8879470",
            download_url="https://example.com/audio.mp3",
            title="Slash GUID Episode",
            whitelisted=True,
        )
        db.session.add(post)
        db.session.commit()
        guid = post.guid

    with mock.patch("app.routes.post_routes.get_jobs_manager") as mock_mgr:
        mock_mgr.return_value.start_post_processing.return_value = {
            "status": "started",
            "job_id": "job-123",
            "message": "ok",
        }

        response = app.test_client().post(f"/api/posts/{_encoded_guid(guid)}/process")

    assert response.status_code == 200
    payload = response.get_json()
    assert payload is not None
    assert payload["status"] == "started"
    mock_mgr.return_value.start_post_processing.assert_called_once_with(
        guid,
        priority="interactive",
        requested_by_user_id=None,
        billing_user_id=None,
    )


def test_stream_route_accepts_guid_with_slashes(app, tmp_path):
    app.testing = True
    app.register_blueprint(post_bp)

    with app.app_context():
        feed = Feed(title="Slash GUID Feed", rss_url="https://example.com/feed.xml")
        db.session.add(feed)
        db.session.commit()

        processed_audio = tmp_path / "processed.mp3"
        processed_audio.write_bytes(b"processed audio")

        post = Post(
            feed_id=feed.id,
            guid="tag:audioboom.com,2026-03-26:/posts/8879470",
            download_url="https://example.com/audio.mp3",
            title="Slash GUID Episode",
            whitelisted=True,
            processed_audio_path=str(processed_audio),
        )
        db.session.add(post)
        db.session.commit()
        guid = post.guid

    response = app.test_client().get(f"/post/{_encoded_guid(guid)}.mp3")
    assert response.status_code == 200
    assert response.data == b"processed audio"


@pytest.mark.parametrize(
    "path_template",
    [
        "/post/{}.mp3",
        "/post/{}/original.mp3",
        "/api/posts/{}/audio",
        "/api/posts/{}/download",
        "/api/posts/{}/download/original",
    ],
)
def test_audio_routes_accept_guid_with_leading_slash(app, tmp_path, path_template):
    app.testing = True
    app.register_blueprint(main_bp)
    app.register_blueprint(post_bp)

    with app.app_context():
        feed = Feed(title="Leading Slash Feed", rss_url="https://example.com/feed.xml")
        db.session.add(feed)
        db.session.commit()

        audio = tmp_path / "episode.mp3"
        audio.write_bytes(b"episode audio")

        post = Post(
            feed_id=feed.id,
            guid="/1bd30f60cdaaadfd788316adf206cabc",
            download_url="https://example.com/audio.mp3",
            title="Leading Slash Episode",
            whitelisted=True,
            processed_audio_path=str(audio),
            unprocessed_audio_path=str(audio),
        )
        db.session.add(post)
        db.session.commit()
        guid = post.guid

    with mock.patch("app.routes.post_routes.increment_download_count"):
        response = app.test_client().get(path_template.format(_encoded_guid(guid)))

    assert response.status_code == 200
    assert response.mimetype == "audio/mpeg"
    assert response.data == b"episode audio"


def test_download_endpoints_increment_counter(app, tmp_path):
    """Ensure both processed and original downloads increment the counter."""
    app.testing = True
    app.register_blueprint(post_bp)

    with app.app_context():
        feed = Feed(title="Test Feed", rss_url="https://example.com/feed.xml")
        db.session.add(feed)
        db.session.commit()

        processed_audio = tmp_path / "processed.mp3"
        processed_audio.write_bytes(b"processed audio")

        original_audio = tmp_path / "original.mp3"
        original_audio.write_bytes(b"original audio")

        post = Post(
            feed_id=feed.id,
            guid="test-guid",
            download_url="https://example.com/audio.mp3",
            title="Test Episode",
            processed_audio_path=str(processed_audio),
            unprocessed_audio_path=str(original_audio),
            whitelisted=True,
        )
        db.session.add(post)
        db.session.commit()

        client = app.test_client()

        # Mock writer_client to simulate DB update
        with mock.patch("app.routes.post_utils.writer_client") as mock_writer:

            def side_effect(action, params, wait=False):
                if action == "increment_download_count":
                    post_id = params["post_id"]
                    Post.query.filter_by(id=post_id).update(
                        {Post.download_count: (Post.download_count or 0) + 1}
                    )
                    db.session.commit()

            mock_writer.action.side_effect = side_effect

            response = client.get(f"/api/posts/{post.guid}/download")
            assert response.status_code == 200
            db.session.refresh(post)
            assert post.download_count == 1

            response = client.get(f"/api/posts/{post.guid}/download/original")
            assert response.status_code == 200
            db.session.refresh(post)
            assert post.download_count == 2


def test_audio_endpoint_supports_range_requests(app, tmp_path):
    app.testing = True
    app.register_blueprint(post_bp)

    with app.app_context():
        feed = Feed(title="Test Feed", rss_url="https://example.com/feed.xml")
        db.session.add(feed)
        db.session.commit()

        processed_audio = tmp_path / "processed.mp3"
        processed_audio.write_bytes(b"processed audio")

        post = Post(
            feed_id=feed.id,
            guid="stream-guid",
            download_url="https://example.com/audio.mp3",
            title="Stream Episode",
            processed_audio_path=str(processed_audio),
            whitelisted=True,
        )
        db.session.add(post)
        db.session.commit()
        post_guid = post.guid

    client = app.test_client()
    response = client.get(
        f"/api/posts/{post_guid}/audio",
        headers={"Range": "bytes=0-8"},
    )

    assert response.status_code == 206
    assert response.data == b"processed"
    assert response.headers["Accept-Ranges"] == "bytes"
    assert "attachment" not in response.headers.get("Content-Disposition", "").lower()


def test_audio_triggers_processing_when_enabled(app):
    """Start processing when streamed audio is missing and toggle is enabled."""
    app.testing = True
    app.register_blueprint(post_bp)

    with app.app_context():
        feed = Feed(title="Test Feed", rss_url="https://example.com/feed.xml")
        db.session.add(feed)
        db.session.commit()

        post = Post(
            feed_id=feed.id,
            guid="missing-stream-guid",
            download_url="https://example.com/audio.mp3",
            title="Missing Stream Audio",
            whitelisted=True,
        )
        db.session.add(post)
        db.session.commit()
        post_guid = post.guid

    client = app.test_client()
    original_flag = runtime_config.autoprocess_on_download
    runtime_config.autoprocess_on_download = True
    try:
        with mock.patch("app.routes.post_utils.get_jobs_manager") as mock_mgr:
            mock_mgr.return_value.start_post_processing.return_value = {
                "status": "started",
                "job_id": "job-stream-123",
            }
            response = client.get(f"/post/{post_guid}.mp3")
            assert response.status_code == 202
            payload = response.get_json()
            assert payload["status"] == "started"
            mock_mgr.return_value.start_post_processing.assert_called_once_with(
                post_guid,
                priority="download",
                requested_by_user_id=None,
                billing_user_id=None,
            )
    finally:
        runtime_config.autoprocess_on_download = original_flag


def test_audio_auto_whitelists_post(app, tmp_path):
    """Inline audio request should whitelist the post automatically."""
    app.testing = True
    app.register_blueprint(post_bp)

    with app.app_context():
        feed = Feed(title="Test Feed", rss_url="https://example.com/feed.xml")
        db.session.add(feed)
        db.session.commit()

        processed_audio = tmp_path / "processed.mp3"
        processed_audio.write_bytes(b"processed audio")

        post = Post(
            feed_id=feed.id,
            guid="stream-auto-whitelist-guid",
            download_url="https://example.com/audio.mp3",
            title="Auto Whitelist Stream Episode",
            processed_audio_path=str(processed_audio),
            whitelisted=False,
        )
        db.session.add(post)
        db.session.commit()
        post_guid = post.guid
        post_id = post.id

    client = app.test_client()

    original_flag = runtime_config.autoprocess_on_download
    runtime_config.autoprocess_on_download = True
    try:
        with mock.patch("app.routes.post_utils.writer_client") as mock_writer:
            mock_writer.action.return_value = SimpleNamespace(success=True, data=None)
            response = client.get(f"/post/{post_guid}.mp3")
            assert response.status_code == 200
            mock_writer.action.assert_called_once_with(
                "whitelist_post",
                {"post_id": post_id},
                wait=True,
            )
    finally:
        runtime_config.autoprocess_on_download = original_flag


def test_download_triggers_processing_when_enabled(app):
    """Start processing when processed audio is missing and toggle is enabled."""
    app.testing = True
    app.register_blueprint(post_bp)

    with app.app_context():
        feed = Feed(title="Test Feed", rss_url="https://example.com/feed.xml")
        db.session.add(feed)
        db.session.commit()

        post = Post(
            feed_id=feed.id,
            guid="missing-audio-guid",
            download_url="https://example.com/audio.mp3",
            title="Missing Audio",
            whitelisted=True,
        )
        db.session.add(post)
        db.session.commit()
        post_guid = post.guid

    client = app.test_client()
    original_flag = runtime_config.autoprocess_on_download
    runtime_config.autoprocess_on_download = True
    try:
        with mock.patch("app.routes.post_utils.get_jobs_manager") as mock_mgr:
            mock_mgr.return_value.start_post_processing.return_value = {
                "status": "started",
                "job_id": "job-123",
            }
            response = client.get(f"/api/posts/{post_guid}/download")
            assert response.status_code == 202
            payload = response.get_json()
            assert payload["status"] == "started"
            mock_mgr.return_value.start_post_processing.assert_called_once_with(
                post_guid,
                priority="download",
                requested_by_user_id=None,
                billing_user_id=None,
            )
    finally:
        runtime_config.autoprocess_on_download = original_flag


def test_download_missing_audio_returns_404_when_disabled(app):
    """Keep existing 404 behavior when toggle is off."""
    app.testing = True
    app.register_blueprint(post_bp)

    with app.app_context():
        feed = Feed(title="Test Feed", rss_url="https://example.com/feed.xml")
        db.session.add(feed)
        db.session.commit()

        post = Post(
            feed_id=feed.id,
            guid="missing-audio-404",
            download_url="https://example.com/audio.mp3",
            title="Missing Audio",
            whitelisted=True,
        )
        db.session.add(post)
        db.session.commit()
        post_guid = post.guid

    client = app.test_client()
    original_flag = runtime_config.autoprocess_on_download
    runtime_config.autoprocess_on_download = False
    try:
        with mock.patch("app.routes.post_utils.get_jobs_manager") as mock_mgr:
            response = client.get(f"/api/posts/{post_guid}/download")
            assert response.status_code == 404
            mock_mgr.return_value.start_post_processing.assert_not_called()
    finally:
        runtime_config.autoprocess_on_download = original_flag


def test_download_auto_whitelists_post(app, tmp_path):
    """Download request should whitelist the post automatically."""
    app.testing = True
    app.register_blueprint(post_bp)

    with app.app_context():
        feed = Feed(title="Test Feed", rss_url="https://example.com/feed.xml")
        db.session.add(feed)
        db.session.commit()

        processed_audio = tmp_path / "processed.mp3"
        processed_audio.write_bytes(b"processed audio")

        post = Post(
            feed_id=feed.id,
            guid="auto-whitelist-guid",
            download_url="https://example.com/audio.mp3",
            title="Auto Whitelist Episode",
            processed_audio_path=str(processed_audio),
            whitelisted=False,
        )
        db.session.add(post)
        db.session.commit()
        post_guid = post.guid
        post_id = post.id

    client = app.test_client()

    original_flag = runtime_config.autoprocess_on_download
    runtime_config.autoprocess_on_download = True

    with mock.patch("app.routes.post_utils.writer_client") as mock_writer:
        mock_writer.action.return_value = SimpleNamespace(success=True, data=None)
        response = client.get(f"/api/posts/{post_guid}/download")
        assert response.status_code == 200
        mock_writer.action.assert_has_calls(
            [
                mock.call("whitelist_post", {"post_id": post_id}, wait=True),
                mock.call("increment_download_count", {"post_id": post_id}, wait=False),
            ]
        )
    runtime_config.autoprocess_on_download = original_flag


def test_download_rejects_when_not_whitelisted_and_toggle_off(app):
    """Ensure download is forbidden when not whitelisted and auto-process toggle is off."""
    app.testing = True
    app.register_blueprint(post_bp)

    with app.app_context():
        feed = Feed(title="Test Feed", rss_url="https://example.com/feed.xml")
        db.session.add(feed)
        db.session.commit()

        post = Post(
            feed_id=feed.id,
            guid="no-autoprocess-whitelist",
            download_url="https://example.com/audio.mp3",
            title="No Auto",
            whitelisted=False,
        )
        db.session.add(post)
        db.session.commit()
        post_guid = post.guid

    client = app.test_client()
    original_flag = runtime_config.autoprocess_on_download
    runtime_config.autoprocess_on_download = False
    try:
        response = client.get(f"/api/posts/{post_guid}/download")
        assert response.status_code == 403
    finally:
        runtime_config.autoprocess_on_download = original_flag


def test_toggle_whitelist_all_requires_admin(app):
    """Ensure bulk whitelist actions are limited to admins."""
    app.testing = True
    app.register_blueprint(post_bp)
    app.config["AUTH_SETTINGS"] = SimpleNamespace(require_auth=True)

    with app.app_context():
        admin_user = User(username="admin", password_hash="hash", role="admin")
        regular_user = User(username="user", password_hash="hash", role="user")
        feed = Feed(title="Admin Feed", rss_url="https://example.com/feed.xml")
        db.session.add_all([admin_user, regular_user, feed])
        db.session.commit()

        posts = [
            Post(
                feed_id=feed.id,
                guid=f"guid-{idx}",
                download_url=f"https://example.com/{idx}.mp3",
                title=f"Episode {idx}",
                whitelisted=False,
            )
            for idx in range(2)
        ]
        db.session.add_all(posts)
        db.session.commit()

        admin_id = admin_user.id
        regular_id = regular_user.id
        feed_id = feed.id

    current_user = {"id": admin_id}

    @app.before_request
    def _mock_auth() -> None:
        g.current_user = SimpleNamespace(id=current_user["id"])

    client = app.test_client()
    current_user["id"] = regular_id
    response = client.post(f"/api/feeds/{feed_id}/toggle-whitelist-all")
    assert response.status_code == 403
    assert response.get_json()["error"].startswith("Only admins")

    current_user["id"] = admin_id
    response = client.post(f"/api/feeds/{feed_id}/toggle-whitelist-all")
    assert response.status_code == 200
    with app.app_context():
        whitelisted = Post.query.filter_by(feed_id=feed_id, whitelisted=True).count()
        assert whitelisted == 2


def test_feed_posts_pagination_and_filtering(app):
    """Feed posts endpoint should paginate and support whitelisted filter."""

    app.testing = True
    app.register_blueprint(post_bp)

    with app.app_context():
        feed = Feed(title="Paged Feed", rss_url="https://example.com/feed.xml")
        db.session.add(feed)
        db.session.commit()

        base_date = datetime.date(2024, 1, 1)
        posts = []
        # Create 30 posts with descending dates; even ones whitelisted.
        for idx in range(30):
            post = Post(
                feed_id=feed.id,
                guid=f"guid-{idx}",
                download_url=f"https://example.com/{idx}.mp3",
                title=f"Episode {idx}",
                release_date=base_date + datetime.timedelta(days=idx),
                whitelisted=(idx % 2 == 0),
            )
            posts.append(post)

        db.session.add_all(posts)
        db.session.commit()

        client = app.test_client()

        # Default page (1) should return 25 items ordered newest-first
        response = client.get(f"/api/feeds/{feed.id}/posts")
        assert response.status_code == 200
        data = response.get_json()
        assert data["page"] == 1
        assert data["page_size"] == 25
        assert data["total"] == 30
        assert data["total_pages"] == 2
        assert len(data["items"]) == 25
        # First item should be newest (idx 29)
        assert data["items"][0]["guid"] == "guid-29"
        # Last item on page 1 should be idx 5 (25 items: 29..5)
        assert data["items"][-1]["guid"] == "guid-5"

        # Page 2 should return remaining 5
        response = client.get(f"/api/feeds/{feed.id}/posts", query_string={"page": 2})
        assert response.status_code == 200
        data_page_2 = response.get_json()
        assert data_page_2["page"] == 2
        assert len(data_page_2["items"]) == 5
        # Items should be 4..0
        assert {item["guid"] for item in data_page_2["items"]} == {
            "guid-4",
            "guid-3",
            "guid-2",
            "guid-1",
            "guid-0",
        }

        # Whitelisted filter should only return whitelisted posts (15 total)
        response = client.get(
            f"/api/feeds/{feed.id}/posts",
            query_string={"whitelisted_only": "true"},
        )
        assert response.status_code == 200
        filtered = response.get_json()
        assert filtered["total"] == 15
        assert filtered["whitelisted_total"] == 15
        assert all(item["whitelisted"] for item in filtered["items"])


def test_feed_posts_include_podly_description_html(app):
    app.testing = True
    app.register_blueprint(post_bp)

    with app.app_context():
        feed = Feed(title="Chapter Feed", rss_url="https://example.com/feed.xml")
        db.session.add(feed)
        db.session.commit()

        post = Post(
            feed_id=feed.id,
            guid="chapter-guid",
            download_url="https://example.com/chapter.mp3",
            title="Episode With Chapters",
            description="<p>Original episode description</p>",
            chapter_data=json.dumps(
                {
                    "chapters_for_output": [
                        {"start_time": 0.0, "title": "Intro"},
                        {"start_time": 485.0, "title": "Gold mission"},
                    ]
                }
            ),
        )
        db.session.add(post)
        db.session.commit()

        client = app.test_client()
        response = client.get(f"/api/feeds/{feed.id}/posts")

    assert response.status_code == 200
    data = response.get_json()
    assert data is not None
    item = data["items"][0]
    assert item["description"] == "<p>Original episode description</p>"
    assert "Original episode description" in item["podly_description_html"]
    assert "Podly Chapters" in item["podly_description_html"]
    assert "<li>00:00 Intro</li>" in item["podly_description_html"]
    assert "<li>08:05 Gold mission</li>" in item["podly_description_html"]
    assert "Podly Post JSON" not in item["podly_description_html"]


def test_reprocess_keep_transcript_accepts_local_whisper_model_call(app):
    app.testing = True
    app.register_blueprint(post_bp)
    original_whisper = runtime_config.whisper
    runtime_config.whisper = LocalWhisperConfig(model="base.en")

    try:
        with app.app_context():
            feed = Feed(
                title="Local Whisper Feed", rss_url="https://example.com/feed.xml"
            )
            db.session.add(feed)
            db.session.commit()

            post = Post(
                feed_id=feed.id,
                guid="local-whisper-guid",
                download_url="https://example.com/audio.mp3",
                title="Local Whisper Episode",
                whitelisted=True,
            )
            db.session.add(post)
            db.session.commit()

            db.session.add(
                TranscriptSegment(
                    post_id=post.id,
                    sequence_num=0,
                    start_time=0.0,
                    end_time=5.0,
                    text="hello",
                )
            )
            db.session.add(
                ModelCall(
                    post_id=post.id,
                    first_segment_sequence_num=0,
                    last_segment_sequence_num=0,
                    model_name="local_base.en",
                    prompt="Whisper transcription job",
                    status="success",
                    language="en",
                )
            )
            db.session.commit()
            guid = post.guid

        client = app.test_client()

        with (
            mock.patch("app.routes.post_routes.get_jobs_manager") as mock_mgr,
            mock.patch(
                "app.routes.post_routes.clear_post_processing_data_keep_transcript"
            ) as clear_mock,
        ):
            mock_mgr.return_value.start_post_processing.return_value = {
                "status": "started",
                "job_id": "job-123",
                "message": "ok",
            }

            response = client.post(f"/api/posts/{guid}/reprocess/keep-transcript")

        assert response.status_code == 200
        payload = response.get_json()
        assert payload is not None
        assert payload["status"] == "started"
        clear_mock.assert_called_once()
    finally:
        runtime_config.whisper = original_whisper


def test_reprocess_keep_transcript_rejects_transcript_for_old_whisper_model(app):
    app.testing = True
    app.register_blueprint(post_bp)

    with app.app_context():
        feed = Feed(title="Local Whisper Feed", rss_url="https://example.com/feed.xml")
        db.session.add(feed)
        db.session.commit()

        post = Post(
            feed_id=feed.id,
            guid="mismatched-whisper-guid",
            download_url="https://example.com/audio.mp3",
            title="Mismatched Whisper Episode",
            whitelisted=True,
        )
        db.session.add(post)
        db.session.commit()

        db.session.add(
            TranscriptSegment(
                post_id=post.id,
                sequence_num=0,
                start_time=0.0,
                end_time=5.0,
                text="hello",
            )
        )
        db.session.add(
            ModelCall(
                post_id=post.id,
                first_segment_sequence_num=0,
                last_segment_sequence_num=0,
                model_name="local_base.en",
                prompt="Whisper transcription job",
                status="success",
            )
        )
        db.session.commit()
        guid = post.guid

    client = app.test_client()
    original_whisper = runtime_config.whisper
    runtime_config.whisper = LocalWhisperConfig(model="small.en")

    try:
        with mock.patch(
            "app.routes.post_routes.clear_post_processing_data_keep_transcript"
        ) as clear_mock:
            response = client.post(f"/api/posts/{guid}/reprocess/keep-transcript")
    finally:
        runtime_config.whisper = original_whisper

    assert response.status_code == 400
    payload = response.get_json()
    assert payload is not None
    assert payload["error_code"] == "NO_REUSABLE_TRANSCRIPT"
    clear_mock.assert_not_called()


def test_post_stats_omits_debug_info_when_disabled(app):
    app.testing = True
    app.register_blueprint(post_bp)

    with app.app_context():
        feed = Feed(title="Stats Feed", rss_url="https://example.com/feed.xml")
        db.session.add(feed)
        db.session.commit()

        post = Post(
            feed_id=feed.id,
            guid="stats-no-debug-guid",
            download_url="https://example.com/audio.mp3",
            title="Stats Episode",
            whitelisted=True,
        )
        db.session.add(post)
        db.session.commit()
        guid = post.guid

    client = app.test_client()

    with mock.patch.dict("os.environ", {"PODLY_STATS_DEBUG": "false"}, clear=False):
        response = client.get(f"/api/posts/{guid}/stats")

    assert response.status_code == 200
    payload = response.get_json()
    assert payload is not None
    assert "debug_info" not in payload


def test_post_stats_includes_estimated_cost_for_admin(app):
    app.testing = True
    app.register_blueprint(post_bp)

    @app.before_request
    def _set_admin_user() -> None:
        g.current_user = SimpleNamespace(id=1, role="admin")

    with app.app_context():
        user = User(id=1, username="admin", password_hash="hash", role="admin")
        feed = Feed(title="Stats Cost Feed", rss_url="https://example.com/feed.xml")
        db.session.add_all([user, feed])
        db.session.flush()
        post = Post(
            feed_id=feed.id,
            guid="stats-cost-admin-guid",
            download_url="https://example.com/audio.mp3",
            title="Stats Cost Episode",
            whitelisted=True,
        )
        db.session.add(post)
        db.session.flush()
        db.session.add(
            ModelCall(
                post_id=post.id,
                first_segment_sequence_num=0,
                last_segment_sequence_num=1,
                model_name="gpt-4o-mini",
                prompt="classify",
                status="success",
                prompt_tokens=1_000_000,
                cached_prompt_tokens=500_000,
                completion_tokens=250_000,
                # The writer is responsible for populating this column at
                # finalize time. Set it directly here so we test the stats
                # endpoint's read-path (which must NOT import litellm)
                # rather than the writer's compute-path.
                estimated_cost_usd=0.3375,
            )
        )
        db.session.commit()
        guid = post.guid

    with mock.patch(
        "app.config_store.read_combined",
        return_value={"app": {"whisper_cost_rate_per_hour": 0.04}},
    ):
        response = app.test_client().get(f"/api/posts/{guid}/stats")

    assert response.status_code == 200
    payload = response.get_json()
    assert payload is not None
    # LLM-only post (no whisper rows) → total equals the persisted
    # ModelCall.estimated_cost_usd.
    assert payload["processing_stats"]["estimated_cost"] == 0.3375


def test_post_stats_omits_estimated_cost_for_non_admin(app):
    app.testing = True
    app.register_blueprint(post_bp)

    @app.before_request
    def _set_regular_user() -> None:
        g.current_user = SimpleNamespace(id=1, role="user")

    with app.app_context():
        user = User(id=1, username="user", password_hash="hash", role="user")
        feed = Feed(title="Stats Cost Feed", rss_url="https://example.com/feed.xml")
        db.session.add_all([user, feed])
        db.session.flush()
        post = Post(
            feed_id=feed.id,
            guid="stats-cost-user-guid",
            download_url="https://example.com/audio.mp3",
            title="Stats Cost Episode",
            whitelisted=True,
        )
        db.session.add(post)
        db.session.flush()
        db.session.add(
            ModelCall(
                post_id=post.id,
                first_segment_sequence_num=0,
                last_segment_sequence_num=1,
                model_name="gpt-4o-mini",
                prompt="classify",
                status="success",
                prompt_tokens=1_000_000,
                cached_prompt_tokens=500_000,
                completion_tokens=250_000,
            )
        )
        db.session.commit()
        guid = post.guid

    response = app.test_client().get(f"/api/posts/{guid}/stats")

    assert response.status_code == 200
    payload = response.get_json()
    assert payload is not None
    assert "estimated_cost" not in payload["processing_stats"]


def test_post_stats_estimated_cost_includes_whisper_rate(app):
    """Admin per-episode total = LLM cost + Whisper rate * full audio hours."""
    app.testing = True
    app.register_blueprint(post_bp)

    @app.before_request
    def _set_admin_user() -> None:
        g.current_user = SimpleNamespace(id=1, role="admin")

    with app.app_context():
        user = User(id=1, username="admin2", password_hash="hash", role="admin")
        feed = Feed(title="Stats Cost Feed", rss_url="https://example.com/feed.xml")
        db.session.add_all([user, feed])
        db.session.flush()
        post = Post(
            feed_id=feed.id,
            guid="stats-cost-whisper-guid",
            download_url="https://example.com/audio.mp3",
            title="Stats Cost Episode",
            whitelisted=True,
            duration=3000.0,  # processed length after ad cuts
        )
        db.session.add(post)
        db.session.flush()
        db.session.add(
            TranscriptSegment(
                post_id=post.id, sequence_num=0, start_time=0, end_time=3600, text="x"
            )
        )
        db.session.add_all(
            [
                ModelCall(
                    post_id=post.id,
                    first_segment_sequence_num=0,
                    last_segment_sequence_num=1,
                    model_name="gpt-4o-mini",
                    prompt="classify",
                    status="success",
                    estimated_cost_usd=0.3375,
                ),
                ModelCall(
                    post_id=post.id,
                    first_segment_sequence_num=0,
                    last_segment_sequence_num=-1,
                    model_name="whisper-large-v3-turbo",
                    prompt="Whisper transcription job",
                    status="success",
                ),
            ]
        )
        db.session.commit()
        guid = post.guid

    with mock.patch(
        "app.config_store.read_combined",
        return_value={"app": {"whisper_cost_rate_per_hour": 0.04}},
    ):
        response = app.test_client().get(f"/api/posts/{guid}/stats")

    assert response.status_code == 200
    payload = response.get_json()
    assert payload is not None
    assert payload["processing_stats"]["estimated_cost"] == 0.3775

    calls_by_model = {c["model_name"]: c for c in payload["model_calls"]}
    assert calls_by_model["gpt-4o-mini"]["estimated_cost_usd"] == 0.3375
    assert calls_by_model["whisper-large-v3-turbo"]["estimated_cost_usd"] == 0.04


def test_post_stats_include_chapters_for_chapter_insert_strategy(app):
    app.testing = True
    app.register_blueprint(post_bp)

    with app.app_context():
        feed = Feed(
            title="Chapter Insert Feed",
            rss_url="https://example.com/feed.xml",
            ad_detection_strategy="chapter_insert",
        )
        db.session.add(feed)
        db.session.commit()

        post = Post(
            feed_id=feed.id,
            guid="chapter-insert-stats-guid",
            download_url="https://example.com/audio.mp3",
            title="Chapter Insert Episode",
            processed_audio_path="/tmp/chapter-insert-output.mp3",
            chapter_data=json.dumps(
                {
                    "chapter_source": "description",
                    "chapters_for_output": [
                        {
                            "title": "Intro",
                            "start_time": 0.0,
                            "end_time": 12.5,
                        },
                        {
                            "title": "Main Topic",
                            "start_time": 12.5,
                            "end_time": 30.0,
                        },
                    ],
                }
            ),
            whitelisted=True,
        )
        db.session.add(post)
        db.session.commit()
        guid = post.guid

    client = app.test_client()
    response = client.get(f"/api/posts/{guid}/stats")

    assert response.status_code == 200
    payload = response.get_json()
    assert payload is not None
    assert payload["ad_detection_strategy"] == "chapter_insert"
    assert payload["chapters"]["total_chapters"] == 2
    assert payload["chapters"]["chapters_kept"] == 2
    assert payload["chapters"]["chapters_removed"] == 0
    assert payload["chapters"]["chapters"] == [
        {
            "title": "Intro",
            "start_time": 0.0,
            "end_time": 12.5,
            "label": "content",
        },
        {
            "title": "Main Topic",
            "start_time": 12.5,
            "end_time": 30.0,
            "label": "content",
        },
    ]


def test_post_stats_includes_debug_info_when_enabled(app, tmp_path):
    app.testing = True
    app.register_blueprint(post_bp)

    processed_audio = tmp_path / "processed.mp3"
    processed_audio_bytes = b"processed-audio-bytes"
    processed_audio.write_bytes(processed_audio_bytes)

    unprocessed_audio = tmp_path / "unprocessed.mp3"
    unprocessed_audio_bytes = b"unprocessed-audio-bytes"
    unprocessed_audio.write_bytes(unprocessed_audio_bytes)

    with app.app_context():
        feed = Feed(title="Stats Feed", rss_url="https://example.com/feed.xml")
        db.session.add(feed)
        db.session.commit()

        post = Post(
            feed_id=feed.id,
            guid="stats-debug-guid",
            download_url="https://example.com/audio.mp3",
            title="Stats Episode",
            processed_audio_path=str(processed_audio),
            unprocessed_audio_path=str(unprocessed_audio),
            whitelisted=True,
        )
        db.session.add(post)
        db.session.commit()
        guid = post.guid

    client = app.test_client()

    with mock.patch.dict("os.environ", {"PODLY_STATS_DEBUG": "true"}, clear=False):
        response = client.get(f"/api/posts/{guid}/stats")

    assert response.status_code == 200
    payload = response.get_json()
    assert payload is not None

    debug_info = payload["debug_info"]
    assert debug_info["guid"] == "stats-debug-guid"
    assert debug_info["download_url"] == "https://example.com/audio.mp3"

    processed_info = debug_info["processed_audio"]
    assert processed_info["path"] == str(processed_audio)
    assert processed_info["exists"] is True
    assert processed_info["is_file"] is True
    assert processed_info["size_bytes"] == len(processed_audio_bytes)

    unprocessed_info = debug_info["unprocessed_audio"]
    assert unprocessed_info["path"] == str(unprocessed_audio)
    assert unprocessed_info["exists"] is True
    assert unprocessed_info["is_file"] is True
    assert unprocessed_info["size_bytes"] == len(unprocessed_audio_bytes)

    candidates = debug_info["processed_audio_path_candidates"]
    assert any(
        c["path"] == str(processed_audio.resolve()) and c["exists"] is True
        for c in candidates
    )


@pytest.mark.parametrize(
    "initial_statuses", [[], [False, False], [True, False], [True, True]]
)
def test_toggle_whitelist_all_does_not_load_post_entities(app, initial_statuses):
    app.testing = True
    app.register_blueprint(post_bp)
    feed = Feed(title="Bulk Feed", rss_url="https://example.com/bulk.xml")
    other_feed = Feed(title="Other Feed", rss_url="https://example.com/other.xml")
    db.session.add_all([feed, other_feed])
    db.session.flush()
    feed_id, other_id = feed.id, other_feed.id
    db.session.add_all(
        [
            Post(
                feed_id=feed_id,
                guid=f"bulk-{index}",
                title=f"Episode {index}",
                download_url=f"https://example.com/{index}.mp3",
                whitelisted=status,
            )
            for index, status in enumerate(initial_statuses)
        ]
    )
    db.session.add(
        Post(
            feed_id=other_id,
            guid="other",
            title="Other Episode",
            download_url="https://example.com/other.mp3",
            whitelisted=False,
        )
    )
    db.session.commit()
    db.session.remove()

    loaded_posts = []

    def record_post_load(post, context):
        loaded_posts.append(post.id)

    event.listen(Post, "load", record_post_load)
    try:
        response = app.test_client().post(f"/api/feeds/{feed_id}/toggle-whitelist-all")
    finally:
        event.remove(Post, "load", record_post_load)

    assert response.status_code == 200
    assert loaded_posts == []
    payload = response.get_json()
    assert payload["total_count"] == len(initial_statuses)
    if not initial_statuses:
        assert payload["message"] == "No posts found in this feed"
        assert payload["whitelisted_count"] == 0
    else:
        expected_status = not all(initial_statuses)
        assert payload["all_whitelisted"] is expected_status
        assert payload["updated_count"] == len(initial_statuses)
        assert payload["whitelisted_count"] == (
            len(initial_statuses) if expected_status else 0
        )
        assert Post.query.filter_by(
            feed_id=feed_id, whitelisted=expected_status
        ).count() == len(initial_statuses)
    assert Post.query.filter_by(feed_id=other_id, whitelisted=False).count() == 1


@pytest.mark.parametrize(
    ("processing_failed", "expected_original_duration"),
    [(False, 110.0), (True, 100.0)],
)
def test_post_stats_and_feed_posts_report_processing_failed(
    app, processing_failed, expected_original_duration
):
    """An episode published without ad removal keeps its full length."""
    app.testing = True
    app.register_blueprint(post_bp)

    with app.app_context():
        feed = Feed(title="Fallback Feed", rss_url="https://example.com/feed.xml")
        db.session.add(feed)
        db.session.commit()

        post = Post(
            feed_id=feed.id,
            guid="fallback-stats-guid",
            download_url="https://example.com/audio.mp3",
            title="Fallback Episode",
            whitelisted=True,
            processed_audio_path="/tmp/fallback-stats.mp3",
            duration=100,
            refined_ad_boundaries=[{"refined_start": 10.0, "refined_end": 20.0}],
            processing_failed=processing_failed,
        )
        db.session.add(post)
        db.session.commit()
        feed_id = feed.id
        guid = post.guid

    client = app.test_client()
    stats_response = client.get(f"/api/posts/{guid}/stats")
    posts_response = client.get(f"/api/feeds/{feed_id}/posts")

    assert stats_response.status_code == 200
    stats = stats_response.get_json()
    assert stats["post"]["processing_failed"] is processing_failed
    assert stats["processing_stats"]["estimated_ad_time_seconds"] == 10.0
    assert (
        stats["processing_stats"]["original_duration_seconds"]
        == expected_original_duration
    )

    assert posts_response.status_code == 200
    item = posts_response.get_json()["items"][0]
    assert item["processing_failed"] is processing_failed
