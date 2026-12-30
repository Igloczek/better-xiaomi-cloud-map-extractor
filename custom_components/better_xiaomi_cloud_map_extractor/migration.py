"""Import setups from the original Xiaomi Cloud Map Extractor (`xiaomi_cloud_map_extractor`).

The fork has its own domain so it can be installed next to the original. A user who switches keeps
their setup: the config flow copies an original config entry (data, options, title) and its stored
cloud session, disables the original entry, and setup moves the original's device and entity
registry entries to this integration so entity ids, names and customisations stay the same.

The import works while the original is installed and loaded: Home Assistant only lets the user
uninstall it once its entries are deleted, and deleting an entry deletes the entities still linked
to it. The original's entry is only ever disabled (`disabled_by=user`, reversible), on the user's
explicit confirm; its data, options and storage are never changed or deleted. Entities and devices
are only taken from an original entry that cannot load them: disabled, or its integration removed.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigEntryDisabler, SOURCE_USER, SOURCE_INTEGRATION_DISCOVERY
from homeassistant.const import CONF_DEVICE_ID, CONF_HOST, CONF_MAC, CONF_TOKEN
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, format_mac
from homeassistant.helpers.storage import Store
from homeassistant.loader import IntegrationNotFound, async_get_integration

from .connector.utils.compare import same_value
from .connector.vacuums.base.model import VacuumApi
from .connector.xiaomi_cloud.client import XiaomiCloudDeviceInfo
from .const import CONF_SERVER, CONF_USED_MAP_API, DOMAIN, ORIGINAL_DOMAIN, STORAGE_VERSION
from .original_yaml import original_yaml_block
from .store import STAGED_LOGINS, UNSAVED_SESSIONS

_LOGGER = logging.getLogger(__name__)


async def async_original_installed(hass: HomeAssistant) -> bool:
    """Whether the original integration's code is installed, so it may load its entries."""
    try:
        await async_get_integration(hass, ORIGINAL_DOMAIN)
    except IntegrationNotFound:
        return False
    return True


def vacuum_mac(entry: ConfigEntry) -> str | None:
    """The MAC of the vacuum an entry (of either integration) is for, if the entry knows it.

    Entries created by a config flow have it as unique id. Entries created by the YAML import (the
    original's or this one's) have no unique id and only store it in `data`, or not at all when the
    import's cloud lookup failed.
    """
    if entry.unique_id is not None:
        return entry.unique_id
    if mac := entry.data.get(CONF_MAC):
        return format_mac(mac)
    return None


def unique_id_taken(hass: HomeAssistant, unique_id: str, entry_id: str | None = None) -> bool:
    """Whether an entry of this integration other than `entry_id` (ignored ones too) has this unique id."""
    return any(
        entry.unique_id == unique_id and entry.entry_id != entry_id
        for entry in hass.config_entries.async_entries(DOMAIN, include_ignore=True)
    )


@callback
def async_fill_unique_id(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Give an entry without unique id the stored MAC (`format_mac`), unless another entry has it.

    Entries created by the v2 YAML import of 0.1.0 and earlier have none.
    """
    if entry.unique_id is not None or entry.entry_id in hass.data.get(STAGED_LOGINS, {}):
        return
    if not (mac := entry.data.get(CONF_MAC)):
        return
    if unique_id_taken(hass, mac := format_mac(mac), entry.entry_id):
        return
    hass.config_entries.async_update_entry(entry, unique_id=mac)


def _same_vacuum(original: ConfigEntry, entry: ConfigEntry) -> bool:
    """Whether an entry of this integration is for the vacuum of an original entry.

    An original entry without a MAC (YAML import whose cloud lookup failed) is matched by host, as
    the YAML import itself does.
    """
    if (mac := vacuum_mac(original)) is not None:
        return vacuum_mac(entry) == mac
    host = original.data.get(CONF_HOST)
    return host is not None and entry.data.get(CONF_HOST) == host


def _imported_as(original: ConfigEntry, entry: ConfigEntry) -> bool:
    """Whether the entry looks like the import of the original: enough to say the original is kept.

    An original without a MAC needs both its address and its token: another vacuum may have the
    address by now, tokens can be made up, and the same vacuum at another address may have been added
    here without the import. None of it proves whose map is shown (`_is_vacuum_of`).
    """
    if not _same_vacuum(original, entry):
        return False
    return vacuum_mac(original) is not None or _same_token(original, entry.data.get(CONF_TOKEN))


def _is_vacuum_of(original: ConfigEntry, vacuum: XiaomiCloudDeviceInfo) -> bool:
    """Whether the vacuum, as Xiaomi Cloud lists it, is the one the original was set up for.

    Settings stored in either integration can't tell: login, Reconfigure and the repairs change them.
    """
    if (mac := vacuum_mac(original)) is None:
        return _same_token(original, vacuum.token)
    # The original can put another vacuum's settings into an entry and leave its unique id.
    listed = vacuum.mac and format_mac(vacuum.mac)
    return listed == mac and format_mac(original.data.get(CONF_MAC) or mac) == mac


def _is_other_vacuum(original: ConfigEntry, vacuum: XiaomiCloudDeviceInfo) -> bool:
    """Whether Xiaomi Cloud lists what tells vacuums apart, and it is not the original's."""
    listed = vacuum.token if vacuum_mac(original) is None else vacuum.mac
    return bool(listed) and not _is_vacuum_of(original, vacuum)


def _has_devices_or_entities(hass: HomeAssistant, original: ConfigEntry) -> bool:
    """Whether deleting the original would delete any: they don't move here when this entry has its own."""
    return bool(
        er.async_entries_for_config_entry(er.async_get(hass), original.entry_id)
        or dr.async_entries_for_config_entry(dr.async_get(hass), original.entry_id)
    )


def _same_token(original: ConfigEntry, token: str | None) -> bool:
    return bool(token) and same_value(original.data.get(CONF_TOKEN)) == same_value(token)


def importable_original_entries(hass: HomeAssistant) -> list[ConfigEntry]:
    """Original config entries for vacuums that are not set up in this integration yet."""
    ours = hass.config_entries.async_entries(DOMAIN, include_ignore=True)
    return [
        original
        for original in hass.config_entries.async_entries(ORIGINAL_DOMAIN, include_ignore=False)
        if not any(_same_vacuum(original, entry) for entry in ours) and not _imported_and_moved(hass, original, ours)
    ]


def _imported_and_moved(hass: HomeAssistant, original: ConfigEntry, ours: list[ConfigEntry]) -> bool:
    """Whether an original without a MAC was imported and the login then saved another address.

    Only the token is left to find its entry here. v2 YAML users repeat made-up tokens, so it counts
    only for an original that is disabled, as the import leaves it, and the only one with that token.
    Offering a vacuum again is harmless next to hiding one that was never imported.
    """
    if vacuum_mac(original) is not None or original.disabled_by is None:
        return False
    if any(
        other.entry_id != original.entry_id and _same_token(original, other.data.get(CONF_TOKEN))
        for other in hass.config_entries.async_entries(ORIGINAL_DOMAIN)
    ):
        return False
    return any(_same_token(original, entry.data.get(CONF_TOKEN)) for entry in ours)


def entries_of_other_vacuums(hass: HomeAssistant, entry: ConfigEntry) -> list[ConfigEntry]:
    """The entries of both integrations that are not surely for the vacuum of `entry`."""
    return [
        other
        for domain in (DOMAIN, ORIGINAL_DOMAIN)
        for other in hass.config_entries.async_entries(domain)
        if other.entry_id != entry.entry_id and not _surely_same_vacuum(hass, entry, other)
    ]


def _surely_same_vacuum(hass: HomeAssistant, entry: ConfigEntry, other: ConfigEntry) -> bool:
    """Whether two entries hold the settings of one vacuum, as far as the YAML block to show needs it.

    An original without a MAC counts only while it is disabled, as the import leaves it.
    """
    mac, other_mac = _settings_mac(entry), _settings_mac(other)
    if mac is not None and other_mac is not None:
        return mac == other_mac
    if entry.domain == other.domain:
        return False
    original, ours = (entry, other) if entry.domain == ORIGINAL_DOMAIN else (other, entry)
    if original.disabled_by is not None and _same_vacuum(original, ours):
        return True
    return _imported_and_moved(hass, original, [ours])


def _settings_mac(entry: ConfigEntry) -> str | None:
    """The MAC stored next to the address: the original can put another vacuum's settings into an entry
    and leave its unique id."""
    return format_mac(mac) if (mac := entry.data.get(CONF_MAC)) else entry.unique_id


def unknown_map_format(entry: ConfigEntry) -> str | None:
    """The map format an original entry stores when this version can't read it, else None.

    Another fork of the original (the Jonr P20 one stores XTL) or a newer release writes formats this
    version doesn't know. Importing such an entry would disable a map that works in the original for
    one shown as unsupported here, so it is not offered.
    """
    stored = entry.data.get(CONF_USED_MAP_API)
    if stored and VacuumApi.known(stored) is None:
        return str(stored)
    return None


def original_label(original: ConfigEntry) -> str:
    """Entries the original imported from YAML are all titled like the integration; add the host."""
    if (host := original.data.get(CONF_HOST)) is None:
        return original.title
    return f"{original.title} ({host})"


def original_kept_issue_id(original: ConfigEntry) -> str:
    return f"original_kept_{original.entry_id}"


def original_left_issue_id(original: ConfigEntry) -> str:
    return f"original_left_{original.entry_id}"


async def async_disable_original(hass: HomeAssistant, original: ConfigEntry) -> None:
    """Disable the original's entry so its device and entities can move here; waits for its unload.

    A Repairs issue then says the disabled entry is kept, until the imported one shows a map
    (`async_map_shown`): it is what the user goes back to if no map ever comes.
    """
    if original.disabled_by is None:
        await hass.config_entries.async_set_disabled_by(original.entry_id, ConfigEntryDisabler.USER)
    _async_create_original_kept_issue(hass, original)


def async_flag_leftover_originals(hass: HomeAssistant) -> None:
    """At startup: every disabled original entry imported here is kept until its vacuum shows a map.

    Nothing stores that a map was shown before: the first one after each start says so again, also
    for vacuums imported by a version that asked to delete the original right away.
    """
    imported = hass.config_entries.async_entries(DOMAIN, include_ignore=False)
    for original in hass.config_entries.async_entries(ORIGINAL_DOMAIN):
        if original.disabled_by is None:
            continue
        matches = [entry for entry in imported if _imported_as(original, entry)]
        if len(matches) == 1:  # with several, nothing tells which one has the original's settings
            _async_create_original_kept_issue(hass, original, matches[0])


@callback
def async_link_original(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """At setup: note in the issue of a just imported original which entry replaced it.

    At its first setup the entry is still a copy of the original. Logging in or a repair may then
    give it another address, and another vacuum may get the old one.
    """
    for original in hass.config_entries.async_entries(ORIGINAL_DOMAIN):
        issue = _active_issue(hass, original_kept_issue_id(original))
        if _is_unlinked(issue) and _imported_as(original, entry):
            _async_create_original_kept_issue(hass, original, entry)


@callback
def async_map_shown(hass: HomeAssistant, entry: ConfigEntry, vacuum: XiaomiCloudDeviceInfo | None) -> None:
    """The entry shows a map of `vacuum`: the original it replaced, kept until now, is no longer needed.

    When the map is not surely of the original's vacuum, or the original still has devices or entities
    (the vacuum was added here next to it, not imported), it stays as it is and nothing more is said:
    "no map yet" would be wrong, and advice to delete it could cost the user their fallback.

    Only an original flagged as kept: its entities moved here when the entry was set up. One the
    user disabled since then still has its own until the next setup. One enabled again is in use:
    Home Assistant 2026.9 announces that only when the entry loads (`async_original_changed`).
    """
    if entry.entry_id in hass.data.get(UNSAVED_SESSIONS, {}):
        return
    for original in hass.config_entries.async_entries(ORIGINAL_DOMAIN):
        if not _is_about(_active_issue(hass, original_kept_issue_id(original)), entry):
            continue
        ir.async_delete_issue(hass, DOMAIN, original_kept_issue_id(original))
        own_vacuum = vacuum is not None and _is_vacuum_of(original, vacuum)
        if own_vacuum and original.disabled_by is not None and not _has_devices_or_entities(hass, original):
            _async_create_original_left_issue(hass, original, entry)


@callback
def async_vacuum_listed(hass: HomeAssistant, entry: ConfigEntry, listed: XiaomiCloudDeviceInfo | None) -> None:
    """Withdraw the advice to delete an original once Xiaomi Cloud lists another vacuum for `entry`.

    An outage or an incomplete listing proves nothing, so it does not take the advice back.
    """
    for original in hass.config_entries.async_entries(ORIGINAL_DOMAIN):
        left = _active_issue(hass, original_left_issue_id(original))
        if listed is not None and _is_about(left, entry) and _is_other_vacuum(original, listed):
            ir.async_delete_issue(hass, DOMAIN, original_left_issue_id(original))


@callback
def async_imported_entry_removed(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """The vacuum is no longer set up here, so its original is neither replaced nor waiting for a map."""
    for original in hass.config_entries.async_entries(ORIGINAL_DOMAIN):
        for issue_id in (original_kept_issue_id(original), original_left_issue_id(original)):
            issue = _active_issue(hass, issue_id)
            if _is_about(issue, entry) or (_is_unlinked(issue) and _imported_as(original, entry)):
                ir.async_delete_issue(hass, DOMAIN, issue_id)


def _active_issue(hass: HomeAssistant, issue_id: str) -> ir.IssueEntry | None:
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    return issue if issue is not None and issue.active else None


def _is_about(issue: ir.IssueEntry | None, entry: ConfigEntry) -> bool:
    return issue is not None and issue.data is not None and issue.data.get("entry_id") == entry.entry_id


def _is_unlinked(issue: ir.IssueEntry | None) -> bool:
    """Whether the import raised the issue and its entry was not set up yet."""
    return issue is not None and issue.data is None


def _async_create_original_kept_issue(
    hass: HomeAssistant, original: ConfigEntry, entry: ConfigEntry | None = None
) -> None:
    """Its own id, so ignoring it does not hide the cleanup steps that follow.

    `entry` is the one that replaced the original; the import raises the issue before it exists.
    """
    ir.async_create_issue(
        hass,
        DOMAIN,
        original_kept_issue_id(original),
        is_fixable=False,
        is_persistent=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="original_kept",
        translation_placeholders={"name": original_label(original)},
        data=None if entry is None else {"entry_id": entry.entry_id},
    )


def _async_create_original_left_issue(hass: HomeAssistant, original: ConfigEntry, entry: ConfigEntry) -> None:
    """Tell the user what is left to switch; the original's YAML block goes before the uninstall.

    Uninstalling the original with its YAML block still there logs a platform error at every start.
    """
    placeholders = {"name": original_label(original)}
    if (block := original_yaml_block(hass, original, entries_of_other_vacuums(hass, original))) is not None:
        placeholders |= {"file": block.file, "line": block.line}
    ir.async_create_issue(
        hass,
        DOMAIN,
        original_left_issue_id(original),
        is_fixable=False,
        is_persistent=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="original_left_yaml" if block is not None else "original_left",
        translation_placeholders=placeholders,
        data={"entry_id": entry.entry_id},
    )


def async_original_changed(hass: HomeAssistant, original: ConfigEntry, removed: bool) -> None:
    """Drop the original's issues once its entry is deleted or enabled again."""
    if removed or original.disabled_by is None:
        ir.async_delete_issue(hass, DOMAIN, original_kept_issue_id(original))
        ir.async_delete_issue(hass, DOMAIN, original_left_issue_id(original))


def _original_can_load(original: ConfigEntry, installed: bool) -> bool:
    return installed and original.disabled_by is None


async def async_read_original_session(hass: HomeAssistant, mac: str) -> dict[str, Any] | None:
    """Read the original session without modifying its file."""
    original: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{ORIGINAL_DOMAIN}_{format_mac(mac)}")
    return await original.async_load()


def same_import_account(original: ConfigEntry, entry: ConfigEntry) -> bool:
    # Repairs and Reconfigure can change these without changing the Xiaomi account.
    editable = {CONF_HOST, CONF_TOKEN, CONF_USED_MAP_API, CONF_SERVER, CONF_DEVICE_ID}

    def identity(candidate: ConfigEntry) -> dict[str, Any]:
        return {key: value for key, value in candidate.data.items() if key not in editable}

    return identity(original) == identity(entry)


async def async_recover_original_session(hass: HomeAssistant, entry: ConfigEntry, mac: str, original_id: str) -> dict[str, Any] | None:
    """Resume an import interrupted before its in-memory handoff reached storage."""
    if entry.source not in (SOURCE_USER, SOURCE_INTEGRATION_DISCOVERY):
        return None
    original = hass.config_entries.async_get_entry(original_id)

    def confirmed(source: ConfigEntry) -> bool:
        return (
            hass.config_entries.async_get_entry(original_id) is source
            and source.domain == ORIGINAL_DOMAIN
            and source.disabled_by == ConfigEntryDisabler.USER
            and _is_about(_active_issue(hass, original_kept_issue_id(source)), entry)
            and same_import_account(source, entry)
            and vacuum_mac(source) == format_mac(mac)
        )

    if original is None or not confirmed(original):
        return None
    session = await async_read_original_session(hass, mac)
    return session if confirmed(original) else None


async def async_adopt_original_entities(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Move the original's devices and entities for this vacuum to `entry`, keeping their ids.

    Runs at setup before the platforms add entities. Entity unique ids (`<device_id>_<entity
    domain>_<key>`) are the same in both integrations, so only the platform and config entry
    change. Originals are matched by the vacuum's MAC (`vacuum_mac`), so entries the original
    imported from YAML (no unique id) are found too. Only taken from an original entry that cannot
    load them (disabled, or the original removed), and never an entity that already exists here, also
    not under another device id: a vacuum paired again since the import has it under the new one.

    Disabling the original entry marked its enabled entities and device `disabled_by=config_entry`;
    they are enabled again here, so each keeps the state it had in the original.
    """
    if (mac := vacuum_mac(entry)) is None:
        return
    originals = [
        original for original in hass.config_entries.async_entries(ORIGINAL_DOMAIN) if vacuum_mac(original) == mac
    ]
    if not originals:
        return
    installed = await async_original_installed(hass)
    originals = [original for original in originals if not _original_can_load(original, installed)]

    devices = dr.async_get(hass)
    registry = er.async_get(hass)
    # Taken before anything moves: an original can hold a set per device id, and all of them move.
    present = {
        _split_unique_id(registry_entry)[1]
        for registry_entry in er.async_entries_for_config_entry(registry, entry.entry_id)
        if registry_entry.platform == DOMAIN
    }
    for original in originals:
        for registry_entry in er.async_entries_for_config_entry(registry, original.entry_id):
            if registry_entry.platform != ORIGINAL_DOMAIN or _split_unique_id(registry_entry)[1] in present:
                continue
            if registry.async_get_entity_id(registry_entry.domain, DOMAIN, registry_entry.unique_id) is not None:
                continue
            try:
                registry.async_update_entity_platform(
                    registry_entry.entity_id,
                    DOMAIN,
                    new_config_entry_id=entry.entry_id,
                )
            except ValueError as err:
                _LOGGER.warning("Could not take over %s: %s", registry_entry.entity_id, err)
                continue
            if registry_entry.disabled_by is er.RegistryEntryDisabler.CONFIG_ENTRY:
                registry.async_update_entity(registry_entry.entity_id, disabled_by=None)
            _LOGGER.info("Took over %s from %s", registry_entry.entity_id, ORIGINAL_DOMAIN)
        # A device belongs to one config entry; move it after its entities (moving it first would
        # drop entities still on the original entry) so its name, area and labels stay. One that keeps
        # entities on the original entry stays with them.
        kept = {e.device_id for e in er.async_entries_for_config_entry(registry, original.entry_id)}
        for device in dr.async_entries_for_config_entry(devices, original.entry_id):
            if device.id in kept:
                continue
            identifiers = {
                (DOMAIN, value) if domain == ORIGINAL_DOMAIN else (domain, value)
                for domain, value in device.identifiers
            }
            disabled_by = None if device.disabled_by is dr.DeviceEntryDisabler.CONFIG_ENTRY else device.disabled_by
            try:
                devices.async_update_device(
                    device.id, new_config_entry_id=entry.entry_id, new_identifiers=identifiers, disabled_by=disabled_by
                )
            except (ValueError, dr.DeviceIdentifierCollisionError, dr.DeviceConnectionCollisionError) as err:
                _LOGGER.warning("Could not take over device %s: %s", device.name, err)


def _split_unique_id(registry_entry: er.RegistryEntry) -> tuple[str, str]:
    """The device id in an entity's unique id, and the rest of it (`_<entity domain>_<key>`)."""
    device_id, separator, key = registry_entry.unique_id.partition(f"_{registry_entry.domain}_")
    return device_id, separator + key


@callback
def async_follow_device_id(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Move the vacuum's entities to the device id in `entry`, keeping their entity ids and history.

    A vacuum paired again in Xiaomi Home keeps its MAC and can get a new device id, which unique ids
    start with: without this, setup registers a second set of entities and the first goes unavailable. Runs at
    every setup rather than where the device id is stored, so a crash between saving the entry and the
    registry can't leave them apart.

    Nothing moves once an entity has the current device id: users who already got a second set keep the one
    in use. Of several older sets the newest moves: nothing records which one was in use, and it was, unless
    Xiaomi had given back an older device id. An entry can be given another vacuum's settings, so only
    entities of a device with the entry's MAC move.
    """
    device_id, mac = entry.data.get(CONF_DEVICE_ID), entry.data.get(CONF_MAC)
    if not device_id or not mac:
        return
    registry = er.async_get(hass)
    ours = [e for e in er.async_entries_for_config_entry(registry, entry.entry_id) if e.platform == DOMAIN]
    if any(_split_unique_id(e)[0] == device_id for e in ours):
        return
    connection = (CONNECTION_NETWORK_MAC, format_mac(mac))
    vacuum_devices = {
        device.id
        for device in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        if connection in device.connections
    }
    same_vacuum = [e for e in ours if e.device_id in vacuum_devices]
    if not same_vacuum:
        return
    previous_id = _split_unique_id(max(same_vacuum, key=lambda e: e.created_at))[0]
    moved = False
    for registry_entry in same_vacuum:
        old_id, key = _split_unique_id(registry_entry)
        unique_id = f"{device_id}{key}"
        if old_id != previous_id or registry.async_get_entity_id(registry_entry.domain, DOMAIN, unique_id):
            continue
        registry.async_update_entity(registry_entry.entity_id, new_unique_id=unique_id)
        moved = True
    if moved:
        _LOGGER.info("Kept the entities of %s, which has a new device id in Xiaomi Cloud", entry.title)
