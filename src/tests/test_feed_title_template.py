"""The feed title template on the Config page (#318)."""

import datetime as dt
from collections.abc import Generator
from typing import Any
from unittest import mock

import pytest

from app.config_store import (
    _update_section_app,
    hydrate_runtime_config_inplace,
    read_combined,
    to_pydantic_config,
)
from app.extensions import db
from app.feeds import generate_feed_xml
from app.models import AppSettings, Feed
from app.routes.feed_routes import feed_bp
from app.runtime_config import config as runtime_config
from shared import defaults as DEFAULTS

from .test_env_var_authority import _create_default_settings

LONG_AGO = dt.datetime(2026, 1, 1)


@pytest.fixture(autouse=True)
def _restore_runtime_config() -> Generator[None, None, None]:
    original = runtime_config.model_copy(deep=True)
    yield
    for name in type(runtime_config).model_fields:
        setattr(runtime_config, name, getattr(original, name))


def _make_feed(title: str = "My Show") -> Feed:
    feed = Feed(title=title, rss_url="https://example.com/feed.xml")
    feed.last_changed_at = LONG_AGO
    db.session.add(feed)
    db.session.commit()
    return feed


@pytest.mark.parametrize(
    ("template", "feed_title", "expected"),
    [
        (DEFAULTS.APP_FEED_TITLE_TEMPLATE, "My Show", "[podly] My Show"),
        ("{title}", "My Show", "My Show"),
        ("{title} [podly]", "My Show", "My Show [podly]"),
        ("{ad-free} {title}", "My {title} Show", "{ad-free} My {title} Show"),
        ("{title} <no ads>", "Q&A", "Q&amp;A &lt;no ads&gt;"),
    ],
)
def test_feed_xml_uses_the_template(
    app: Any, template: str, feed_title: str, expected: str
) -> None:
    runtime_config.feed_title_template = template

    xml = generate_feed_xml(_make_feed(feed_title))

    assert f"<channel><title>{expected}</title>" in xml


@pytest.mark.parametrize(
    ("sent", "stored"),
    [
        ("  {title} (ad-free) ", "{title} (ad-free)"),
        ("", DEFAULTS.APP_FEED_TITLE_TEMPLATE),
        (None, DEFAULTS.APP_FEED_TITLE_TEMPLATE),
        ("no placeholder", DEFAULTS.APP_FEED_TITLE_TEMPLATE),
    ],
)
def test_saved_template_is_tidied_and_reaches_the_runtime_config(
    app: Any, sent: str | None, stored: str
) -> None:
    _create_default_settings()

    _update_section_app({"feed_title_template": sent})
    hydrate_runtime_config_inplace()

    assert read_combined()["app"]["feed_title_template"] == stored
    assert runtime_config.feed_title_template == stored


def test_unusable_stored_template_falls_back_to_the_default(app: Any) -> None:
    _create_default_settings()
    row = db.session.get(AppSettings, 1)
    assert row is not None
    row.feed_title_template = ""
    db.session.commit()

    assert to_pydantic_config().feed_title_template == DEFAULTS.APP_FEED_TITLE_TEMPLATE


def test_changing_the_template_reaches_a_polling_reader(app: Any) -> None:
    app.testing = True
    app.register_blueprint(feed_bp)
    _create_default_settings()
    hydrate_runtime_config_inplace()
    feed_id = _make_feed().id
    client = app.test_client()

    with mock.patch("app.routes.feed_routes._spawn_async_refresh"):
        first = client.get(f"/feed/{feed_id}")
        cached = {"If-None-Match": first.headers["ETag"]}

        # Saving other settings leaves the cached copy valid.
        _update_section_app(
            {
                "feed_title_template": DEFAULTS.APP_FEED_TITLE_TEMPLATE,
                "background_update_interval_minute": 45,
            }
        )
        db.session.expire_all()
        assert client.get(f"/feed/{feed_id}", headers=cached).status_code == 304

        _update_section_app({"feed_title_template": "{title}"})
        hydrate_runtime_config_inplace()
        db.session.expire_all()
        second = client.get(f"/feed/{feed_id}", headers=cached)

    assert second.status_code == 200
    assert b"<channel><title>My Show</title>" in second.data
