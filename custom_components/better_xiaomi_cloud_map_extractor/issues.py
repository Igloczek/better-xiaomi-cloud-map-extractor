"""Issues: failures that need the user, raised once they keep happening and cleared once fixed.

- `wrong_map_format`: a vacuum whose map fails in the Xiaomi format gets its vendor's format: at the first
  map that can't be read, or in place of `map_download_failing` once FAILURE_THRESHOLD downloads failed that
  the format can explain (#182): the file storage was not down, and since Home Assistant started the map
  has not worked in the Xiaomi format, nor been unreadable in the vendor's. Raising another failure's issue
  withdraws it, unless the map still can't be read.
- `map_format_upgrade`: a vacuum added while its model was unsupported gets the format this version
  reads it in. Checked at every setup, so it shows up right after the update that adds the format.
- `device_not_found`, `vacuum_token`, `map_download_failing`: the same failure FAILURE_THRESHOLD map
  updates in a row. The fix looks the vacuum up in every Xiaomi region with the stored session and
  offers what the cloud knows (region, IP address, token); a login is asked for only when the
  session can't be renewed or the account doesn't have the vacuum. Every issue goes away once the
  map works again.
- `map_saving_disabled`: an Ijai vacuum reports map saving off in the Xiaomi Home app, FAILURE_THRESHOLD
  map updates in a row. Only the app can fix it, so the issue just says so; the next good map clears it.
- `map_encrypted`: the cloud serves the map of this model encrypted with a scheme the integration does
  not know (a Dreame model whose IV is in no table, upstream #450). Nothing the user changes fixes it, so the issue names the
  model and where support for it is tracked; the next good map clears it.
- `cloud_unavailable`: Xiaomi Cloud has not answered map updates for CLOUD_OUTAGE_REPAIR_AFTER. The update
  keeps showing the last map during an outage, so the entities stay available; this warning is what
  tells the user. Nothing to fix in the integration: it asks to check Home Assistant's internet
  connection and goes away with the first answer from the cloud.
- `cloud_refused`: Xiaomi Cloud answers but refuses the map update's requests (a 4xx such as HTTP 426),
  even with a renewed session and right after logging in again (`CloudRefusedException`). Waiting or
  another background login would not help, so it is raised at once, names the status and says what
  to check in the Xiaomi Home app; its fix logs in again (reauth). The first map that works clears it.
- `unsupported_model`, `unknown_map_format`: no release reads the configured format, so the connector
  shows a placeholder without asking the cloud. Checked at setup (every change to an entry reloads it):
  a model no release reads yet links the tracker and the support request; a stored format this version
  doesn't know (a newer release before a downgrade, another fork) says to update. A vacuum stored as
  unsupported that this version reads gets `map_format_upgrade` instead. Map failure issues and counters
  from before are dropped: nothing downloads, so nothing would ever clear them.
- `map_not_uploaded`: the vacuum itself keeps answering that it has not uploaded its map to Xiaomi Cloud
  (a Roborock's "retry") while a map is needed: it moves, no map is shown, or "Force map update" asked.
  Raised once NOT_UPLOADED_ANSWERS such answers fall within NOT_UPLOADED_WINDOW and the oldest of them is
  NOT_UPLOADED_REPAIR_AFTER old, so a healthy vacuum's "retry" after a restart or at a clean's start, and
  a few "Force map update" presses, raise nothing; an idle vacuum that keeps its map answers "retry"
  without counting. These answers never count towards `map_download_failing`, which the issue replaces.
  Nothing in Home Assistant fixes it, so the issue says what to check and try; the vacuum naming its map
  clears it. With "Update map" off only the try at start and "Force map update" ask.
- `vacuum_unreachable`: the vacuum has not answered on the local network for LAN_UNREACHABLE_UPDATES
  updates. Same fix as a refused token (IP address and token); it goes away once the vacuum answers,
  since cloud maps can keep working without it. A map download that fails while the vacuum does not
  answer counts here, not towards `map_download_failing`.

The fix flows for these issues are in `repairs.py`.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from datetime import timedelta

from aiohttp import ClientError
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_MODEL, CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .connector.model import XiaomiCloudMapExtractorConnectorStatus as Status
from .connector.model import XiaomiCloudMapExtractorData
from .connector.utils.exceptions import (
    CloudRefusedException,
    DeviceNotFoundException,
    FailedConnectionException,
    InvalidDeviceTokenException,
    EncryptedMapUnsupportedException,
    MapSavingDisabledException,
    RetryLaterException,
)
from .connector.vacuums.base.model import UnsupportedCause, VacuumApi, unsupported_cause
from .const import CONF_SERVER, CONF_USED_MAP_API, DOMAIN, NAME

# Logged under the repairs module's name, as before the split, so logger settings keep applying.
_LOGGER = logging.getLogger(f"{__package__}.repairs")

WRONG_MAP_FORMAT = "wrong_map_format"
MAP_FORMAT_UPGRADE = "map_format_upgrade"
DEVICE_NOT_FOUND = "device_not_found"
VACUUM_TOKEN = "vacuum_token"
MAP_DOWNLOAD_FAILING = "map_download_failing"
VACUUM_UNREACHABLE = "vacuum_unreachable"
MAP_SAVING_DISABLED = "map_saving_disabled"
MAP_ENCRYPTED = "map_encrypted"
MAP_NOT_UPLOADED = "map_not_uploaded"
UNSUPPORTED_MODEL = "unsupported_model"
UNKNOWN_MAP_FORMAT = "unknown_map_format"
# Raised at setup for the configured format, never counted from updates.
UNSUPPORTED_ISSUES = (UNSUPPORTED_MODEL, UNKNOWN_MAP_FORMAT)
MAP_FAILURES = (
    DEVICE_NOT_FOUND, VACUUM_TOKEN, MAP_DOWNLOAD_FAILING, MAP_SAVING_DISABLED, MAP_ENCRYPTED, MAP_NOT_UPLOADED,
)
PERSISTENT_FAILURES = (*MAP_FAILURES, VACUUM_UNREACHABLE)
# Fixed outside Home Assistant: the issue explains, it has no fix flow.
UNFIXABLE_FAILURES = (MAP_SAVING_DISABLED, MAP_ENCRYPTED, MAP_NOT_UPLOADED)
# Where support for a model is tracked, for the failures only a new release can fix.
ISSUES_URL = "https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues"
REQUEST_SUPPORT_URL = f"{ISSUES_URL}/new?template=new_platform_request.yml"
# Fixed with the vacuum's own IP address and token, which can be typed in without the cloud.
LAN_FAILURES = (VACUUM_TOKEN, VACUUM_UNREACHABLE)
# Map updates in a row that fail the same way before it is worth asking the user.
FAILURE_THRESHOLD = 3
# Map updates in a row without an answer from the vacuum on the local network: 5 minutes at the
# default interval, so a Wi-Fi drop or a restart of the vacuum raises nothing.
LAN_UNREACHABLE_UPDATES = 30
DATA_FAILURES: HassKey[dict[str, dict[str, int]]] = HassKey(f"{DOMAIN}_failures")
# Entries whose map, since Home Assistant started, worked in the Xiaomi format, and those whose map was last
# unreadable in the vendor's: their failed downloads get no offer to switch, also after a reload.
DATA_XIAOMI_FORMAT_WORKED: HassKey[set[str]] = HassKey(f"{DOMAIN}_xiaomi_format_worked")
DATA_VENDOR_FORMAT_FAILED: HassKey[set[str]] = HassKey(f"{DOMAIN}_vendor_format_failed")
CLOUD_UNAVAILABLE = "cloud_unavailable"
# How long Xiaomi Cloud may not answer before the warning: a short outage heals itself unnoticed, and
# the backoff stretches attempts to one every 5 minutes, so it is timed, not counted.
CLOUD_OUTAGE_REPAIR_AFTER = timedelta(minutes=30)
# When the current run of updates Xiaomi Cloud did not answer started (time.monotonic()), per entry.
DATA_CLOUD_OUTAGE: HassKey[dict[str, float]] = HassKey(f"{DOMAIN}_cloud_outage")
CLOUD_REFUSED = "cloud_refused"
# The vacuum's own "not uploaded" answers (`map_not_uploaded`): how many, within what window, and how old
# the oldest of them must be. Answers come at least every 5 minutes while one is needed (FAILURE_BACKOFF),
# so a stuck upload gives about seven per window; answers older than the window drop out on their own.
NOT_UPLOADED_ANSWERS = 5
NOT_UPLOADED_REPAIR_AFTER = timedelta(minutes=30)
NOT_UPLOADED_WINDOW = timedelta(minutes=35)
# When each recent "not uploaded" answer came (time.monotonic()), per entry, since the vacuum last named
# its map.
DATA_NOT_UPLOADED: HassKey[dict[str, deque[float]]] = HassKey(f"{DOMAIN}_not_uploaded")


DATA_UNKNOWN_FORMAT_WARNED: HassKey[set[tuple[str, str]]] = HassKey(f"{DOMAIN}_unknown_format_warned")


# Entry titles that name the integration, not the vacuum: v2 YAML imported by v3.0.0-alpha-24 (kept by
# the import from the original) or by this integration.
INTEGRATION_TITLES = frozenset({NAME, "Xiaomi Cloud Map Extractor"})


def vacuum_name(entry: ConfigEntry) -> str:
    """The vacuum's name for messages: the entry title, unless it only names the integration."""
    if entry.title and entry.title not in INTEGRATION_TITLES:
        return entry.title
    return entry.data.get(CONF_NAME) or entry.title


@callback
def async_clear_entry_state(hass: HomeAssistant, entry_id: str) -> None:
    """Drop per-entry failure counters when an entry is removed."""
    if (counters := hass.data.get(DATA_FAILURES)) is not None:
        counters.pop(entry_id, None)
    if (outages := hass.data.get(DATA_CLOUD_OUTAGE)) is not None:
        outages.pop(entry_id, None)
    if (answers := hass.data.get(DATA_NOT_UPLOADED)) is not None:
        answers.pop(entry_id, None)


@callback
def async_restart_download_count(hass: HomeAssistant, entry_id: str) -> None:
    """The next failed download is the first in a row again; the other counters stay."""
    counts = hass.data.get(DATA_FAILURES, {}).get(entry_id, {})
    for key in (MAP_DOWNLOAD_FAILING, WRONG_MAP_FORMAT):
        counts.pop(key, None)


def entry_issue_id(key: str, entry_id: str) -> str:
    """The id of the issue `key` (its translation key, such as MAP_DOWNLOAD_FAILING) for one entry."""
    return f"{key}_{entry_id}"


def wrong_map_format_issue_id(entry_id: str) -> str:
    return entry_issue_id(WRONG_MAP_FORMAT, entry_id)


def issue_ids(entry_id: str) -> list[str]:
    """Every issue this integration may raise for an entry."""
    return [
        entry_issue_id(key, entry_id)
        for key in (
            WRONG_MAP_FORMAT, MAP_FORMAT_UPGRADE, *UNSUPPORTED_ISSUES, *PERSISTENT_FAILURES, CLOUD_UNAVAILABLE,
            CLOUD_REFUSED,
        )
    ]


def persistent_failure(outcome: Exception | Status | None) -> str | None:
    """Which persistent failure an update outcome counts towards, if any."""
    if isinstance(outcome, DeviceNotFoundException):
        return DEVICE_NOT_FOUND
    if isinstance(outcome, InvalidDeviceTokenException):
        return VACUUM_TOKEN
    if outcome is Status.FAILED_MAP_DOWNLOAD:
        return MAP_DOWNLOAD_FAILING
    if isinstance(outcome, MapSavingDisabledException) or outcome is Status.MAP_SAVING_DISABLED:
        return MAP_SAVING_DISABLED
    if isinstance(outcome, EncryptedMapUnsupportedException) or outcome is Status.MAP_ENCRYPTED:
        return MAP_ENCRYPTED
    return None


@callback
def async_report_update(
    hass: HomeAssistant, entry: ConfigEntry, outcome: Exception | XiaomiCloudMapExtractorData
) -> None:
    """Counts failures in a row and raises an issue once they keep happening; clears it once fixed."""
    _async_track_cloud_outage(hass, entry, outcome)
    _async_track_cloud_refusal(hass, entry, outcome)
    _async_track_not_uploaded(hass, entry, outcome)
    _async_track_formats(hass, entry, outcome)
    counters = hass.data.setdefault(DATA_FAILURES, {})
    previous = counters.get(entry.entry_id, {})
    counts: dict[str, int] = {}
    # What this update counts towards: the error, the map status, or None for nothing new.
    counted: Exception | Status | None = outcome if isinstance(outcome, Exception) else None
    if isinstance(outcome, XiaomiCloudMapExtractorData):
        if outcome.lan_reachable is None and VACUUM_UNREACHABLE in previous:
            counts[VACUUM_UNREACHABLE] = previous[VACUUM_UNREACHABLE]  # not asked: nothing new
        elif outcome.lan_reachable is False:
            counts[VACUUM_UNREACHABLE] = previous.get(VACUUM_UNREACHABLE, 0) + 1
        elif outcome.lan_reachable:
            ir.async_delete_issue(hass, DOMAIN, entry_issue_id(VACUUM_UNREACHABLE, entry.entry_id))
        if outcome.status in (Status.OK, Status.UNSUPPORTED_MODEL):
            for key in MAP_FAILURES:
                ir.async_delete_issue(hass, DOMAIN, entry_issue_id(key, entry.entry_id))
        lan_down = outcome.lan_reachable is False
        if not outcome.map_requested:
            # The cached map and its last status, shown again without trying: no new failure. Counting
            # it raised "map download failing" within 30 s of one failed download of a docked vacuum.
            counts.update({key: previous[key] for key in (*MAP_FAILURES, WRONG_MAP_FORMAT) if key in previous})
        else:
            counted = outcome.status
        if lan_down and counted is Status.FAILED_MAP_DOWNLOAD:
            # A Roborock names its map only on the LAN: the LAN repair has the fix (IP address, token).
            counted = None
        if outcome.map_requested and outcome.map_not_uploaded_answer:
            counted = None  # the vacuum said it has not uploaded: `map_not_uploaded` explains it
    elif VACUUM_UNREACHABLE in previous:
        counts[VACUUM_UNREACHABLE] = previous[VACUUM_UNREACHABLE]  # the cloud failed: nothing new
    if (failure := persistent_failure(counted)) is not None:
        counts[failure] = previous.get(failure, 0) + 1
    if counted is Status.FAILED_MAP_DOWNLOAD and _better_format(entry) is not None:
        # The failed downloads the map format can explain; storage that is down neither adds nor ends one.
        assert isinstance(outcome, XiaomiCloudMapExtractorData)
        if explained := previous.get(WRONG_MAP_FORMAT, 0) + (not outcome.map_storage_unavailable):
            counts[WRONG_MAP_FORMAT] = explained
    counters[entry.entry_id] = counts
    detected = _untried_better_format(hass, entry) if counts.get(WRONG_MAP_FORMAT, 0) >= FAILURE_THRESHOLD else None
    raised = {
        failure: count
        for failure, count in counts.items()
        if failure != WRONG_MAP_FORMAT
        and count >= (LAN_UNREACHABLE_UPDATES if failure == VACUUM_UNREACHABLE else FAILURE_THRESHOLD)
        and not (failure == MAP_DOWNLOAD_FAILING and detected is not None)
    }
    for failure, count in raised.items():
        _async_raise(hass, entry, failure, count)
    if raised:
        _async_withdraw_format_offer(hass, entry, outcome)
    elif detected is not None:
        _async_offer_format(hass, entry, detected)


@callback
def _async_track_not_uploaded(
    hass: HomeAssistant, entry: ConfigEntry, outcome: Exception | XiaomiCloudMapExtractorData
) -> None:
    """Raises `map_not_uploaded` once the vacuum keeps saying it has not uploaded its map; clears it once
    it names one."""
    if not isinstance(outcome, XiaomiCloudMapExtractorData) or not outcome.map_requested:
        return  # a failure before the vacuum was asked, or the cached map shown again: nothing new
    all_answers = hass.data.setdefault(DATA_NOT_UPLOADED, {})
    issue_id = entry_issue_id(MAP_NOT_UPLOADED, entry.entry_id)
    if not outcome.map_not_uploaded_answer:
        if outcome.status is Status.OK or not (
            outcome.map_not_uploaded
            or outcome.lan_reachable is False
            or outcome.status is Status.CLOUD_UNAVAILABLE
        ):
            # The vacuum named its map (even if its download failed later): it uploads again.
            all_answers.pop(entry.entry_id, None)
            ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    now = time.monotonic()
    answers = all_answers.setdefault(entry.entry_id, deque())
    answers.append(now)
    while answers and now - answers[0] > NOT_UPLOADED_WINDOW.total_seconds():
        answers.popleft()
    if len(answers) < NOT_UPLOADED_ANSWERS or now - answers[0] < NOT_UPLOADED_REPAIR_AFTER.total_seconds():
        return
    if ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None:
        _LOGGER.warning("%s has not uploaded its map to Xiaomi Cloud for over %d minutes, see Settings → Repairs",
                        vacuum_name(entry), (now - answers[0]) // 60)
    ir.async_delete_issue(hass, DOMAIN, entry_issue_id(MAP_DOWNLOAD_FAILING, entry.entry_id))
    placeholders = {"name": vacuum_name(entry), "model": str(entry.data.get(CONF_MODEL))}
    has_map = outcome.map_data is not None and outcome.last_successful_update_timestamp is not None
    if has_map:
        assert outcome.last_successful_update_timestamp is not None
        placeholders["last_map"] = dt_util.as_local(outcome.last_successful_update_timestamp).strftime(
            "%Y-%m-%d %H:%M"
        )
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        # Nothing in Home Assistant is broken or can fix it: a warning, like `cloud_unavailable`.
        severity=ir.IssueSeverity.WARNING,
        translation_key=MAP_NOT_UPLOADED if has_map else f"{MAP_NOT_UPLOADED}_no_map",
        translation_placeholders=placeholders,
        data={"entry_id": entry.entry_id, "failure": MAP_NOT_UPLOADED},
    )


def _is_cloud_outage(err: Exception) -> bool:
    """A raised update failure because Xiaomi Cloud did not answer (no map to keep showing)."""
    if isinstance(err, RetryLaterException):
        return err.cause == CLOUD_UNAVAILABLE
    return isinstance(err, (FailedConnectionException, ClientError, TimeoutError))


@callback
def _async_track_cloud_outage(
    hass: HomeAssistant, entry: ConfigEntry, outcome: Exception | XiaomiCloudMapExtractorData
) -> None:
    """Raises `cloud_unavailable` once Xiaomi Cloud has not answered for CLOUD_OUTAGE_REPAIR_AFTER."""
    last_map = None
    if isinstance(outcome, XiaomiCloudMapExtractorData):
        if not outcome.map_requested:
            return  # the cached map shown again without asking the cloud: nothing new
        outage = outcome.status is Status.CLOUD_UNAVAILABLE
        if outcome.map_data is not None:
            last_map = outcome.last_successful_update_timestamp
    else:
        outage = _is_cloud_outage(outcome)
    outages = hass.data.setdefault(DATA_CLOUD_OUTAGE, {})
    issue_id = entry_issue_id(CLOUD_UNAVAILABLE, entry.entry_id)
    if not outage:
        # The cloud answered, whatever it said.
        outages.pop(entry.entry_id, None)
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    now = time.monotonic()
    since = outages.setdefault(entry.entry_id, now)
    if now - since < CLOUD_OUTAGE_REPAIR_AFTER.total_seconds():
        return
    if ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None:
        _LOGGER.warning("%s: Xiaomi Cloud has not answered map updates for %d minutes, see Settings → Repairs",
                        vacuum_name(entry), (now - since) // 60)
    _async_withdraw_format_offer(hass, entry, outcome)
    placeholders = {"name": vacuum_name(entry)}
    if last_map is not None:
        placeholders["last_map"] = dt_util.as_local(last_map).strftime("%Y-%m-%d %H:%M")
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=CLOUD_UNAVAILABLE if last_map is not None else f"{CLOUD_UNAVAILABLE}_no_map",
        translation_placeholders=placeholders,
    )


@callback
def _async_track_cloud_refusal(
    hass: HomeAssistant, entry: ConfigEntry, outcome: Exception | XiaomiCloudMapExtractorData
) -> None:
    """Raises `cloud_refused` when Xiaomi refuses even a fresh session; clears it once a map comes through."""
    issue_id = entry_issue_id(CLOUD_REFUSED, entry.entry_id)
    if isinstance(outcome, XiaomiCloudMapExtractorData):
        if outcome.map_requested and outcome.status is not Status.CLOUD_UNAVAILABLE:
            ir.async_delete_issue(hass, DOMAIN, issue_id)  # Xiaomi answered the map update
        return
    if isinstance(outcome, RetryLaterException) and outcome.cause == CLOUD_REFUSED:
        # The password login waits after the account server refused it; the issue raised then stays.
        return
    if not isinstance(outcome, CloudRefusedException):
        return
    if ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None:
        _LOGGER.warning("%s: Xiaomi Cloud refuses map updates (HTTP %d) even after logging in again, "
                        "see Settings → Repairs", vacuum_name(entry), outcome.status)
    _async_withdraw_format_offer(hass, entry, outcome)
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key=CLOUD_REFUSED,
        translation_placeholders={
            "name": vacuum_name(entry),
            "status": str(outcome.status),
            "server": str(entry.data.get(CONF_SERVER)),
            "issues_url": ISSUES_URL,
        },
        data={"entry_id": entry.entry_id, "failure": CLOUD_REFUSED},
    )


def _async_raise(hass: HomeAssistant, entry: ConfigEntry, failure: str, count: int) -> None:
    issue_id = entry_issue_id(failure, entry.entry_id)
    if ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None:
        _LOGGER.warning("%s: %s for %d map updates in a row, see Settings → Repairs", vacuum_name(entry),
                        failure.replace("_", " "), count)
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=failure not in UNFIXABLE_FAILURES,
        # A vacuum Home Assistant can't reach may be on another network on purpose: not an error.
        severity=ir.IssueSeverity.WARNING if failure == VACUUM_UNREACHABLE else ir.IssueSeverity.ERROR,
        translation_key=failure,
        translation_placeholders={
            "name": vacuum_name(entry),
            "server": str(entry.data.get(CONF_SERVER)),
            "host": str(entry.data.get(CONF_HOST)),
            "model": str(entry.data.get(CONF_MODEL)),
            "issues_url": ISSUES_URL,
        },
        data={"entry_id": entry.entry_id, "failure": failure},
    )


def _stored_as_xiaomi(entry: ConfigEntry) -> bool:
    """Entries imported from YAML before 0.1.5 may store the format in lower case."""
    return VacuumApi.known(entry.data.get(CONF_USED_MAP_API) or "") is VacuumApi.XIAOMI


@callback
def _async_track_formats(
    hass: HomeAssistant, entry: ConfigEntry, outcome: Exception | XiaomiCloudMapExtractorData
) -> None:
    """Remembers which format worked or failed, for `_untried_better_format`."""
    status = outcome.status if isinstance(outcome, XiaomiCloudMapExtractorData) else None
    if _stored_as_xiaomi(entry):
        if status is Status.OK:
            hass.data.setdefault(DATA_XIAOMI_FORMAT_WORKED, set()).add(entry.entry_id)
        return
    stored = entry.data.get(CONF_USED_MAP_API)
    if stored and VacuumApi.known(stored) is not VacuumApi.detect(entry.data.get(CONF_MODEL) or ""):
        return  # a third format; without a stored one, setup reads the map in the vendor's
    failed = hass.data.setdefault(DATA_VENDOR_FORMAT_FAILED, set())
    if status is Status.OK:
        failed.discard(entry.entry_id)
    elif status in (Status.FAILED_MAP_PARSING, Status.MAP_ENCRYPTED) or isinstance(
        outcome, EncryptedMapUnsupportedException
    ):
        failed.add(entry.entry_id)


def _better_format(entry: ConfigEntry) -> VacuumApi | None:
    """The detected format of a vacuum set to the Xiaomi one, when its vendor has its own."""
    if not _stored_as_xiaomi(entry):
        return None
    detected = VacuumApi.detect(entry.data.get(CONF_MODEL, ""))
    if detected in (None, VacuumApi.XIAOMI, VacuumApi.UNSUPPORTED):
        return None
    return detected


def _untried_better_format(hass: HomeAssistant, entry: ConfigEntry) -> VacuumApi | None:
    """`_better_format`, unless the map has worked in the Xiaomi one or could not be read in that one."""
    if entry.entry_id in hass.data.get(DATA_XIAOMI_FORMAT_WORKED, ()):
        return None
    if entry.entry_id in hass.data.get(DATA_VENDOR_FORMAT_FAILED, ()):
        return None
    return _better_format(entry)


@callback
def async_check_map_format(hass: HomeAssistant, entry: ConfigEntry, data: XiaomiCloudMapExtractorData) -> None:
    """Offer the vendor's map format when a map can't be read in the Xiaomi one; withdraw it once the map
    works. Downloads that keep failing are counted in `async_report_update`."""
    async_check_format_upgrade(hass, entry)
    issue_id = wrong_map_format_issue_id(entry.entry_id)
    if data.status is Status.OK:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    if (
        data.status is Status.FAILED_MAP_PARSING
        and data.map_requested  # the cached map shown again brings back no offer another issue replaced
        and (detected := _better_format(entry)) is not None
    ):
        _async_offer_format(hass, entry, detected)


def _async_withdraw_format_offer(
    hass: HomeAssistant, entry: ConfigEntry, outcome: Exception | XiaomiCloudMapExtractorData
) -> None:
    """Another issue now explains the missing map, and may say the settings are fine. An offer for a map that
    still can't be read stays: that is no guess."""
    if isinstance(outcome, XiaomiCloudMapExtractorData) and outcome.status is Status.FAILED_MAP_PARSING:
        return
    ir.async_delete_issue(hass, DOMAIN, wrong_map_format_issue_id(entry.entry_id))


def _async_offer_format(hass: HomeAssistant, entry: ConfigEntry, detected: VacuumApi) -> None:
    """Replaces `map_download_failing`, which says the settings are not the problem."""
    ir.async_delete_issue(hass, DOMAIN, entry_issue_id(MAP_DOWNLOAD_FAILING, entry.entry_id))
    issue_id = wrong_map_format_issue_id(entry.entry_id)
    if ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None:
        _LOGGER.warning(
            "The map of %s (%s) could not be loaded in the Xiaomi map format; this model normally uses the %s "
            "format. Open Settings → Repairs to switch it.",
            vacuum_name(entry), entry.data[CONF_MODEL], detected.title(),
        )
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key=WRONG_MAP_FORMAT,
        translation_placeholders={
            "name": vacuum_name(entry),
            "model": entry.data[CONF_MODEL],
            "used_api": VacuumApi.XIAOMI.title(),
            "detected_api": detected.title(),
        },
        data={"entry_id": entry.entry_id, "detected_api": detected.value},
    )


def _new_format(entry: ConfigEntry) -> VacuumApi | None:
    """The format this version reads a vacuum in that was stored as unsupported, if there is one."""
    stored = entry.data.get(CONF_USED_MAP_API)
    if not stored or VacuumApi.known(stored) is not VacuumApi.UNSUPPORTED:
        return None
    detected = VacuumApi.detect(entry.data.get(CONF_MODEL, ""))
    if detected in (None, VacuumApi.UNSUPPORTED):
        return None
    return detected


@callback
def async_warn_unknown_format(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """A stored format this version doesn't know is shown as unsupported; the entry keeps it.

    Warned once per Home Assistant run, not on every setup retry or reload."""
    stored = entry.data.get(CONF_USED_MAP_API)
    warned = hass.data.setdefault(DATA_UNKNOWN_FORMAT_WARNED, set())
    if stored and VacuumApi.known(stored) is None and (entry.entry_id, stored) not in warned:
        warned.add((entry.entry_id, stored))
        _LOGGER.warning(
            "%s (%s) is set to the %s map format, which this version doesn't know; its map is shown "
            "as unsupported",
            vacuum_name(entry), entry.data.get(CONF_MODEL), stored,
        )


@callback
def async_check_format_upgrade(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Offer the format a newer release added for a vacuum stored as unsupported; withdraw it otherwise."""
    issue_id = entry_issue_id(MAP_FORMAT_UPGRADE, entry.entry_id)
    if (detected := _new_format(entry)) is None:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    if ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None:
        _LOGGER.warning(
            "This version reads the map of %s (%s) in the %s format. Open Settings → Repairs to switch it.",
            vacuum_name(entry), entry.data[CONF_MODEL], detected.title(),
        )
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key=MAP_FORMAT_UPGRADE,
        translation_placeholders={
            "name": vacuum_name(entry),
            "model": entry.data[CONF_MODEL],
            "detected_api": detected.title(),
        },
        data={"entry_id": entry.entry_id, "detected_api": detected.value},
    )


@callback
def async_check_unsupported(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Explain a configured format no release reads, at setup; withdraw what no longer holds."""
    if not (model := entry.data.get(CONF_MODEL)):
        return  # not looked up in the cloud yet (an imported YAML entry): reauth fills it in and reloads
    cause = unsupported_cause(entry.data.get(CONF_USED_MAP_API), model)
    raised = None if cause is None else {
        UnsupportedCause.UNSUPPORTED_MODEL: UNSUPPORTED_MODEL,
        UnsupportedCause.UNKNOWN_MAP_FORMAT: UNKNOWN_MAP_FORMAT,
    }.get(cause)
    for key in UNSUPPORTED_ISSUES:
        if key != raised:
            ir.async_delete_issue(hass, DOMAIN, entry_issue_id(key, entry.entry_id))
    if cause is None:
        return
    # Nothing is downloaded any more, so no good map would ever clear these (`map_format_upgrade`
    # included: the entry stays unsupported until the user confirms the switch).
    for key in (WRONG_MAP_FORMAT, *PERSISTENT_FAILURES, CLOUD_UNAVAILABLE, CLOUD_REFUSED):
        ir.async_delete_issue(hass, DOMAIN, entry_issue_id(key, entry.entry_id))
    async_clear_entry_state(hass, entry.entry_id)
    if raised is None:
        return
    placeholders = {"name": vacuum_name(entry), "model": model}
    if raised == UNKNOWN_MAP_FORMAT:
        placeholders["stored"] = str(entry.data.get(CONF_USED_MAP_API))
    else:
        placeholders |= {"issues_url": ISSUES_URL, "request_url": REQUEST_SUPPORT_URL}
    ir.async_create_issue(
        hass,
        DOMAIN,
        entry_issue_id(raised, entry.entry_id),
        is_fixable=False,
        # Nothing is broken that the user could repair; an unresolvable error teaches ignoring Repairs.
        severity=ir.IssueSeverity.WARNING,
        translation_key=raised,
        translation_placeholders=placeholders,
        data={"entry_id": entry.entry_id},
    )
