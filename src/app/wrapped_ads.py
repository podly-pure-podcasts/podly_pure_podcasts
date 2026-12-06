"""Sponsor and repeated-ad insights for Wrapped, read from transcript lines
the classifier labelled as ads. Deterministic text matching only; no LLM calls.

Ad reads nearly always say the sponsor's web address, so sponsors are counted
by the domains spoken in ad lines (``quince.com``, ``statefarm.com``).
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

_DOMAIN = re.compile(
    r"\b(?:([a-z0-9]+)\s)?([a-z0-9][a-z0-9-]{0,40})\s?\.\s?"
    r"(?:com|org|net|co|io|ai|app|fm|tv|us)\b",
    re.IGNORECASE,
)
_SPELLED_OUT = re.compile(r"^(?:[a-z0-9]{1,2}-)+[a-z0-9]{1,2}$")
_TLD_HINT = re.compile(r"\.\s?(?:com|org|net|co|io|ai|app|fm|tv|us)\b", re.IGNORECASE)
_PUNCT_TO_SPACE = str.maketrans(
    {ch: " " for ch in '!"#$%&()*+,-./:;<=>?@[\\]^_`{|}~‘“”–—…'}
)

# Platforms and podcast hosts named in promos and housekeeping rather than
# sponsor reads.
NON_SPONSOR_DOMAINS = frozenset(
    {
        "acast",
        "apple",
        "applepodcasts",
        "audioboom",
        "iheart",
        "iheartradio",
        "instagram",
        "megaphone",
        "omny",
        "omnystudio",
        "patreon",
        "podcasts",
        "simplecast",
        "siriusxm",
        "spotify",
        "supercast",
        "tiktok",
        "twitter",
        "youtube",
    }
)

MIN_REPEAT_TOKENS = 6
TOP_SPONSORS = 5


@dataclass(frozen=True)
class AdLine:
    post_id: int
    feed_id: int
    text: str


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def _domain_hits(lines: Iterable[AdLine]) -> dict[str, set[int]]:
    """Domain label -> post ids where an ad line says it."""
    raw: list[tuple[int, str | None, str]] = []
    single: set[str] = set()
    for line in lines:
        if not _TLD_HINT.search(line.text):
            continue
        for match in _DOMAIN.finditer(line.text):
            prev = match.group(1).lower() if match.group(1) else None
            label = match.group(2).lower()
            raw.append((line.post_id, prev, label))
            if not _SPELLED_OUT.match(label):
                single.add(label)

    hits: dict[str, set[int]] = defaultdict(set)
    for post_id, prev, spoken in raw:
        label = spoken
        if prev and prev + spoken in single:
            label = prev + spoken
        elif _SPELLED_OUT.match(spoken):
            label = spoken.replace("-", "")
            if label not in single:
                continue
        hits[label].add(post_id)
    return hits


def _display_name(label: str, texts: Iterable[str]) -> str:
    """Most common capitalised spelling of the brand in the ad text."""
    pattern = re.compile(
        r"\b" + r"[\s-]?".join(re.escape(ch) for ch in label) + r"\b", re.IGNORECASE
    )
    spellings: Counter[str] = Counter()
    for text in texts:
        for match in pattern.finditer(text):
            found = match.group(0)
            if found != found.lower():
                spellings[found] += 1
    if spellings:
        return spellings.most_common(1)[0][0]
    return label.capitalize()


def top_sponsors(
    lines: list[AdLine],
    identities: dict[int, set[str]],
    feed_titles: dict[int, str],
    limit: int = TOP_SPONSORS,
) -> list[dict[str, Any]]:
    """Sponsors ranked by how many episodes carried their ad.

    ``feed_identity`` maps a feed id to the names it goes by (see
    :func:`feed_identity`); a domain matching one is the show promoting itself.
    """
    post_feed = {line.post_id: line.feed_id for line in lines}
    texts_by_post: dict[int, list[str]] = defaultdict(list)
    for line in lines:
        texts_by_post[line.post_id].append(line.text)
    ranked = []
    for label, hit_posts in _domain_hits(lines).items():
        if label in NON_SPONSOR_DOMAINS or len(label) < 2:
            continue
        # A show plugging its own site is not a sponsor there, but can still
        # be one on another show that runs its ads.
        post_ids = {
            p for p in hit_posts if label not in identities.get(post_feed[p], set())
        }
        if not post_ids:
            continue
        feed_ids = {post_feed[p] for p in post_ids}
        ranked.append((label, post_ids, feed_ids))
    ranked.sort(key=lambda item: (-len(item[1]), item[0]))

    results = []
    for label, post_ids, feed_ids in ranked[:limit]:
        texts = (text for p in post_ids for text in texts_by_post[p])
        top_feed = Counter(post_feed[p] for p in post_ids).most_common(1)[0][0]
        results.append(
            {
                "name": _display_name(label, texts),
                "domain": label,
                "episodes": len(post_ids),
                "shows": len(feed_ids),
                "top_show": feed_titles.get(top_feed),
            }
        )
    return results


def _tokens(text: str) -> list[str]:
    return text.lower().replace("’", "'").translate(_PUNCT_TO_SPACE).split()


def most_repeated_ad(lines: list[AdLine]) -> dict[str, Any] | None:
    """The ad line heard, word for word, in the most episodes."""
    episodes: dict[str, set[int]] = defaultdict(set)
    feeds: dict[str, set[int]] = defaultdict(set)
    original: dict[str, str] = {}
    for line in lines:
        tokens = _tokens(line.text)
        if len(tokens) < MIN_REPEAT_TOKENS:
            continue
        key = " ".join(tokens)
        episodes[key].add(line.post_id)
        feeds[key].add(line.feed_id)
        original.setdefault(key, line.text.strip())
    if not episodes:
        return None
    key = min(episodes, key=lambda k: (-len(episodes[k]), -len(feeds[k]), k))
    if len(episodes[key]) < 2:
        return None
    return {
        "text": original[key],
        "episodes": len(episodes[key]),
        "shows": len(feeds[key]),
    }


def feed_identity(
    title: str | None,
    author: str | None,
    rss_url: str | None,
) -> set[str]:
    """Names a show goes by: its squashed title and author, plus the site
    names in its feed URL host. Domains in the description are left out
    because descriptions often link sponsors."""
    names = {_squash(part) for part in (title, author) if part}
    if rss_url:
        host = re.sub(r"^[a-z]+://", "", rss_url.lower()).split("/", 1)[0]
        names.update(part for part in host.split(".") if part)
    names.discard("")
    return names
