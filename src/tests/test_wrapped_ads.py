from app.wrapped_ads import AdLine, feed_identity, most_repeated_ad, top_sponsors


def _lines(*items: tuple[int, int, str]) -> list[AdLine]:
    return [AdLine(post_id=p, feed_id=f, text=t) for p, f, t in items]


def test_sponsors_ranked_by_episodes_with_spoken_domain() -> None:
    lines = _lines(
        (1, 10, "Head to statefarm.com to get a quote."),
        (1, 10, "Like a good neighbor, State Farm is there."),
        (2, 10, "Visit statefarm.com today."),
        (3, 20, "Go to quince.com slash show."),
        (2, 10, "That's quince.com for free shipping."),
        (4, 20, "Q-U-I-N-C-E.com for 365-day returns."),
        (5, 20, "Learn more at Simply Safe.com."),
        (6, 20, "Visit simplysafe.com slash podcast."),
    )

    result = top_sponsors(lines, {}, {10: "Show A", 20: "Show B"})

    assert [(s["domain"], s["episodes"], s["shows"]) for s in result] == [
        ("quince", 3, 2),
        ("simplysafe", 2, 1),
        ("statefarm", 2, 1),
    ]
    assert result[0]["top_show"] == "Show B"
    assert result[2]["name"] == "State Farm"
    assert result[1]["name"] == "Simply Safe"


def test_sponsors_skip_platforms_and_shows_promoting_themselves() -> None:
    lines = _lines(
        (1, 10, "Support us at patreon.com slash show."),
        (2, 10, "Get the book at romanmars.com."),
        (3, 10, "Hear more at simplecast.com."),
        (4, 10, "Try article.com slash 99."),
    )
    identities = {
        10: feed_identity(
            "99% Invisible", "Roman Mars", "https://feeds.example-host.com/abc"
        )
    }

    result = top_sponsors(lines, identities, {10: "99% Invisible"})

    assert [s["domain"] for s in result] == ["article"]


def test_unmatched_spelled_out_domain_is_dropped() -> None:
    lines = _lines((1, 10, "That's h-e-l-p.com for ten percent off."))

    assert top_sponsors(lines, {}, {}) == []


def test_feed_identity_does_not_match_inside_words() -> None:
    names = feed_identity("Matter of Fact", None, "https://feeds.example.com/x")

    assert "att" not in names
    assert names == {"matteroffact", "feeds", "example", "com"}


def test_most_repeated_ad_counts_episodes_not_reads() -> None:
    jingle = "Like a good neighbor, State Farm is there."
    lines = _lines(
        (1, 10, jingle),
        (1, 10, jingle),
        (2, 10, "like a good neighbor state farm is there"),
        (3, 20, "Like a good neighbor... State Farm is there!"),
        (1, 10, "Now available in Canada and the UK too."),
        (2, 10, "Now available in Canada and the UK too."),
        (3, 20, "Short line."),
        (4, 20, "Short line."),
    )

    result = most_repeated_ad(lines)

    assert result == {"text": jingle, "episodes": 3, "shows": 2}


def test_most_repeated_ad_needs_a_repeat() -> None:
    lines = _lines((1, 10, "This line only ever ran once in one show."))

    assert most_repeated_ad(lines) is None


def test_self_promotion_only_excluded_on_the_promoting_show() -> None:
    lines = _lines(
        (1, 10, "Get tickets at nosuchthing.com."),
        (2, 20, "Support comes from nosuchthing.com."),
    )
    identities = {10: feed_identity("No Such Thing", None, None)}

    result = top_sponsors(lines, identities, {10: "No Such Thing", 20: "Other"})

    assert [(s["domain"], s["episodes"], s["top_show"]) for s in result] == [
        ("nosuchthing", 1, "Other")
    ]
