"""Keep ``Feed.last_changed_at`` in step with writes that change the feed XML.

``GET /feed/<id>`` answers 304 while ``last_changed_at`` stays the same, so every
write that changes what ``generate_feed_xml`` renders has to bump it.
"""

from collections.abc import Collection
from datetime import UTC, datetime
from typing import Any

from app.models import Feed

# Columns the feed XML is rendered from, by model name.
RENDERED_FIELDS: dict[str, frozenset[str]] = {
    "Feed": frozenset(
        {"title", "description", "image_url", "episode_title_exclude_strings"}
    ),
    "Post": frozenset(
        {
            "guid",
            "title",
            "description",
            "release_date",
            "duration",
            "image_url",
            "whitelisted",
            "processed_audio_path",
            "chapter_data",
        }
    ),
}


def touch_feeds(feed_ids: Collection[int]) -> None:
    """Mark feeds as changed so readers' cached copies stop matching."""
    if not feed_ids:
        return
    Feed.query.filter(Feed.id.in_(feed_ids)).update(
        {Feed.last_changed_at: datetime.now(UTC).replace(tzinfo=None)},
        synchronize_session=False,
    )


def touch_feed_if_rendered_fields_change(
    model_name: str | None, obj: Any, changes: dict[str, Any]
) -> None:
    """Touch the feed behind ``obj`` if ``changes`` alters its XML.

    Call this before applying ``changes``, while ``obj`` holds the old values.
    """
    fields = RENDERED_FIELDS.get(model_name or "")
    if not fields:
        return
    if any(
        name in fields and getattr(obj, name) != value
        for name, value in changes.items()
    ):
        touch_feeds([obj.id if model_name == "Feed" else obj.feed_id])
