"""Ad categories the classifier assigns, and whether each is cut.

Sponsors are always cut. Cross-promos (other shows' trailers and promos) and
self-promos (the show's own plugs and credits) follow a global setting that a
feed can override.
"""

from __future__ import annotations

from typing import Any, Literal

AdCategory = Literal["sponsor", "cross_promo", "self_promo"]
PromoAction = Literal["cut", "keep"]
AD_CATEGORIES: tuple[AdCategory, ...] = ("sponsor", "cross_promo", "self_promo")
PROMO_ACTIONS: tuple[PromoAction, ...] = ("cut", "keep")
FEED_HINT_MAX_CHARS = 500


def normalize_category(value: Any) -> AdCategory:
    """Map a model-supplied category onto a known one; unknown means sponsor."""
    text = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    if text in ("cross_promo", "crosspromo", "cross_promotion"):
        return "cross_promo"
    if text in ("self_promo", "selfpromo", "self_promotion"):
        return "self_promo"
    return "sponsor"


def resolve_promo_action(
    category: AdCategory,
    *,
    feed_override: str | None,
    global_default: str,
) -> PromoAction:
    """Whether a segment of ``category`` is cut."""
    if category == "sponsor":
        return "cut"
    if feed_override in PROMO_ACTIONS:
        return feed_override  # type: ignore[return-value]
    return "keep" if global_default == "keep" else "cut"
