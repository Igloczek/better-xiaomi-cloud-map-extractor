"""Maps that download but can't be read, update after update, raise a repair on every vendor (#209).

An unreadable map was only tried once per vendor, for its status, never until something had to reach the user.
"""

from __future__ import annotations

import contextlib
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.repairs import repairs_flow_manager
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from custom_components.better_xiaomi_cloud_map_extractor.connector.model import (
    XiaomiCloudMapExtractorConnectorStatus as Status,
    XiaomiCloudMapExtractorData,
)
from custom_components.better_xiaomi_cloud_map_extractor.const import DOMAIN
from custom_components.better_xiaomi_cloud_map_extractor.issues import (
    DATA_UNREADABLE,
    FAILURE_THRESHOLD,
    UNREADABLE_REPAIR_AFTER,
    entry_issue_id,
)

from .const import ENTRY_DATA, HOST, MAC, TOKEN
from .entries import OPTIONS
from .fake_xiaomi import FakeResponse
from .harness import MockConfigEntry
from .vacuum_home import MAP_URL, PARSER_DRAWN, VENDORS, Vendor

VIOMI = {"model": "viomi.vacuum.v8", "used_map_api": "VIOMI"}
# Its own format is Roidmi's.
VIOMI_S9 = {"model": "viomi.vacuum.v18", "used_map_api": "VIOMI"}
UNREADABLE = Status.FAILED_MAP_PARSING
# `setup_vacuum` replaces these with a stand-in that draws any bytes, no map included.
PARSERS = {cls: cls.decode_and_parse for cls in PARSER_DRAWN}
STEP = UNREADABLE_REPAIR_AFTER / (FAILURE_THRESHOLD - 1)


async def _loaded(
    hass: HomeAssistant, map_connector: MagicMock, first: Status = Status.FAILED_MAP_DOWNLOAD, **data
) -> MockConfigEntry:
    """Set up without a map so far, unless the `first` update brings one."""
    _answers(map_connector, first)
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=MAC, title="Vacuum", data={**ENTRY_DATA, **VIOMI, **data}, options=OPTIONS
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _answers(connector: MagicMock, status: Status, *, map_requested: bool = True) -> None:
    connector.get_data.return_value = XiaomiCloudMapExtractorData(status=status, map_requested=map_requested)


async def _update(
    freezer: FrozenDateTimeFactory, connector: MagicMock, entry: MockConfigEntry, *statuses: Status,
    every: timedelta = STEP, map_requested: bool = True,
) -> None:
    for status in statuses:
        _answers(connector, status, map_requested=map_requested)
        await entry.runtime_data.coordinator.async_refresh()
        freezer.tick(every)


def _issues(hass: HomeAssistant) -> set[str]:
    return {issue.translation_key for (domain, _), issue in ir.async_get(hass).issues.items() if domain == DOMAIN}


@pytest.mark.parametrize("vendor", VENDORS, ids=str)
async def test_every_vendor_raises_it_and_a_readable_map_clears_it(
    hass: HomeAssistant, setup_vacuum, freezer: FrozenDateTimeFactory, vendor: Vendor
) -> None:
    vacuum = setup_vacuum(vendor)
    await vacuum.setup()
    vacuum.home.start_cleaning()
    served = vacuum.home.cloud
    served.on("GET", MAP_URL, lambda _request: FakeResponse(body=b"not a map"))
    with contextlib.ExitStack() as real_parsers:
        for cls, parse in PARSERS.items():
            real_parsers.enter_context(patch.object(cls, "decode_and_parse", parse))
        await vacuum.cycles(freezer, 90, failing=None)
    assert _issues(hass) == {"map_unreadable"}

    vacuum.home.map_version += 1
    served.on("GET", MAP_URL, lambda _request: FakeResponse(body=vendor.raw_map(vacuum.home.map_version)))
    await vacuum.cycles(freezer, 40, failing=None)

    assert _issues(hass) == set()


@pytest.mark.parametrize("count", [1, FAILURE_THRESHOLD * 5], ids=["one", "retries within seconds"])
async def test_a_single_damaged_upload_raises_nothing(
    hass: HomeAssistant, map_connector: MagicMock, freezer: FrozenDateTimeFactory, count: int
) -> None:
    entry = await _loaded(hass, map_connector)

    await _update(freezer, map_connector, entry, *[UNREADABLE] * count, every=timedelta(seconds=10))

    assert _issues(hass) == set()


async def test_a_readable_map_starts_the_count_over(
    hass: HomeAssistant, map_connector: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    entry = await _loaded(hass, map_connector)

    await _update(freezer, map_connector, entry, UNREADABLE, UNREADABLE, Status.OK, UNREADABLE, UNREADABLE)
    assert _issues(hass) == set()

    await _update(freezer, map_connector, entry, UNREADABLE)
    assert _issues(hass) == {"map_unreadable"}


async def test_the_cached_map_shown_again_counts_for_nothing(
    hass: HomeAssistant, map_connector: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    entry = await _loaded(hass, map_connector)

    await _update(freezer, map_connector, entry, UNREADABLE)
    await _update(freezer, map_connector, entry, *[UNREADABLE] * 10, map_requested=False)

    assert _issues(hass) == set()


async def test_failed_downloads_in_between_hide_nothing(
    hass: HomeAssistant, map_connector: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    entry = await _loaded(hass, map_connector)

    await _update(
        freezer, map_connector, entry,
        UNREADABLE, Status.FAILED_MAP_DOWNLOAD, UNREADABLE, Status.CLOUD_UNAVAILABLE, UNREADABLE,
    )

    assert _issues(hass) == {"map_unreadable"}


async def test_it_replaces_the_download_repair(
    hass: HomeAssistant, map_connector: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Which says that Xiaomi has no map to hand out."""
    entry = await _loaded(hass, map_connector)
    await _update(freezer, map_connector, entry, *[Status.FAILED_MAP_DOWNLOAD] * FAILURE_THRESHOLD)
    assert _issues(hass) == {"map_download_failing"}

    await _update(freezer, map_connector, entry, *[UNREADABLE] * FAILURE_THRESHOLD)

    assert _issues(hass) == {"map_unreadable"}


@pytest.mark.parametrize(
    ("stored", "own"),
    [(VIOMI_S9, "ROIDMI"), ({**VIOMI, "used_map_api": "XIAOMI"}, "VIOMI"), ({**VIOMI, "used_map_api": "xiaomi"}, "VIOMI")],
    ids=["another vendor's", "Xiaomi", "Xiaomi, from YAML"],
)
async def test_another_format_that_fits_is_offered_instead(
    hass: HomeAssistant, map_connector: MagicMock, freezer: FrozenDateTimeFactory, stored: dict[str, str], own: str
) -> None:
    entry = await _loaded(hass, map_connector, **stored)
    await _update(freezer, map_connector, entry, *[UNREADABLE] * FAILURE_THRESHOLD)
    assert _issues(hass) == {"wrong_map_format"}

    assert await async_setup_component(hass, "repairs", {})
    manager = repairs_flow_manager(hass)
    assert manager is not None
    result = await manager.async_init(DOMAIN, data={"issue_id": entry_issue_id("wrong_map_format", entry.entry_id)})
    await manager.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()
    assert entry.data["used_map_api"] == own

    # The new format starts from zero, and gets its own repair when it can't read the map either.
    await _update(freezer, map_connector, entry, UNREADABLE)
    assert _issues(hass) == set()
    await _update(freezer, map_connector, entry, *[UNREADABLE] * FAILURE_THRESHOLD)
    assert _issues(hass) == {"map_unreadable"}


async def test_a_model_this_version_does_not_recognise_says_to_try_the_other_formats(
    hass: HomeAssistant, map_connector: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    entry = await _loaded(hass, map_connector, model="made-up.vacuum.x1")

    await _update(freezer, map_connector, entry, *[UNREADABLE] * FAILURE_THRESHOLD)

    assert _issues(hass) == {"map_unreadable_unknown_model"}
    issue = ir.async_get(hass).async_get_issue(DOMAIN, entry_issue_id("map_unreadable", entry.entry_id))
    assert issue is not None and not issue.is_fixable


async def test_reconfigure_to_another_format_withdraws_it(
    hass: HomeAssistant, map_connector: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    entry = await _loaded(hass, map_connector, model="made-up.vacuum.x1")
    await _update(freezer, map_connector, entry, *[UNREADABLE] * FAILURE_THRESHOLD)

    result = await entry.start_reconfigure_flow(hass)
    await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": HOST, "token": TOKEN, "used_map_api": "DREAME"}
    )
    await hass.async_block_till_done()

    assert _issues(hass) == set()


@pytest.mark.parametrize("stored", [VIOMI_S9, {"model": "made-up.vacuum.x1"}], ids=["another format", "unknown model"])
async def test_a_format_that_has_read_maps_is_not_doubted(
    hass: HomeAssistant, map_connector: MagicMock, freezer: FrozenDateTimeFactory, stored: dict[str, str]
) -> None:
    """One damaged upload of a docked vacuum is downloaded for hours, also after its options are saved."""
    entry = await _loaded(hass, map_connector, Status.OK, **stored)
    await _update(freezer, map_connector, entry, *[UNREADABLE] * FAILURE_THRESHOLD)
    assert _issues(hass) == {"map_unreadable"}

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _issues(hass) == {"map_unreadable"}

    # Another format has yet to read one.
    hass.config_entries.async_update_entry(entry, data={**entry.data, "used_map_api": "DREAME"})
    await hass.async_block_till_done()
    await _update(freezer, map_connector, entry, *[UNREADABLE] * FAILURE_THRESHOLD)
    assert _issues(hass) == {"wrong_map_format" if stored == VIOMI_S9 else "map_unreadable_unknown_model"}


@pytest.mark.parametrize("cause", [Status.MAP_SAVING_DISABLED, Status.MAP_ENCRYPTED], ids=lambda status: status.name)
async def test_a_repair_that_says_why_is_the_only_one(
    hass: HomeAssistant, map_connector: MagicMock, freezer: FrozenDateTimeFactory, cause: Status
) -> None:
    """An Ijai whose map-saving switch could not be read reports its maps as unreadable."""
    entry = await _loaded(hass, map_connector)
    await _update(freezer, map_connector, entry, *[UNREADABLE] * FAILURE_THRESHOLD)
    assert _issues(hass) == {"map_unreadable"}

    await _update(freezer, map_connector, entry, *[cause] * FAILURE_THRESHOLD)
    assert _issues(hass) == {cause.name.lower()}

    await _update(freezer, map_connector, entry, *[UNREADABLE, UNREADABLE, cause] * 3)
    assert _issues(hass) == {cause.name.lower()}

    # Map saving turned on, and the maps still can't be read: the old advice must not stay.
    await _update(freezer, map_connector, entry, *[UNREADABLE] * FAILURE_THRESHOLD)
    assert _issues(hass) == {"map_unreadable"}


async def test_a_vacuum_without_a_stored_format_is_read_in_its_own(
    hass: HomeAssistant, map_connector: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    entry = await _loaded(hass, map_connector, used_map_api=None)

    await _update(freezer, map_connector, entry, *[UNREADABLE] * FAILURE_THRESHOLD)

    assert _issues(hass) == {"map_unreadable"}


async def test_the_count_outlives_a_reload_but_not_the_entry(
    hass: HomeAssistant, map_connector: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    entry = await _loaded(hass, map_connector)
    await _update(freezer, map_connector, entry, *[UNREADABLE] * (FAILURE_THRESHOLD - 1))
    freezer.tick(STEP)
    await hass.config_entries.async_reload(entry.entry_id)  # its first update can't read the map either
    await hass.async_block_till_done()
    assert _issues(hass) == {"map_unreadable"}

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert _issues(hass) == set()
    assert entry.entry_id not in hass.data[DATA_UNREADABLE]


async def test_a_known_cause_withdraws_the_offer_of_another_format(
    hass: HomeAssistant, map_connector: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    entry = await _loaded(hass, map_connector, **VIOMI_S9)
    await _update(freezer, map_connector, entry, *[UNREADABLE] * FAILURE_THRESHOLD)
    assert _issues(hass) == {"wrong_map_format"}

    await _update(freezer, map_connector, entry, *[Status.MAP_SAVING_DISABLED] * FAILURE_THRESHOLD)

    assert _issues(hass) == {"map_saving_disabled"}
