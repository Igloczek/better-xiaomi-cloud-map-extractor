"""Texts that translations/en.json must repeat stay the same in every copy.

Home Assistant translations can't reference each other, so each repair issue that opens the shared
vacuum lookup fix flow (`repairs.VacuumLookupRepairFlow`) carries its own copy of the flow's steps
and errors. An edit to one copy must reach all of them, or the same step reads differently
depending on which repair the user opened.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from custom_components.better_xiaomi_cloud_map_extractor.issues import (
    PERSISTENT_FAILURES,
    UNFIXABLE_FAILURES,
    VACUUM_UNREACHABLE,
)

TRANSLATIONS = Path(__file__).parents[1] / "custom_components/better_xiaomi_cloud_map_extractor/translations/en.json"

# The repairs that open the lookup fix flow (`repairs.async_create_fix_flow`).
LOOKUP_REPAIRS = tuple(failure for failure in PERSISTENT_FAILURES if failure not in UNFIXABLE_FAILURES)
# Deliberately different: the unreachable repair says why it asks for the address and token.
OWN_TEXTS = {(VACUUM_UNREACHABLE, "step.vacuum.description")}


def _flatten(tree: dict[str, Any], prefix: str = "") -> dict[str, str]:
    flat: dict[str, str] = {}
    for key, value in tree.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            flat |= _flatten(value, f"{path}.")
        else:
            flat[path] = value
    return flat


def test_vacuum_lookup_fix_flow_texts_match_in_every_repair() -> None:
    issues = json.loads(TRANSLATIONS.read_text())["issues"]
    copies = {failure: _flatten(issues[failure]["fix_flow"]) for failure in LOOKUP_REPAIRS}
    reference_failure = LOOKUP_REPAIRS[0]
    reference = copies[reference_failure]

    for failure, texts in copies.items():
        assert texts.keys() == reference.keys(), failure
        differing = {
            path for path, text in texts.items()
            if text != reference[path] and (failure, path) not in OWN_TEXTS
        }
        assert differing == set(), f"{failure} differs from {reference_failure}"


def test_unfixable_repairs_have_no_fix_flow_texts() -> None:
    """They have no fix flow, so a copy there would be a stale one nobody checks."""
    issues = json.loads(TRANSLATIONS.read_text())["issues"]

    assert [failure for failure in UNFIXABLE_FAILURES if "fix_flow" in issues[failure]] == []


def test_texts_meant_to_differ_still_exist() -> None:
    issues = json.loads(TRANSLATIONS.read_text())["issues"]

    for failure, path in OWN_TEXTS:
        assert path in _flatten(issues[failure]["fix_flow"]), (failure, path)


def test_fixable_repairs_have_their_text_in_the_fix_flow() -> None:
    """hassfest rejects an issue with both a description and a fix flow (`cloud_refused` once had both):
    a fixable issue's text is its fix flow's first step."""
    issues = json.loads(TRANSLATIONS.read_text())["issues"]

    assert [key for key, issue in issues.items() if "fix_flow" in issue and "description" in issue] == []
