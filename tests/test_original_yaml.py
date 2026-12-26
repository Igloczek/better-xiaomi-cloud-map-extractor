"""The original's v2 YAML block left in configuration.yaml after the import.

Users who came from v2 have `camera: - platform: xiaomi_cloud_map_extractor` in their YAML (the
original imported it into an entry). Once that vacuum runs here and the original is uninstalled,
Home Assistant logs "Platform error: camera - Integration 'xiaomi_cloud_map_extractor' not found" at
every start, and core raises no repair for a missing platform. A Repairs issue names the block,
shows it with the credentials redacted, and says removing it is safe.

The YAML is loaded from real files through Home Assistant's loader, so `!secret`, includes and the
file and line annotations behave as on an installation.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from homeassistant import config as conf_util
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from .harness import MockConfigEntry

from custom_components.better_xiaomi_cloud_map_extractor.const import DOMAIN, ORIGINAL_DOMAIN

from .const import ENTRY_DATA, HOST, MAC, PASSWORD, TOKEN, USERNAME
from .maps import shown_map
from .original_entries import OPTIONS, YAML, add_original, install_original

ORIGINAL_BLOCK = f"""\
  - platform: xiaomi_cloud_map_extractor
    host: {HOST}
    token: !secret vacuum_token
    username: {USERNAME}
    password: !secret xiaomi_password
    country: de
    name: Living room map
    colors:
      color_map_wall: [23, 23, 23]
"""
SECRETS = f"vacuum_token: {TOKEN}\nxiaomi_password: {PASSWORD}\n"


async def _start(hass: HomeAssistant, tmp_path: Path, configuration: str) -> dict[str, Any]:
    """Load configuration.yaml like a start does and set up camera and this integration with it."""
    (tmp_path / "configuration.yaml").write_text(configuration)
    (tmp_path / "secrets.yaml").write_text(SECRETS)
    hass.config.config_dir = str(tmp_path)
    config = await conf_util.async_hass_config_yaml(hass)
    assert await async_setup_component(hass, "camera", config)
    assert await async_setup_component(hass, DOMAIN, config)
    await hass.async_block_till_done()
    return config


def _imported_entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=MAC, title="Living room vacuum", data=ENTRY_DATA, options=OPTIONS)
    entry.add_to_hass(hass)
    return entry


def _yaml_issue(hass: HomeAssistant, entry: MockConfigEntry) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, f"original_yaml_{entry.entry_id}")


async def test_leftover_original_yaml_after_uninstalling_the_original_raises_a_repair(
    hass: HomeAssistant, map_connector: MagicMock, tmp_path: Path
) -> None:
    """The maintainer's state: imported, original entry deleted and uninstalled, YAML still there."""
    entry = _imported_entry(hass)

    await _start(hass, tmp_path, f"homeassistant:\n\ncamera:\n{ORIGINAL_BLOCK}")

    # Rendering the block never stands in the way of the map.
    assert entry.state is ConfigEntryState.LOADED
    issue = _yaml_issue(hass, entry)
    assert issue is not None
    assert not issue.is_fixable
    assert issue.translation_key == "original_yaml"
    assert issue.severity is ir.IssueSeverity.WARNING
    placeholders = issue.translation_placeholders
    assert placeholders["name"] == "Living room vacuum"
    assert placeholders["file"] == "configuration.yaml"
    assert placeholders["line"] == "4"
    snippet = placeholders["snippet"]
    assert snippet.startswith("```yaml\ncamera:\n  - platform: xiaomi_cloud_map_extractor\n")
    assert f"host: {HOST}" in snippet
    assert "name: Living room map" in snippet
    assert "color_map_wall" in snippet
    for secret in (TOKEN, PASSWORD, USERNAME):
        assert secret not in snippet
    assert "token: <redacted>" in snippet


async def test_the_block_is_found_in_an_included_file(
    hass: HomeAssistant, map_connector: MagicMock, tmp_path: Path
) -> None:
    entry = _imported_entry(hass)
    block = "".join(line[2:] for line in ORIGINAL_BLOCK.splitlines(keepends=True))
    (tmp_path / "cameras.yaml").write_text(f"- platform: generic\n  still_image_url: http://example.com/a.jpg\n{block}")

    await _start(hass, tmp_path, "camera: !include cameras.yaml\n")

    placeholders = _yaml_issue(hass, entry).translation_placeholders
    assert (placeholders["file"], placeholders["line"]) == ("cameras.yaml", "3")
    assert "generic" not in placeholders["snippet"]


async def test_no_repair_without_the_originals_yaml(
    hass: HomeAssistant, map_connector: MagicMock, tmp_path: Path
) -> None:
    entry = _imported_entry(hass)

    await _start(hass, tmp_path, f"camera:\n{ORIGINAL_BLOCK.replace('xiaomi_cloud_map_extractor', DOMAIN)}")

    assert _yaml_issue(hass, entry) is None


async def test_no_repair_for_a_block_of_a_vacuum_that_is_not_set_up_here(
    hass: HomeAssistant, map_connector: MagicMock, tmp_path: Path
) -> None:
    """The original still runs that vacuum from its YAML: removing the block is not ours to say."""
    entry = _imported_entry(hass)
    other = ORIGINAL_BLOCK.replace(HOST, "192.168.1.77").replace("!secret vacuum_token", "ffffffffffffffff")

    await _start(hass, tmp_path, f"camera:\n{other}")

    assert _yaml_issue(hass, entry) is None
    assert [i for i in ir.async_get(hass).issues.values() if i.domain == DOMAIN] == []


async def test_removing_the_entry_removes_the_repair(
    hass: HomeAssistant, map_connector: MagicMock, tmp_path: Path
) -> None:
    entry = _imported_entry(hass)
    await _start(hass, tmp_path, f"camera:\n{ORIGINAL_BLOCK}")
    assert _yaml_issue(hass, entry) is not None

    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert _yaml_issue(hass, entry) is None


@pytest.mark.parametrize("installed", [False, True], ids=["original_not_installed", "original_installed"])
async def test_import_tells_about_the_yaml_before_the_uninstall(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock, tmp_path: Path, installed: bool
) -> None:
    """Once the imported vacuum shows its map, both repairs are up, and the one saying "uninstall the original"
    says to remove the YAML block first, so nobody lands in the platform error."""
    map_connector.get_data.return_value = shown_map()
    original = add_original(hass, hass_storage, YAML)
    if installed:
        install_original(hass)
    await _start(hass, tmp_path, f"camera:\n{ORIGINAL_BLOCK}")
    assert [i for i in ir.async_get(hass).issues.values() if i.domain == DOMAIN] == []

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "import_original"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"original_entry": original.entry_id})
    await hass.async_block_till_done()
    entry = result["result"]

    left = ir.async_get(hass).async_get_issue(DOMAIN, f"original_left_{original.entry_id}")
    assert left.translation_key == "original_left_yaml"
    assert left.translation_placeholders["file"] == "configuration.yaml"
    assert _yaml_issue(hass, entry) is not None

    # Deleting the original entry keeps the YAML repair: the block is still there.
    assert await hass.config_entries.async_remove(original.entry_id)
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"original_left_{original.entry_id}") is None
    assert _yaml_issue(hass, entry) is not None


async def test_original_left_without_yaml_keeps_its_text(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock, tmp_path: Path
) -> None:
    map_connector.get_data.return_value = shown_map()
    original = add_original(hass, hass_storage, YAML)
    await _start(hass, tmp_path, "homeassistant:\n")

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "import_original"})
    await hass.config_entries.flow.async_configure(result["flow_id"], {"original_entry": original.entry_id})
    await hass.async_block_till_done()

    left = ir.async_get(hass).async_get_issue(DOMAIN, f"original_left_{original.entry_id}")
    assert left.translation_key == "original_left"


async def test_leftover_original_at_startup_mentions_the_yaml(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock, tmp_path: Path
) -> None:
    """A restart after the import, original entry still disabled: the startup issue says it too."""
    map_connector.get_data.return_value = shown_map()
    original = add_original(hass, hass_storage, YAML)
    await hass.config_entries.async_set_disabled_by(original.entry_id, config_entries.ConfigEntryDisabler.USER)
    entry = _imported_entry(hass)

    await _start(hass, tmp_path, f"camera:\n{ORIGINAL_BLOCK}")

    assert ir.async_get(hass).async_get_issue(DOMAIN, f"original_left_{original.entry_id}").translation_key == (
        "original_left_yaml"
    )
    assert _yaml_issue(hass, entry) is not None
    assert hass.config_entries.async_entries(ORIGINAL_DOMAIN) == [original]


async def test_leftover_original_yaml_is_instruction_only_and_never_touches_files(
    hass: HomeAssistant, map_connector: MagicMock, tmp_path: Path
) -> None:
    """The repair tells the user what to delete and never edits or backs up user YAML files."""
    entry = _imported_entry(hass)
    configuration = f"homeassistant:\n  name: Home\n\ncamera:\n{ORIGINAL_BLOCK}"
    await _start(hass, tmp_path, configuration)

    issue = _yaml_issue(hass, entry)
    assert issue is not None
    assert not issue.is_fixable
    assert issue.data is None
    assert (tmp_path / "configuration.yaml").read_text() == configuration
    names = await hass.async_add_executor_job(lambda: sorted(p.name for p in tmp_path.iterdir()))
    assert names == ["configuration.yaml", "secrets.yaml"]


@pytest.mark.parametrize("own_first", [True, False])
async def test_the_repair_shows_the_vacuums_own_block_when_blocks_share_a_token(
    hass: HomeAssistant, map_connector: MagicMock, tmp_path: Path, own_first: bool
) -> None:
    """v2 YAML needs a token even where none is used, so users repeat one."""
    entry = _imported_entry(hass)
    other = ORIGINAL_BLOCK.replace(HOST, "192.168.1.77")
    blocks = [ORIGINAL_BLOCK, other] if own_first else [other, ORIGINAL_BLOCK]

    await _start(hass, tmp_path, "camera:\n" + "".join(blocks))

    snippet = _yaml_issue(hass, entry).translation_placeholders["snippet"]
    assert f"host: {HOST}\n" in snippet
    assert "192.168.1.77" not in snippet


OTHER_HOST = "192.168.1.77"
OTHER_MAC = "11:22:33:44:55:66"
MOVED = "192.168.1.200"


def _add_entry(hass: HomeAssistant, domain: str, host: str, mac: str | None, disabled: bool = False) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=domain,
        unique_id=mac,
        title=f"Vacuum at {host}",
        data={**ENTRY_DATA, "host": host, "mac": mac, "device_id": "987" if mac == OTHER_MAC else "428789378"},
        options=OPTIONS,
        disabled_by=config_entries.ConfigEntryDisabler.USER if disabled else None,
    )
    entry.add_to_hass(hass)
    return entry


@pytest.mark.parametrize("original", ["deleted", "with_mac", "without_mac"])
@pytest.mark.parametrize("capitals", [False, True], ids=["as_listed", "token_in_capitals"])
async def test_a_moved_vacuum_still_finds_its_block_by_a_unique_token(
    hass: HomeAssistant, map_connector: MagicMock, tmp_path: Path, original: str, capitals: bool
) -> None:
    """The original's disabled entry keeps the old address; it is the same vacuum, not another one."""
    entry = _add_entry(hass, DOMAIN, MOVED, MAC)
    if original != "deleted":
        _add_entry(hass, ORIGINAL_DOMAIN, HOST, MAC if original == "with_mac" else None, disabled=True)
    block = ORIGINAL_BLOCK.replace("!secret vacuum_token", TOKEN.upper()) if capitals else ORIGINAL_BLOCK

    await _start(hass, tmp_path, f"camera:\n{block}")

    assert f"host: {HOST}\n" in _yaml_issue(hass, entry).translation_placeholders["snippet"]


async def test_a_token_in_several_blocks_shows_none_of_them(
    hass: HomeAssistant, map_connector: MagicMock, tmp_path: Path
) -> None:
    entry = _add_entry(hass, DOMAIN, MOVED, MAC)

    await _start(hass, tmp_path, f"camera:\n{ORIGINAL_BLOCK}{ORIGINAL_BLOCK.replace(HOST, OTHER_HOST)}")

    assert _yaml_issue(hass, entry) is None


@pytest.mark.parametrize(
    ("domain", "mac"),
    [(DOMAIN, OTHER_MAC), (ORIGINAL_DOMAIN, OTHER_MAC), (ORIGINAL_DOMAIN, None)],
    ids=["here", "original", "original_without_mac"],
)
async def test_the_block_of_another_vacuum_with_the_same_token_is_not_shown(
    hass: HomeAssistant, map_connector: MagicMock, tmp_path: Path, domain: str, mac: str | None
) -> None:
    entry = _add_entry(hass, DOMAIN, MOVED, MAC)
    other = _add_entry(hass, domain, OTHER_HOST, mac)

    await _start(hass, tmp_path, f"camera:\n{ORIGINAL_BLOCK.replace(HOST, OTHER_HOST)}")

    assert _yaml_issue(hass, entry) is None
    if domain == DOMAIN:
        assert _yaml_issue(hass, other) is not None


async def test_the_delete_advice_does_not_name_the_block_of_another_vacuum(
    hass: HomeAssistant, hass_storage: dict[str, Any], map_connector: MagicMock, tmp_path: Path
) -> None:
    """The original's own block is already gone; the one left has the same token."""
    map_connector.get_data.return_value = shown_map()
    original = add_original(hass, hass_storage, YAML)
    await hass.config_entries.async_set_disabled_by(original.entry_id, config_entries.ConfigEntryDisabler.USER)
    _imported_entry(hass)
    _add_entry(hass, ORIGINAL_DOMAIN, OTHER_HOST, OTHER_MAC)

    await _start(hass, tmp_path, f"camera:\n{ORIGINAL_BLOCK.replace(HOST, OTHER_HOST)}")

    left = ir.async_get(hass).async_get_issue(DOMAIN, f"original_left_{original.entry_id}")
    assert left.translation_key == "original_left"


NEW_TOKEN = "e" * 32
Z = "0" * 32  # made up, repeated
X_BLOCK, Y_BLOCK = (HOST, TOKEN), (OTHER_HOST, NEW_TOKEN)
# (address, token) of the vacuum, of another vacuum's entry if there is one, of the blocks, and the one to show.
Settings = tuple[str, str]
CASES: dict[str, tuple[Settings, Settings | None, list[Settings], Settings | None]] = {
    "both": (X_BLOCK, None, [X_BLOCK], X_BLOCK),
    "both_beats_a_token": (X_BLOCK, None, [(OTHER_HOST, TOKEN), X_BLOCK], X_BLOCK),
    "new_token": ((HOST, "d" * 32), None, [X_BLOCK], X_BLOCK),
    "new_token_next_to_another": ((HOST, "d" * 32), Y_BLOCK, [Y_BLOCK, X_BLOCK], X_BLOCK),
    "new_address": ((MOVED, TOKEN), None, [X_BLOCK], X_BLOCK),
    "new_address_next_to_another": ((MOVED, TOKEN), Y_BLOCK, [Y_BLOCK, X_BLOCK], X_BLOCK),
    "swapped_addresses": ((MOVED, TOKEN), (HOST, NEW_TOKEN), [Y_BLOCK, X_BLOCK], X_BLOCK),
    "swapped_addresses_other_token_new": ((OTHER_HOST, TOKEN), (HOST, "d" * 32), [X_BLOCK, Y_BLOCK], None),
    "swapped_addresses_other_token_new_own_last": ((OTHER_HOST, TOKEN), (HOST, "d" * 32), [Y_BLOCK, X_BLOCK], None),
    "made_up_token_new_address": ((MOVED, Z), (OTHER_HOST, Z), [(OTHER_HOST, Z), (HOST, Z)], (HOST, Z)),
    "made_up_token_real_one_saved": ((HOST, TOKEN), (OTHER_HOST, Z), [(OTHER_HOST, Z), (HOST, Z)], (HOST, Z)),
    "made_up_token_real_one_saved_other_moved": ((HOST, TOKEN), (MOVED, Z), [(OTHER_HOST, Z), (HOST, Z)], (HOST, Z)),
    "made_up_token_only_anothers_left": ((MOVED, Z), (OTHER_HOST, Z), [(OTHER_HOST, Z)], None),
    "made_up_token_only_anothers_left_real_one_saved": ((MOVED, Z), (OTHER_HOST, NEW_TOKEN), [(OTHER_HOST, Z)], None),
    "made_up_token_several_left": ((MOVED, Z), None, [(OTHER_HOST, Z), (HOST, Z)], None),
    "at_anothers_old_address_own_first": ((OTHER_HOST, TOKEN), (MOVED, NEW_TOKEN), [X_BLOCK, Y_BLOCK], X_BLOCK),
    "at_anothers_old_address_own_last": ((OTHER_HOST, TOKEN), (MOVED, NEW_TOKEN), [Y_BLOCK, X_BLOCK], X_BLOCK),
    "at_anothers_old_address_own_deleted": ((OTHER_HOST, TOKEN), (MOVED, NEW_TOKEN), [Y_BLOCK], None),
    "at_an_address_of_no_entry_own_last": ((OTHER_HOST, TOKEN), None, [Y_BLOCK, X_BLOCK], X_BLOCK),
}


@pytest.mark.parametrize("other_domain", [DOMAIN, ORIGINAL_DOMAIN], ids=["other_here", "other_in_original"])
@pytest.mark.parametrize("case", CASES)
async def test_both_repairs_only_name_the_vacuums_own_block(
    hass: HomeAssistant, map_connector: MagicMock, tmp_path: Path, case: str, other_domain: str
) -> None:
    """The leftover YAML repair looks with the entry here, step 1 of the delete advice with the original's."""
    (host, token), other, blocks, shown = CASES[case]
    map_connector.get_data.return_value = shown_map()
    data = {**ENTRY_DATA, "host": host, "token": token}
    original = MockConfigEntry(
        domain=ORIGINAL_DOMAIN, unique_id=MAC, data=data, disabled_by=config_entries.ConfigEntryDisabler.USER
    )
    original.add_to_hass(hass)
    entry = MockConfigEntry(domain=DOMAIN, unique_id=MAC, data=data, options=OPTIONS)
    entry.add_to_hass(hass)
    if other is not None:
        settings = {"host": other[0], "token": other[1], "mac": OTHER_MAC, "device_id": "987"}
        MockConfigEntry(
            domain=other_domain, unique_id=OTHER_MAC, data={**ENTRY_DATA, **settings}, options=OPTIONS
        ).add_to_hass(hass)

    items = "".join(f'  - platform: {ORIGINAL_DOMAIN}\n    host: {h}\n    token: "{t}"\n' for h, t in blocks)
    await _start(hass, tmp_path, f"camera:\n{items}")

    line = None if shown is None else str(2 + 3 * blocks.index(shown))
    issue = _yaml_issue(hass, entry)
    assert (issue and issue.translation_placeholders["line"]) == line
    left = ir.async_get(hass).async_get_issue(DOMAIN, f"original_left_{original.entry_id}")
    assert left.translation_key == ("original_left" if shown is None else "original_left_yaml")
    assert left.translation_placeholders.get("line") == line


@pytest.mark.parametrize("original_token", [TOKEN, NEW_TOKEN], ids=["same_token", "login_saved_a_new_token"])
async def test_the_disabled_original_without_mac_does_not_claim_its_imports_block(
    hass: HomeAssistant, map_connector: MagicMock, tmp_path: Path, original_token: str
) -> None:
    original = _add_entry(hass, ORIGINAL_DOMAIN, HOST, None, disabled=True)
    hass.config_entries.async_update_entry(original, data={**original.data, "token": original_token})
    entry = _imported_entry(hass)

    await _start(hass, tmp_path, "camera:\n" + ORIGINAL_BLOCK.replace("!secret vacuum_token", original_token))

    assert _yaml_issue(hass, entry) is not None
