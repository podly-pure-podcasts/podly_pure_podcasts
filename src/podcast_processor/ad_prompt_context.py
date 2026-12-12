"""Per-episode context for the ad-detection prompt."""

from __future__ import annotations

import html
import re

from app.wrapped_ads import AdLine, feed_identity, top_sponsors
from shared.ad_categories import FEED_HINT_MAX_CHARS

__all__ = [
    "AdLine",
    "build_prompt_context",
    "episode_notes_sponsor_text",
    "sponsor_names_from_ad_lines",
]

FEED_DESCRIPTION_MAX_CHARS = 300
KNOWN_SPONSORS_LIMIT = 8
SPONSOR_HISTORY_EPISODES = 20
EPISODE_NOTES_MAX_CHARS = 800

_TAG = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")


def _plain_text(value: str | None, max_chars: int) -> str:
    if not value:
        return ""
    text = _SPACE.sub(" ", html.unescape(_TAG.sub(" ", value))).strip()
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1].rsplit(" ", 1)[0] + "…"


_BLOCK_BREAK = re.compile(r"<\s*(?:br|/p|/li|/div|/h\d|li|p)\b[^>]*>", re.IGNORECASE)
_NOTES_CUE = re.compile(
    r"sponsor|brought to you by|supported by|thanks? to our|partner|promo|"
    r"\bcodes?\b|% off|\bdiscount|free trial|\boffer\b|\bdeals?\b|\bsave\b|"
    r"\bvisit\b|\bgo to\b|\bhead to\b|\bcheck out\b|\bsign up\b|\bget\b.*\boff\b",
    re.IGNORECASE,
)
_NOTES_HEADER = re.compile(
    r"^\W*(?:our |this episode'?s? |today'?s? )?(?:sponsors?|partners?|"
    r"thanks? to our sponsors?|supported by|brought to you by)\W*$",
    re.IGNORECASE,
)
_NOTES_BOILERPLATE = re.compile(r"adchoices|adswizz|personal data", re.IGNORECASE)
_NOTES_URL = re.compile(
    r"(?:https?://)?(?:www\.)?([a-z0-9-]+)\.(?:com|co|net|org|io|app|fm|ai|us|tv)\b(/\S*)?",
    re.IGNORECASE,
)
# Podcast hosts, players and social sites: links to these are rarely sponsors.
_NOTES_SKIP_DOMAINS = frozenset(
    {
        "acast",
        "adchoices",
        "adswizz",
        "anchor",
        "apple",
        "art19",
        "bit",
        "bsky",
        "chrt",
        "discord",
        "facebook",
        "gmail",
        "google",
        "iheart",
        "instagram",
        "libsyn",
        "linktr",
        "megaphone",
        "omny",
        "omnystudio",
        "patreon",
        "pdst",
        "podcastchoices",
        "podcasts",
        "podtrac",
        "pscrb",
        "simplecast",
        "siriusxm",
        "spotify",
        "substack",
        "threads",
        "tiktok",
        "twitch",
        "twitter",
        "x",
        "youtube",
    }
)


def _notes_lines(description: str) -> list[str]:
    text = html.unescape(_TAG.sub(" ", _BLOCK_BREAK.sub("\n", description)))
    lines = []
    for raw in re.split(r"\n|(?<=[.!?])\s+(?=[A-Z*])", text):
        line = _SPACE.sub(" ", raw).strip(" *-•\t")
        if line:
            lines.append(line)
    return lines


def _has_sponsor_link(line: str) -> bool:
    return any(
        match.group(1).lower() not in _NOTES_SKIP_DOMAINS
        for match in _NOTES_URL.finditer(line)
    )


def episode_notes_sponsor_text(
    description: str | None, max_chars: int = EPISODE_NOTES_MAX_CHARS
) -> str:
    """Lines of an episode's show notes that look ad-related.

    Deliberately broad: it is a hint for the classifier, so a stray article
    link costs little while a dropped sponsor line loses the hint.
    """
    if not description:
        return ""
    cue_lines: list[str] = []
    link_lines: list[str] = []
    in_sponsor_section = False
    for line in _notes_lines(description):
        if _NOTES_BOILERPLATE.search(line):
            continue
        if _NOTES_HEADER.match(line):
            in_sponsor_section = True
            cue_lines.append(line.rstrip(":"))
            continue
        if (
            in_sponsor_section
            and _NOTES_URL.search(line)
            and not _has_sponsor_link(line)
        ):
            in_sponsor_section = False
        if in_sponsor_section or _NOTES_CUE.search(line):
            cue_lines.append(line)
        elif _has_sponsor_link(line):
            link_lines.append(line)
        elif len(line) > 120:
            in_sponsor_section = False
    # Sponsor sections and promo wording first, so a long list of article
    # links cannot push them past the length cap.
    unique = list(dict.fromkeys(cue_lines + link_lines))
    text = " | ".join(unique)
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1].rsplit(" ", 1)[0] + "…"


def sponsor_names_from_ad_lines(
    lines: list[AdLine],
    *,
    feed_title: str | None,
    feed_author: str | None,
    feed_rss_url: str | None,
    limit: int = KNOWN_SPONSORS_LIMIT,
) -> list[str]:
    """Sponsor names found in a feed's earlier ad segments, most frequent first."""
    if not lines:
        return []
    identity = feed_identity(feed_title, feed_author, feed_rss_url)
    ranked = top_sponsors(
        lines,
        {line.feed_id: identity for line in lines},
        {},
        limit=limit + len(identity),
    )
    own_names = {
        re.sub(r"[^a-z0-9]", "", part.lower())
        for part in (feed_title, feed_author)
        if part
    }
    own_names.discard("")
    # top_sponsors drops exact identity matches; a label inside the show's
    # name ("macadmins" in "Mac Admins Podcast") is the show too.
    return [
        entry["name"]
        for entry in ranked
        if not (
            len(entry["domain"]) >= 4
            and any(entry["domain"] in own for own in own_names)
        )
    ][:limit]


def build_prompt_context(
    *,
    feed_title: str | None,
    feed_description: str | None,
    episode_title: str | None,
    episode_description: str | None,
    known_sponsors: list[str],
    feed_hint: str | None,
) -> dict[str, str]:
    """Template variables for ``user_prompt.jinja``."""
    return {
        "feed_title": (feed_title or "").strip(),
        "feed_description": _plain_text(feed_description, FEED_DESCRIPTION_MAX_CHARS),
        "episode_title": (episode_title or "").strip(),
        "episode_notes": episode_notes_sponsor_text(episode_description),
        "known_sponsors": ", ".join(known_sponsors),
        "feed_hint": _plain_text(feed_hint, FEED_HINT_MAX_CHARS),
    }
