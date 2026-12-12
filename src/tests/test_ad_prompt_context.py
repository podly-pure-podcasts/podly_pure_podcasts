from podcast_processor.ad_prompt_context import (
    AdLine,
    build_prompt_context,
    episode_notes_sponsor_text,
    sponsor_names_from_ad_lines,
)
from shared.ad_categories import FEED_HINT_MAX_CHARS


def test_build_prompt_context_strips_html_and_caps_length() -> None:
    context = build_prompt_context(
        feed_title=" Mac Admins Podcast ",
        feed_description="<p>News &amp; interviews for <b>Apple</b> admins.</p>",
        episode_title="Episode 488",
        episode_description=None,
        known_sponsors=["Fleet", "Workbrew"],
        feed_hint="x " * FEED_HINT_MAX_CHARS,
    )

    assert context["feed_title"] == "Mac Admins Podcast"
    assert context["feed_description"] == "News & interviews for Apple admins."
    assert context["known_sponsors"] == "Fleet, Workbrew"
    assert len(context["feed_hint"]) <= FEED_HINT_MAX_CHARS


def test_build_prompt_context_handles_missing_values() -> None:
    context = build_prompt_context(
        feed_title=None,
        feed_description=None,
        episode_title=None,
        episode_description=None,
        known_sponsors=[],
        feed_hint=None,
    )

    assert context == {
        "feed_title": "",
        "feed_description": "",
        "episode_title": "",
        "episode_notes": "",
        "known_sponsors": "",
        "feed_hint": "",
    }


def test_sponsor_names_skip_the_show_itself() -> None:
    lines = [
        AdLine(post_id=post_id, feed_id=1, text=text)
        for post_id in (1, 2, 3)
        for text in (
            "Fleet is the open source device management solution, fleetdm.com.",
            "Join the macadmins.org Slack.",
        )
    ]

    names = sponsor_names_from_ad_lines(
        lines,
        feed_title="Mac Admins Podcast",
        feed_author="Tom Bridge",
        feed_rss_url="https://rss.libsyn.com/shows/1/feed.xml",
    )

    assert names == ["Fleetdm"]


def test_sponsor_names_empty_without_lines() -> None:
    assert (
        sponsor_names_from_ad_lines(
            [], feed_title="Show", feed_author=None, feed_rss_url=None
        )
        == []
    )


def test_episode_notes_keep_sponsor_section_promo_lines_and_links() -> None:
    description = (
        "<p>We talk about the new season.</p>"
        "<p>THANKS TO OUR SPONSORS:</p>"
        "<p>AURA FRAMES: Get $5 off at https://auraframes.com/MOMDAD with code MOMDAD</p>"
        "<p>Follow us on https://instagram.com/show</p>"
        "<p>Read the article at https://example.com/story</p>"
        "<p>See pcm.adswizz.com for information about our collection of personal data.</p>"
    )

    notes = episode_notes_sponsor_text(description)

    assert notes.startswith("THANKS TO OUR SPONSORS | AURA FRAMES")
    assert "code MOMDAD" in notes
    assert "https://example.com/story" in notes
    assert "instagram" not in notes
    assert "adswizz" not in notes
    assert "new season" not in notes


def test_episode_notes_put_promo_lines_before_plain_links() -> None:
    links = "".join(f"<p>https://news{i}.com/article</p>" for i in range(40))
    description = links + "<p>Sponsors:</p><p>Fleet Device Management</p>"

    notes = episode_notes_sponsor_text(description, max_chars=120)

    assert notes.startswith("Sponsors | Fleet Device Management")
    assert len(notes) <= 120


def test_episode_notes_empty_without_ad_lines() -> None:
    assert episode_notes_sponsor_text(None) == ""
    assert episode_notes_sponsor_text("<p>A story about a haunted house.</p>") == ""
