import pytest

from shared.ad_categories import normalize_category, resolve_promo_action


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("sponsor", "sponsor"),
        ("cross_promo", "cross_promo"),
        ("Cross-Promo", "cross_promo"),
        ("self promo", "self_promo"),
        ("promotional_external", "sponsor"),
        (None, "sponsor"),
    ],
)
def test_normalize_category(value: object, expected: str) -> None:
    assert normalize_category(value) == expected


def test_sponsors_are_always_cut() -> None:
    assert (
        resolve_promo_action("sponsor", feed_override="keep", global_default="keep")
        == "cut"
    )


@pytest.mark.parametrize(
    ("feed_override", "global_default", "expected"),
    [
        (None, "keep", "keep"),
        (None, "cut", "cut"),
        ("cut", "keep", "cut"),
        ("keep", "cut", "keep"),
        ("bogus", "keep", "keep"),
    ],
)
def test_promo_action_feed_override_wins(
    feed_override: str | None, global_default: str, expected: str
) -> None:
    for category in ("self_promo", "cross_promo"):
        assert (
            resolve_promo_action(
                category, feed_override=feed_override, global_default=global_default
            )
            == expected
        )
