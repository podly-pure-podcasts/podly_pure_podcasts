from unittest import mock

import pytest

from app.extensions import db
from app.models import Feed, Post
from app.routes import held_download
from app.routes.post_routes import post_bp
from app.runtime_config import config as runtime_config

GUID = "held-guid"
URL = f"/post/{GUID}.mp3"


@pytest.fixture
def held_app(app, monkeypatch):
    """App with one queued, unprocessed episode and holding switched on."""
    monkeypatch.setenv("HOLD_DOWNLOADS", "true")
    monkeypatch.setenv("SERVER_THREADS", "2")
    monkeypatch.setattr(held_download, "POLL_SECONDS", 0)
    monkeypatch.setattr(held_download, "_active", 0)
    monkeypatch.setattr(held_download, "_failed_at", {})
    monkeypatch.setattr(runtime_config, "autoprocess_on_download", True)
    app.testing = True
    app.register_blueprint(post_bp)
    with app.app_context():
        feed = Feed(title="Feed", rss_url="https://example.com/feed.xml")
        db.session.add(feed)
        db.session.commit()
        db.session.add(
            Post(
                feed_id=feed.id,
                guid=GUID,
                download_url="https://example.com/audio.mp3",
                title="Episode",
                whitelisted=True,
            )
        )
        db.session.commit()
    return app


@pytest.fixture
def jobs():
    """Jobs manager whose job is queued; tests set the statuses it reports."""
    with (
        mock.patch("app.routes.post_utils.get_jobs_manager") as start,
        mock.patch("app.routes.held_download.get_jobs_manager") as poll,
    ):
        manager = start.return_value = poll.return_value
        manager.start_post_processing.return_value = {"status": "started"}
        yield manager


def _finish_job(app, audio_path):
    """Report 'running' once, then store the audio and report 'completed'."""
    statuses = iter(["running", "completed"])

    def status(_guid):
        current = next(statuses)
        if current == "completed":
            with app.app_context():
                post = Post.query.filter_by(guid=GUID).first()
                post.processed_audio_path = str(audio_path)
                db.session.commit()
        return {"status": current}

    return status


def test_held_download_sends_audio_once_processed(held_app, jobs, tmp_path):
    audio = tmp_path / "processed.mp3"
    audio.write_bytes(b"processed audio")
    jobs.get_post_status.side_effect = _finish_job(held_app, audio)

    response = held_app.test_client().get(URL, buffered=True)

    assert response.status_code == 200
    assert response.mimetype == "audio/mpeg"
    # One complete, empty ID3 tag, then the file untouched.
    tag, body = response.data[: -len(b"processed audio")], response.data[-15:]
    assert body == b"processed audio"
    assert tag == held_download.ID3_HEADER + bytes(held_download.PADDING_BYTES)
    assert held_download._active == 0


def test_failed_job_ends_without_audio_and_blocks_instant_retry(held_app, jobs):
    jobs.get_post_status.return_value = {"status": "failed"}
    client = held_app.test_client()

    first = client.get(URL, buffered=True)
    retry = client.get(URL, buffered=True)

    assert first.status_code == 200
    assert first.data == held_download.ID3_HEADER + b"\0"
    assert retry.status_code == 502
    jobs.start_post_processing.assert_called_once()
    assert held_download._active == 0


def test_gives_up_after_max_wait(held_app, jobs, monkeypatch):
    monkeypatch.setattr(held_download, "MAX_WAIT_SECONDS", 0)
    jobs.get_post_status.return_value = {"status": "running"}

    response = held_app.test_client().get(URL, buffered=True)

    assert response.data == held_download.ID3_HEADER
    assert held_app.test_client().get(URL).status_code == 502


@pytest.mark.parametrize(
    ("hold", "threads"), [("false", "4"), ("", "4"), ("true", "1"), ("true", "")]
)
def test_answers_202_when_off_or_without_a_spare_thread(
    held_app, jobs, monkeypatch, hold, threads
):
    monkeypatch.setenv("HOLD_DOWNLOADS", hold)
    monkeypatch.setenv("SERVER_THREADS", threads)

    assert held_app.test_client().get(URL).status_code == 202
    jobs.get_post_status.assert_not_called()


def test_always_leaves_one_thread_free(held_app, jobs):
    jobs.get_post_status.return_value = {"status": "running"}
    client = held_app.test_client()

    held = client.get(URL, buffered=False)
    assert held.status_code == 200
    assert client.get(URL).status_code == 202

    # A client that hangs up gives its slot back, even before reading anything.
    held.close()
    assert held_download._active == 0


def test_only_holds_get_on_the_feed_enclosure_url(held_app, jobs):
    client = held_app.test_client()

    assert client.head(URL).status_code == 202
    assert client.get(f"/api/posts/{GUID}/audio").status_code == 202
    assert client.get(f"/api/posts/{GUID}/download").status_code == 202
    jobs.get_post_status.assert_not_called()
