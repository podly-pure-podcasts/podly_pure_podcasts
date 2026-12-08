from datetime import UTC, datetime, timedelta

from app.wrapped_rhythm import clockwork

SHOWS = {
    1: {"feed_id": 1, "title": "Weekly", "image_url": None},
    2: {"feed_id": 2, "title": "Chaotic", "image_url": None},
    3: {"feed_id": 3, "title": "Rare", "image_url": None},
}


def test_clockwork_ranks_relative_deviation() -> None:
    start = datetime(2026, 1, 5, 7, tzinfo=UTC)
    weekly = [(1, start + timedelta(weeks=i, hours=i % 2)) for i in range(8)]
    chaotic_days = [0, 1, 9, 10, 25, 26, 40, 60]
    chaotic = [(2, start + timedelta(days=d)) for d in chaotic_days]
    rare = [(3, start + timedelta(weeks=i)) for i in range(3)]

    result = clockwork(weekly + chaotic + rare, SHOWS)

    assert result is not None
    assert result["steadiest"]["title"] == "Weekly"
    assert result["steadiest"]["releases"] == 8
    assert result["steadiest"]["typical_gap_seconds"] == 7 * 86400 + 3600
    assert result["most_erratic"]["title"] == "Chaotic"
    assert result["most_erratic"]["shortest_gap_seconds"] == 86400
    assert result["most_erratic"]["longest_gap_seconds"] == 20 * 86400


def test_clockwork_skips_shows_releasing_in_bursts() -> None:
    start = datetime(2026, 1, 5, tzinfo=UTC)
    burst = [(1, start + timedelta(minutes=i)) for i in range(10)]

    assert clockwork(burst, SHOWS) is None


def test_clockwork_names_no_erratic_show_when_scores_tie() -> None:
    start = datetime(2026, 1, 5, tzinfo=UTC)
    weekly = [(1, start + timedelta(weeks=i)) for i in range(7)]
    also_weekly = [(2, start + timedelta(weeks=i, hours=3)) for i in range(7)]

    result = clockwork(weekly + also_weekly, SHOWS)

    assert result is not None
    assert result["steadiest"]["typical_deviation_seconds"] == 0
    assert result["most_erratic"] is None
