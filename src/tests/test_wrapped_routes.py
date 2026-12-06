import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from flask import g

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
from app.routes.wrapped_routes import WrappedEpisode, build_wrapped, wrapped_bp


def _post(feed: Feed, guid: str, **kwargs: Any) -> Post:
    defaults: dict[str, Any] = {
        "feed_id": feed.id,
        "guid": guid,
        "title": guid.title(),
        "download_url": f"https://example.com/{guid}.mp3",
        "release_date": datetime(2026, 3, 1, tzinfo=UTC),
        "download_count": 1,
    }
    defaults.update(kwargs)
    return Post(**defaults)


def _ad_segments(
    post: Post, windows: list[tuple[float, float, str]], label: str = "ad"
) -> None:
    """Transcript segments labelled by one model call."""
    base = TranscriptSegment.query.filter_by(post_id=post.id).count()
    call = ModelCall(
        post_id=post.id,
        model_name="test",
        first_segment_sequence_num=base,
        last_segment_sequence_num=base + len(windows),
        prompt="p",
        status="success",
    )
    db.session.add(call)
    db.session.flush()
    for offset, (start, end, text) in enumerate(windows):
        segment = TranscriptSegment(
            post_id=post.id,
            sequence_num=base + offset,
            start_time=start,
            end_time=end,
            text=text,
        )
        db.session.add(segment)
        db.session.flush()
        db.session.add(
            Identification(
                transcript_segment_id=segment.id,
                model_call_id=call.id,
                label=label,
                confidence=0.9,
            )
        )


PROCESSED = {"processed_audio_path": "/srv/processed.mp3"}


@pytest.fixture
def seeded(app: Any) -> dict[str, Any]:
    app.register_blueprint(wrapped_bp)
    # Feed 1 is every user's implicit membership; keep it empty here.
    starter = Feed(title="Starter", rss_url="https://example.com/starter.xml")
    db.session.add(starter)
    db.session.flush()
    alpha = Feed(title="Alpha", rss_url="https://example.com/a.xml")
    beta = Feed(title="Beta", rss_url="https://example.com/b.xml")
    admin = User(username="admin", password_hash="x", role="admin")
    listener = User(username="listener", password_hash="x", role="user")
    db.session.add_all([alpha, beta, admin, listener])
    db.session.flush()
    # duration is the delivered (ad-removed) runtime; each Alpha episode ran
    # 1000 s before its ads were cut.
    a1 = _post(
        alpha,
        "a1",
        download_count=5,
        duration=820,
        release_date=datetime(2026, 1, 10, tzinfo=UTC),
        **PROCESSED,
    )
    a2 = _post(
        alpha,
        "a2",
        download_count=2,
        duration=1000,
        release_date=datetime(2026, 1, 20, tzinfo=UTC),
        **PROCESSED,
    )
    a3 = _post(
        alpha,
        "a3",
        download_count=1,
        duration=970,
        release_date=datetime(2026, 2, 5, tzinfo=UTC),
        **PROCESSED,
    )
    db.session.add_all(
        [
            UserFeed(feed_id=alpha.id, user_id=admin.id),
            UserFeed(feed_id=beta.id, user_id=admin.id),
            UserFeed(feed_id=beta.id, user_id=listener.id),
            a1,
            a2,
            a3,
            _post(beta, "b1", download_count=9, duration=1800, **PROCESSED),
            # processed but never downloaded: still counts
            _post(beta, "b2", download_count=0, duration=600, **PROCESSED),
            # downloaded but never processed: does not count
            _post(beta, "pending", download_count=3),
            _post(
                beta, "old", release_date=datetime(2025, 6, 1, tzinfo=UTC), **PROCESSED
            ),
        ]
    )
    db.session.flush()
    _ad_segments(a1, [(0.0, 30.0, "Ad one."), (30.5, 60.0, "Ad two.")])
    _ad_segments(a1, [(500.0, 620.0, "Ad three.")])
    _ad_segments(a3, [(10.0, 40.0, "Ad four.")])
    db.session.commit()
    return {
        "admin": admin,
        "listener": listener,
        "alpha": alpha,
        "beta": beta,
        "starter": starter,
    }


def _login(app: Any, user: User | None) -> None:
    app.config["AUTH_SETTINGS"] = SimpleNamespace(require_auth=True)

    @app.before_request
    def _set_user() -> None:
        g.current_user = SimpleNamespace(id=user.id) if user else None


def _post_named(guid: str) -> Post:
    return Post.query.filter_by(guid=guid).one()


def test_wrapped_without_auth_covers_every_processed_episode(
    app: Any, seeded: dict[str, Any]
) -> None:
    data = app.test_client().get("/api/wrapped?year=2026").get_json()

    assert data["scope"]["kind"] == "all"
    assert data["users"] is None
    assert data["available_years"] == [2026, 2025]
    totals = data["totals"]
    assert totals["episodes"] == 5
    assert totals["downloads"] == 17
    assert totals["shows"] == 2
    # a1's two adjacent segments merge into one 60 s break, as on the stats page
    assert totals["ad_seconds_removed"] == 210.0
    assert totals["ad_breaks_removed"] == 3
    assert totals["episodes_with_cut_data"] == 5
    assert totals["ad_free_seconds"] == 820 + 1000 + 970 + 1800 + 600

    # ranked by episodes processed, not downloads
    assert [s["title"] for s in data["top_shows"]] == ["Alpha", "Beta"]
    assert data["top_shows"][0]["ad_seconds_removed"] == 210.0
    # episodes nobody downloaded are left out of the download ranking
    assert [e["guid"] for e in data["top_episodes"]] == ["b1", "a1", "a2", "a3"]
    assert data["longest_ad_break"]["guid"] == "a1"
    assert data["longest_ad_break"]["seconds"] == 120.0
    assert data["longest_ad_break"]["starts_at"] == 500.0
    assert data["most_ad_heavy_show"]["title"] == "Alpha"
    assert data["most_ad_heavy_show"]["ad_share"] == 0.07
    assert data["months"][0]["episodes"] == 2
    assert data["months"][0]["ad_seconds_removed"] == 180.0
    assert data["busiest_month"] == 1
    assert "swear_jar" not in data


def test_refined_boundaries_replace_segment_windows(
    app: Any, seeded: dict[str, Any]
) -> None:
    post = _post_named("a1")
    post.refined_ad_boundaries = [
        {"orig_start": 0.0, "orig_end": 60.0, "refined_start": 5.0, "refined_end": 55.0}
    ]
    db.session.commit()

    data = app.test_client().get("/api/wrapped?year=2026").get_json()

    assert data["totals"]["ad_seconds_removed"] == 50.0 + 30.0


def test_episodes_published_uncut_report_no_ads_cut(
    app: Any, seeded: dict[str, Any]
) -> None:
    for guid in ("a1", "a2", "a3"):
        _post_named(guid).processing_failed = True
    db.session.commit()

    data = app.test_client().get("/api/wrapped?year=2026").get_json()

    assert data["totals"]["episodes"] == 5
    assert data["totals"]["ad_seconds_removed"] == 0.0
    assert data["totals"]["ad_breaks_removed"] == 0
    assert data["totals"]["episodes_with_cut_data"] == 2
    # their uncut runtime is not "after cuts" listening time
    assert data["totals"]["ad_free_seconds"] == 1800 + 600
    assert data["longest_ad_break"] is None
    assert data["most_ad_heavy_show"] is None


def test_cut_estimate_survives_processed_file_cleanup(
    app: Any, seeded: dict[str, Any]
) -> None:
    # Retention cleanup deletes processed audio but keeps transcripts, labels
    # and the completed job.
    _post_named("a1").processed_audio_path = None
    db.session.add(_job("a1", 5))
    db.session.commit()

    data = app.test_client().get("/api/wrapped?year=2026").get_json()

    assert data["totals"]["ad_seconds_removed"] == 210.0
    assert data["totals"]["episodes_with_cut_data"] == 5


def test_wrapped_scopes_to_the_users_subscriptions(
    app: Any, seeded: dict[str, Any]
) -> None:
    _login(app, seeded["listener"])
    data = app.test_client().get("/api/wrapped?year=2026").get_json()

    assert data["scope"] == {
        "kind": "user",
        "user_id": seeded["listener"].id,
        "username": "listener",
    }
    assert data["users"] is None
    assert data["totals"]["episodes"] == 2
    assert data["top_shows"][0]["title"] == "Beta"
    assert data["most_ad_heavy_show"] is None
    assert data["longest_ad_break"] is None


def test_wrapped_rejects_non_admin_viewing_others(
    app: Any, seeded: dict[str, Any]
) -> None:
    _login(app, seeded["listener"])
    client = app.test_client()

    assert client.get(f"/api/wrapped?user={seeded['admin'].id}").status_code == 403
    assert client.get("/api/wrapped?user=all").status_code == 403


def test_wrapped_admin_can_switch_users_and_view_everyone(
    app: Any, seeded: dict[str, Any]
) -> None:
    _login(app, seeded["admin"])
    client = app.test_client()

    listener = client.get(
        f"/api/wrapped?year=2026&user={seeded['listener'].id}"
    ).get_json()
    assert listener["scope"]["username"] == "listener"
    assert listener["totals"]["episodes"] == 2
    assert [u["username"] for u in listener["users"]] == ["admin", "listener"]

    everyone = client.get("/api/wrapped?year=2026&user=all").get_json()
    assert everyone["scope"]["kind"] == "all"
    assert everyone["totals"]["episodes"] == 5

    assert client.get("/api/wrapped?user=999").status_code == 404
    assert client.get("/api/wrapped?user=abc").status_code == 400


def test_wrapped_requires_login_when_auth_enabled(
    app: Any, seeded: dict[str, Any]
) -> None:
    _login(app, None)
    assert app.test_client().get("/api/wrapped").status_code == 401


def test_wrapped_user_without_subscriptions_gets_empty_summary(
    app: Any, seeded: dict[str, Any]
) -> None:
    loner = User(username="loner", password_hash="x", role="user")
    db.session.add(loner)
    db.session.commit()
    _login(app, loner)

    data = app.test_client().get("/api/wrapped").get_json()

    assert data["available_years"] == []
    assert data["totals"]["episodes"] == 0
    assert data["top_shows"] == []
    assert data["busiest_month"] is None


def test_wrapped_reports_sponsors_and_repeated_ad(
    app: Any, seeded: dict[str, Any]
) -> None:
    jingle = "Like a good neighbor, State Farm is there."
    _ad_segments(
        _post_named("a1"),
        [(700.0, 705.0, jingle), (705.0, 710.0, "Head to statefarm.com today.")],
    )
    _ad_segments(_post_named("a3"), [(700.0, 705.0, jingle)])
    _ad_segments(
        _post_named("b1"),
        [(100.0, 105.0, jingle), (105.0, 110.0, "Go to quince.com for free shipping.")],
    )
    _ad_segments(
        _post_named("old"), [(1.0, 2.0, "Go to quince.com for free shipping.")]
    )
    _ad_segments(
        _post_named("a2"), [(1.0, 2.0, "Visit mintmobile.com now.")], label="content"
    )
    db.session.commit()

    data = app.test_client().get("/api/wrapped?year=2026").get_json()

    assert [(s["name"], s["episodes"]) for s in data["sponsors"]] == [
        ("Quince", 1),
        ("State Farm", 1),
    ]
    assert data["most_repeated_ad"] == {"text": jingle, "episodes": 3, "shows": 2}


def test_wrapped_without_ads_omits_those_cards(app: Any) -> None:
    app.register_blueprint(wrapped_bp)
    feed = Feed(title="Quiet", rss_url="https://example.com/q.xml")
    db.session.add(feed)
    db.session.flush()
    db.session.add(_post(feed, "q1"))
    db.session.commit()

    data = app.test_client().get("/api/wrapped?year=2026").get_json()

    assert data["sponsors"] == []
    assert data["most_repeated_ad"] is None
    assert data["longest_ad_break"] is None


def test_chapter_cuts_replace_segment_estimate(
    app: Any, seeded: dict[str, Any]
) -> None:
    post = _post_named("b1")
    post.chapter_data = json.dumps(
        {
            "chapters_removed": [
                {"title": "Ad 1", "start_time": 60.0, "end_time": 120.0},
                {"title": "Ad 2", "start_time": 100.0, "end_time": 140.0},
            ]
        }
    )
    db.session.commit()

    data = app.test_client().get("/api/wrapped?year=2026").get_json()

    # Overlapping removed chapters count as one 80 s break.
    assert data["totals"]["ad_breaks_removed"] == 4
    assert data["totals"]["ad_seconds_removed"] == 290.0
    assert data["totals"]["episodes_with_cut_data"] == 5


@pytest.mark.parametrize("year", ["0", "9999", "-5"])
def test_wrapped_rejects_years_out_of_range(
    app: Any, seeded: dict[str, Any], year: str
) -> None:
    assert app.test_client().get(f"/api/wrapped?year={year}").status_code == 400


def test_feed_one_counts_for_every_user(app: Any, seeded: dict[str, Any]) -> None:
    starter = seeded["starter"]
    assert starter.id == 1
    db.session.add(_post(starter, "starter-ep", download_count=4, **PROCESSED))
    db.session.commit()
    _login(app, seeded["listener"])

    data = app.test_client().get("/api/wrapped?year=2026").get_json()

    assert {s["title"] for s in data["top_shows"]} == {"Beta", "Starter"}


def _episode(
    guid: str, windows: list[tuple[float, float]], duration: float = 900.0
) -> WrappedEpisode:
    return WrappedEpisode(
        post_id=1,
        guid=guid,
        title=guid,
        feed_id=1,
        feed_title="Show",
        feed_image_url=None,
        image_url=None,
        release_date=datetime(2026, 5, 1, tzinfo=UTC),
        downloads=1,
        duration_seconds=duration,
        ad_windows=windows,
    )


def test_longest_break_compares_unrounded_lengths() -> None:
    data = build_wrapped(
        [_episode("first", [(0.0, 60.03)]), _episode("second", [(0.0, 60.01)])],
        2026,
    )

    assert data["longest_ad_break"]["guid"] == "first"


def test_ad_heavy_share_uses_runtime_plus_removed_time() -> None:
    episodes = [_episode(f"c{i}", [(0.0, 100.0)]) for i in range(3)]

    data = build_wrapped(episodes, 2026)

    assert data["most_ad_heavy_show"]["ad_share"] == 0.1


def _job(guid: str, minutes: float, status: str = "completed") -> ProcessingJob:
    started = datetime(2026, 3, 1, 12, 0)
    return ProcessingJob(
        post_guid=guid,
        status=status,
        started_at=started,
        completed_at=started + timedelta(minutes=minutes),
    )


def _model_call(post: Post, cost: float | None) -> ModelCall:
    return ModelCall(
        post_id=post.id,
        model_name="m",
        first_segment_sequence_num=0,
        last_segment_sequence_num=1,
        prompt="p",
        status="success",
        estimated_cost_usd=cost,
    )


def test_behind_the_scenes_counts_jobs_and_shows_cost_to_admins(
    app: Any, seeded: dict[str, Any]
) -> None:
    db.session.add_all(
        [
            _job("a1", 10),
            _job("a1", 5),
            _job("b1", 20),
            _job("b1", 99, status="failed"),
            _job("old", 30),
            # a second episode shares this GUID, so its jobs are ambiguous
            _job("a3", 40),
            _post(seeded["beta"], "a3", release_date=datetime(2024, 1, 1, tzinfo=UTC)),
        ]
    )
    # seeded ad segments already created three unpriced calls (a1 x2, a3)
    db.session.add_all(
        [_model_call(_post_named("a1"), 0.25), _model_call(_post_named("b1"), None)]
    )
    db.session.commit()

    _login(app, seeded["admin"])
    bts = (
        app.test_client().get("/api/wrapped?year=2026").get_json()["behind_the_scenes"]
    )
    assert bts["jobs"] == 3
    assert bts["processing_seconds"] == 35 * 60
    assert bts["cost_usd"] == 0.25
    assert (bts["model_calls"], bts["priced_calls"]) == (5, 1)


def test_behind_the_scenes_hides_cost_from_regular_users(
    app: Any, seeded: dict[str, Any]
) -> None:
    db.session.add(_job("b1", 20))
    db.session.commit()
    _login(app, seeded["listener"])

    bts = (
        app.test_client().get("/api/wrapped?year=2026").get_json()["behind_the_scenes"]
    )

    assert bts["jobs"] == 1
    assert bts["cost_usd"] is None
    assert bts["model_calls"] is None


def test_behind_the_scenes_leaves_unrecorded_cost_unknown(
    app: Any, seeded: dict[str, Any]
) -> None:
    db.session.add_all([_job("b1", 20), _model_call(_post_named("b1"), None)])
    db.session.commit()
    _login(app, seeded["admin"])

    bts = (
        app.test_client().get("/api/wrapped?year=2026").get_json()["behind_the_scenes"]
    )

    assert bts["cost_usd"] is None
    assert bts["priced_calls"] == 0


def test_marathon_and_release_timing(app: Any, seeded: dict[str, Any]) -> None:
    data = app.test_client().get("/api/wrapped?year=2026").get_json()

    # b1's 1800 s runtime beats Alpha's 1000 s source lengths
    assert data["marathon_episode"]["guid"] == "b1"
    assert data["marathon_episode"]["seconds"] == 1800
    assert data["release_times"] == sorted(
        int(datetime(*ymd, tzinfo=UTC).timestamp())
        for ymd in (
            (2026, 1, 10),
            (2026, 1, 20),
            (2026, 2, 5),
            (2026, 3, 1),
            (2026, 3, 1),
        )
    )
    # each show has 3 releases in 2026, below the clockwork minimum
    assert data["clockwork"] is None


def test_only_processed_episodes_count(app: Any, seeded: dict[str, Any]) -> None:
    data = app.test_client().get("/api/wrapped?year=2026").get_json()

    beta = next(s for s in data["top_shows"] if s["title"] == "Beta")
    # b1 and b2 count; "pending" was downloaded but never processed
    assert beta["episodes"] == 2
    assert beta["downloads"] == 9


def test_episode_counts_once_its_processing_job_completed(
    app: Any, seeded: dict[str, Any]
) -> None:
    db.session.add(_job("pending", 5))
    db.session.commit()

    data = app.test_client().get("/api/wrapped?year=2026").get_json()

    assert data["totals"]["episodes"] == 6


def test_chapter_processed_episode_counts_after_audio_cleanup(
    app: Any, seeded: dict[str, Any]
) -> None:
    post = _post_named("pending")
    post.chapter_data = json.dumps(
        {"chapters_removed": [{"title": "Ad", "start_time": 0.0, "end_time": 45.0}]}
    )
    db.session.commit()

    data = app.test_client().get("/api/wrapped?year=2026").get_json()

    assert data["totals"]["episodes"] == 6
    assert data["totals"]["ad_seconds_removed"] == 255.0


def test_ad_detection_without_a_finished_job_does_not_count(
    app: Any, seeded: dict[str, Any]
) -> None:
    db.session.add_all(
        [_model_call(_post_named("pending"), None), _job("pending", 5, "cancelled")]
    )
    db.session.commit()

    data = app.test_client().get("/api/wrapped?year=2026").get_json()

    assert data["totals"]["episodes"] == 5


def test_uncut_episode_still_counts_after_audio_cleanup(
    app: Any, seeded: dict[str, Any]
) -> None:
    post = _post_named("pending")
    post.processing_failed = True
    db.session.commit()

    data = app.test_client().get("/api/wrapped?year=2026").get_json()

    assert data["totals"]["episodes"] == 6
    assert data["totals"]["ad_free_seconds"] == 820 + 1000 + 970 + 1800 + 600


def test_runtime_is_unknown_once_processed_audio_is_gone(
    app: Any, seeded: dict[str, Any]
) -> None:
    post = _post_named("b1")
    post.processed_audio_path = None
    db.session.add(_job("b1", 5))
    db.session.commit()

    data = app.test_client().get("/api/wrapped?year=2026").get_json()

    assert data["totals"]["episodes"] == 5
    assert data["totals"]["ad_free_seconds"] == 820 + 1000 + 970 + 600


def test_completed_job_on_a_shared_guid_is_not_evidence(
    app: Any, seeded: dict[str, Any]
) -> None:
    other = Feed(title="Other", rss_url="https://example.com/o.xml")
    db.session.add(other)
    db.session.flush()
    db.session.add_all(
        [
            _post(other, "pending", release_date=datetime(2024, 1, 1, tzinfo=UTC)),
            _job("pending", 5),
        ]
    )
    db.session.commit()

    data = app.test_client().get("/api/wrapped?year=2026").get_json()

    assert data["totals"]["episodes"] == 5
