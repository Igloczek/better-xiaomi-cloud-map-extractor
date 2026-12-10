"""The integration's texts (translations/en.json) and the check that a flow result can be shown."""

from __future__ import annotations

import json
import string
from pathlib import Path

import voluptuous as vol
from homeassistant.data_entry_flow import FlowResultType


TRANSLATIONS = json.loads(
    (Path(__file__).parents[1] / "custom_components/better_xiaomi_cloud_map_extractor/translations/en.json").read_text()
)


# Reasons Home Assistant translates itself.
COMMON_ABORTS = {"already_configured", "already_in_progress"}


def _placeholders(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


def assert_renders(texts: dict, result: dict) -> None:
    """The frontend can show this flow result: every text exists and gets each placeholder it uses.

    A missing placeholder shows as `MISSING_VALUE` in the frontend (the QR login step, upstream #795).
    """
    texts = {"abort": {}, "error": {}, "step": {}, "progress": {}, **texts}
    kind, step_id = result["type"], result.get("step_id")
    provided = set(result.get("description_placeholders") or {})
    if kind is FlowResultType.ABORT:
        reason = result["reason"]
        assert reason in COMMON_ABORTS or reason in texts["abort"], f"abort reason {reason!r} is not translated"
        used = [texts["abort"].get(reason, "")]
    elif kind is FlowResultType.SHOW_PROGRESS:
        used = [texts["progress"][result["progress_action"]]]
    elif kind in (FlowResultType.FORM, FlowResultType.MENU):
        step = texts["step"].get(step_id)
        assert step is not None, f"step {step_id!r} is not translated"
        used = [step.get("title", ""), step.get("description", "")]
        for error in (result.get("errors") or {}).values():
            assert error in texts["error"], f"error {error!r} of step {step_id!r} is not translated"
        for option in result.get("menu_options") or []:
            assert option in step.get("menu_options", {}), f"menu option {option!r} is not translated"
        # A form field without a label shows its raw key.
        fields = result.get("data_schema") if kind is FlowResultType.FORM else None
        for field in (fields or vol.Schema({})).schema:
            if step_id == "room_colors_step2" and str(field).isdigit():
                continue  # one field per room, labelled with the room id itself
            assert str(field) in step.get("data", {}), f"field {str(field)!r} of step {step_id!r} has no label"
    else:
        return
    missing = set().union(*(_placeholders(text) for text in used)) - provided
    assert not missing, f"{kind} {step_id or result.get('reason')!r} lacks placeholders {sorted(missing)}"
