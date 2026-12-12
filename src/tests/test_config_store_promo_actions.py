from typing import Any

from app.extensions import db
from app.models import LLMSettings
from shared import defaults as DEFAULTS


def test_llm_config_exposes_promo_action_defaults(app: Any) -> None:
    with app.app_context():
        app.config["PODLY_APP_ROLE"] = "writer"

        from app.config_store import read_combined

        payload = read_combined()

    assert payload["llm"]["self_promo_action"] == DEFAULTS.SELF_PROMO_ACTION
    assert payload["llm"]["cross_promo_action"] == DEFAULTS.CROSS_PROMO_ACTION


def test_llm_config_updates_promo_actions_and_ignores_unknown_values(
    app: Any,
) -> None:
    with app.app_context():
        app.config["PODLY_APP_ROLE"] = "writer"

        from app.config_store import read_combined, update_combined

        read_combined()
        payload = update_combined(
            {"llm": {"self_promo_action": "cut", "cross_promo_action": "beep"}}
        )
        row = db.session.get(LLMSettings, 1)
        assert row is not None
        stored = (row.self_promo_action, row.cross_promo_action)

    assert payload["llm"]["self_promo_action"] == "cut"
    assert payload["llm"]["cross_promo_action"] == DEFAULTS.CROSS_PROMO_ACTION
    assert stored == ("cut", DEFAULTS.CROSS_PROMO_ACTION)
