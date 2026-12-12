from types import SimpleNamespace
from typing import Any
from unittest import mock

from app.extensions import db
from app.models import Feed
from app.routes.feed_routes import feed_bp
from shared.ad_categories import FEED_HINT_MAX_CHARS


def test_update_feed_settings_accepts_llm_chapter_fallback_override(app):
    app.testing = True
    app.register_blueprint(feed_bp)

    with app.app_context():
        feed = Feed(title="Settings Feed", rss_url="https://example.com/feed.xml")
        db.session.add(feed)
        db.session.commit()
        feed_id = feed.id

    client = app.test_client()

    def _writer_update_side_effect(
        model_name: str, model_id: int, updates: dict[str, Any], wait: bool = True
    ):
        assert model_name == "Feed"
        assert model_id == feed_id
        assert wait is True
        Feed.query.filter_by(id=model_id).update(updates)
        db.session.commit()
        return SimpleNamespace(success=True)

    with mock.patch("app.routes.feed_routes.writer_client") as mock_writer:
        mock_writer.update.side_effect = _writer_update_side_effect
        response = client.patch(
            f"/api/feeds/{feed_id}/settings",
            json={"enable_llm_chapter_fallback_tagging": False},
        )

    assert response.status_code == 200
    payload = response.get_json()
    assert payload is not None
    assert payload["enable_llm_chapter_fallback_tagging"] is False


def test_update_feed_settings_accepts_language(app):
    app.testing = True
    app.register_blueprint(feed_bp)

    with app.app_context():
        feed = Feed(title="Language Feed", rss_url="https://example.com/lang-feed.xml")
        db.session.add(feed)
        db.session.commit()
        feed_id = feed.id

    client = app.test_client()

    def _writer_update_side_effect(
        model_name: str, model_id: int, updates: dict[str, Any], wait: bool = True
    ):
        assert model_name == "Feed"
        assert model_id == feed_id
        assert updates == {"language": "de"}
        Feed.query.filter_by(id=model_id).update(updates)
        db.session.commit()
        return SimpleNamespace(success=True)

    with mock.patch("app.routes.feed_routes.writer_client") as mock_writer:
        mock_writer.update.side_effect = _writer_update_side_effect
        response = client.patch(
            f"/api/feeds/{feed_id}/settings",
            json={"language": "de"},
        )

    assert response.status_code == 200
    payload = response.get_json()
    assert payload is not None
    assert payload["language"] == "de"


def test_update_feed_settings_accepts_null_llm_chapter_fallback_override(app):
    app.testing = True
    app.register_blueprint(feed_bp)

    with app.app_context():
        feed = Feed(
            title="Settings Feed",
            rss_url="https://example.com/feed.xml",
            enable_llm_chapter_fallback_tagging=False,
        )
        db.session.add(feed)
        db.session.commit()
        feed_id = feed.id

    client = app.test_client()

    def _writer_update_side_effect(
        model_name: str, model_id: int, updates: dict[str, Any], wait: bool = True
    ):
        assert model_name == "Feed"
        assert model_id == feed_id
        assert wait is True
        assert updates["enable_llm_chapter_fallback_tagging"] is None
        Feed.query.filter_by(id=model_id).update(updates)
        db.session.commit()
        return SimpleNamespace(success=True)

    with mock.patch("app.routes.feed_routes.writer_client") as mock_writer:
        mock_writer.update.side_effect = _writer_update_side_effect
        response = client.patch(
            f"/api/feeds/{feed_id}/settings",
            json={"enable_llm_chapter_fallback_tagging": None},
        )

    assert response.status_code == 200
    payload = response.get_json()
    assert payload is not None
    assert payload["enable_llm_chapter_fallback_tagging"] is None


def test_update_feed_settings_rejects_disabling_chapter_fallback_for_chapter_insert(
    app,
):
    app.testing = True
    app.register_blueprint(feed_bp)

    with app.app_context():
        feed = Feed(title="Settings Feed", rss_url="https://example.com/feed.xml")
        db.session.add(feed)
        db.session.commit()
        feed_id = feed.id

    client = app.test_client()

    with mock.patch("app.routes.feed_routes.writer_client") as mock_writer:
        response = client.patch(
            f"/api/feeds/{feed_id}/settings",
            json={
                "ad_detection_strategy": "chapter_insert",
                "enable_llm_chapter_fallback_tagging": False,
            },
        )

    assert response.status_code == 400
    payload = response.get_json()
    assert payload is not None
    assert "enable_llm_chapter_fallback_tagging" in payload["error"]
    mock_writer.update.assert_not_called()


def test_update_feed_settings_preserves_hidden_strategy_specific_fields(app):
    app.testing = True
    app.register_blueprint(feed_bp)

    with app.app_context():
        feed = Feed(
            title="Settings Feed",
            rss_url="https://example.com/feed.xml",
            ad_detection_strategy="llm",
            chapter_filter_strings="sponsor,ad break",
            enable_llm_chapter_fallback_tagging=None,
        )
        db.session.add(feed)
        db.session.commit()
        feed_id = feed.id

    client = app.test_client()

    def _writer_update_side_effect(
        model_name: str, model_id: int, updates: dict[str, Any], wait: bool = True
    ):
        assert model_name == "Feed"
        assert model_id == feed_id
        assert wait is True
        assert updates == {"auto_whitelist_new_episodes_override": True}
        Feed.query.filter_by(id=model_id).update(
            {"auto_whitelist_new_episodes_override": True}
        )
        db.session.commit()
        return SimpleNamespace(success=True)

    with mock.patch("app.routes.feed_routes.writer_client") as mock_writer:
        mock_writer.update.side_effect = _writer_update_side_effect
        response = client.patch(
            f"/api/feeds/{feed_id}/settings",
            json={"auto_whitelist_new_episodes_override": True},
        )

    assert response.status_code == 200
    payload = response.get_json()
    assert payload is not None
    assert payload["auto_whitelist_new_episodes_override"] is True
    assert payload["chapter_filter_strings"] == "sponsor,ad break"
    assert payload["enable_llm_chapter_fallback_tagging"] is None


def test_update_feed_settings_does_not_force_persistent_fallback_override(app):
    app.testing = True
    app.register_blueprint(feed_bp)

    with app.app_context():
        feed = Feed(
            title="Settings Feed",
            rss_url="https://example.com/feed.xml",
            enable_llm_chapter_fallback_tagging=None,
        )
        db.session.add(feed)
        db.session.commit()
        feed_id = feed.id

    client = app.test_client()

    def _writer_update_side_effect(
        model_name: str, model_id: int, updates: dict[str, Any], wait: bool = True
    ):
        assert model_name == "Feed"
        assert model_id == feed_id
        assert wait is True
        assert updates == {"ad_detection_strategy": "chapter_insert"}
        Feed.query.filter_by(id=model_id).update(updates)
        db.session.commit()
        return SimpleNamespace(success=True)

    with mock.patch("app.routes.feed_routes.writer_client") as mock_writer:
        mock_writer.update.side_effect = _writer_update_side_effect
        response = client.patch(
            f"/api/feeds/{feed_id}/settings",
            json={"ad_detection_strategy": "chapter_insert"},
        )

    assert response.status_code == 200
    payload = response.get_json()
    assert payload is not None
    assert payload["ad_detection_strategy"] == "chapter_insert"
    assert payload["enable_llm_chapter_fallback_tagging"] is None


def _patch_feed_settings(app, payload: dict[str, Any], **feed_fields: Any):
    app.testing = True
    app.register_blueprint(feed_bp)

    with app.app_context():
        feed = Feed(
            title="Settings Feed", rss_url="https://example.com/feed.xml", **feed_fields
        )
        db.session.add(feed)
        db.session.commit()
        feed_id = feed.id

    def _writer_update_side_effect(
        model_name: str, model_id: int, updates: dict[str, Any], wait: bool = True
    ):
        Feed.query.filter_by(id=model_id).update(updates)
        db.session.commit()
        return SimpleNamespace(success=True)

    with mock.patch("app.routes.feed_routes.writer_client") as mock_writer:
        mock_writer.update.side_effect = _writer_update_side_effect
        response = app.test_client().patch(
            f"/api/feeds/{feed_id}/settings", json=payload
        )
    return response, mock_writer


def test_update_feed_settings_accepts_promo_actions_and_hint(app):
    response, _ = _patch_feed_settings(
        app,
        {
            "self_promo_action": "cut",
            "cross_promo_action": "keep",
            "ad_detection_hint": "  Patreon credits at the end are show content.  ",
        },
    )

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["self_promo_action"] == "cut"
    assert payload["cross_promo_action"] == "keep"
    assert (
        payload["ad_detection_hint"] == "Patreon credits at the end are show content."
    )


def test_update_feed_settings_clears_promo_override_and_blank_hint(app):
    response, _ = _patch_feed_settings(
        app,
        {"self_promo_action": None, "ad_detection_hint": "   "},
        self_promo_action="cut",
        ad_detection_hint="old hint",
    )

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["self_promo_action"] is None
    assert payload["ad_detection_hint"] is None


def test_update_feed_settings_rejects_unknown_promo_action(app):
    response, mock_writer = _patch_feed_settings(app, {"cross_promo_action": "beep"})

    assert response.status_code == 400
    mock_writer.update.assert_not_called()


def test_update_feed_settings_rejects_overlong_hint(app):
    response, mock_writer = _patch_feed_settings(
        app, {"ad_detection_hint": "x" * (FEED_HINT_MAX_CHARS + 1)}
    )

    assert response.status_code == 400
    mock_writer.update.assert_not_called()
