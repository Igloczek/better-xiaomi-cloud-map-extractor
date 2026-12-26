"""Issues: failures that need the user, raised once they keep happening and cleared once fixed.

- `wrong_map_format`: a vacuum whose map fails in the Xiaomi format gets its vendor's format.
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
- `map_unreadable`: maps download but none can be read, FAILURE_THRESHOLD of them over at least
  UNREADABLE_REPAIR_AFTER (one damaged upload is downloaded several times within seconds). A readable map or
  other settings start over; outages, failed downloads and the cached map neither add nor reset. When the
  model's own map format is another than the stored one, and that one has read no map since start,
  `wrong_map_format` offers it instead. `map_saving_disabled` and `map_encrypted` explain more: each starts
  the count over. Nothing here
  can fix it, so the issue says to update, check the map in the Xiaomi Home app and report it, or, for a model
  this version doesn't recognise, to try the other formats. Either replaces `map_download_failing`.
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
from collections.abc import Iterable, Mapping
from datetime import timedelta
from typing import Any

from aiohttp import ClientError
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_DEVICE_ID, CONF_HOST, CONF_MODEL, CONF_NAME, CONF_PASSWORD, CONF_TOKEN, CONF_USERNAME,
)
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
MAP_UNREADABLE = "map_unreadable"
UNSUPPORTED_MODEL = "unsupported_model"
UNKNOWN_MAP_FORMAT = "unknown_map_format"
# Raised at setup for the configured format, never counted from updates.
UNSUPPORTED_ISSUES = (UNSUPPORTED_MODEL, UNKNOWN_MAP_FORMAT)
MAP_FAILURES = (
    DEVICE_NOT_FOUND, VACUUM_TOKEN, MAP_DOWNLOAD_FAILING, MAP_SAVING_DISABLED, MAP_ENCRYPTED, MAP_NOT_UPLOADED,
    MAP_UNREADABLE,
)
PERSISTENT_FAILURES = (*MAP_FAILURES, VACUUM_UNREACHABLE)
# Fixed outside Home Assistant: the issue explains, it has no fix flow.
UNFIXABLE_FAILURES = (MAP_SAVING_DISABLED, MAP_ENCRYPTED, MAP_NOT_UPLOADED, MAP_UNREADABLE)
# Where support for a model is tracked, for the failures only a new release can fix.
ISSUES_URL = "https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues"
REPORT_URL = "https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/blob/master/docs/report-a-problem.md"
REQUEST_SUPPORT_URL = f"{ISSUES_URL}/new?template=new_platform_request.yml"
# Fixed with the vacuum's own IP address and token, which can be typed in without the cloud.
LAN_FAILURES = (VACUUM_TOKEN, VACUUM_UNREACHABLE)
# Map updates in a row that fail the same way before it is worth asking the user.
FAILURE_THRESHOLD = 3
# Map updates in a row without an answer from the vacuum on the local network: 5 minutes at the
# default interval, so a Wi-Fi drop or a restart of the vacuum raises nothing.
LAN_UNREACHABLE_UPDATES = 30
DATA_FAILURES: HassKey[dict[str, dict[str, int]]] = HassKey(f"{DOMAIN}_failures")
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


# Repairs that already say why the maps can't be read.
UNREADABLE_CAUSES = (MAP_SAVING_DISABLED, MAP_ENCRYPTED)
# How old the first of FAILURE_THRESHOLD unreadable maps must be: retries come within seconds at first.
UNREADABLE_REPAIR_AFTER = timedelta(minutes=5)
# How many maps could not be read since the last one that could, and when the first of them came
# (time.monotonic()), per entry.
DATA_UNREADABLE: HassKey[dict[str, tuple[int, float]]] = HassKey(f"{DOMAIN}_unreadable")
# Entries whose stored format has read a map since Home Assistant started: it is the right one, whatever the
# model says.
DATA_FORMAT_WORKED: HassKey[set[str]] = HassKey(f"{DOMAIN}_format_worked")
# The settings (`entry.data`) each entry was last set up with, while failures may be counted or raised for them.
DATA_SETTINGS: HassKey[dict[str, Mapping[str, Any]]] = HassKey(f"{DOMAIN}_settings")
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
    """Drop what is kept per entry about its updates: the failure counters and the settings they are about."""
    if (settings := hass.data.get(DATA_SETTINGS)) is not None:
        settings.pop(entry_id, None)
    if (counters := hass.data.get(DATA_FAILURES)) is not None:
        counters.pop(entry_id, None)
    if (outages := hass.data.get(DATA_CLOUD_OUTAGE)) is not None:
        outages.pop(entry_id, None)
    if (answers := hass.data.get(DATA_NOT_UPLOADED)) is not None:
        answers.pop(entry_id, None)
    if (unreadable := hass.data.get(DATA_UNREADABLE)) is not None:
        unreadable.pop(entry_id, None)
    if (worked := hass.data.get(DATA_FORMAT_WORKED)) is not None:
        worked.discard(entry_id)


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


# The settings (`entry.data`) a failure is about: once one of them changes, it says nothing about the entry.
_LAN_SETTINGS = frozenset({CONF_HOST, CONF_TOKEN, CONF_USED_MAP_API})
_CLOUD_SETTINGS = frozenset({CONF_SERVER, CONF_DEVICE_ID})
FAILURE_SETTINGS = {
    WRONG_MAP_FORMAT: _LAN_SETTINGS | _CLOUD_SETTINGS,
    MAP_NOT_UPLOADED: _LAN_SETTINGS | _CLOUD_SETTINGS,
    MAP_UNREADABLE: _CLOUD_SETTINGS | {CONF_USED_MAP_API},
    MAP_DOWNLOAD_FAILING: _LAN_SETTINGS | _CLOUD_SETTINGS | {CONF_USERNAME},
    MAP_SAVING_DISABLED: _CLOUD_SETTINGS | {CONF_USED_MAP_API},
    MAP_ENCRYPTED: _CLOUD_SETTINGS | {CONF_USED_MAP_API},
    VACUUM_TOKEN: _LAN_SETTINGS,
    VACUUM_UNREACHABLE: _LAN_SETTINGS,
    DEVICE_NOT_FOUND: _CLOUD_SETTINGS | {CONF_USERNAME, CONF_PASSWORD},
    CLOUD_REFUSED: _CLOUD_SETTINGS | {CONF_USERNAME, CONF_PASSWORD},
    CLOUD_UNAVAILABLE: frozenset({CONF_SERVER}),
}


@callback
def _async_withdraw_failures(hass: HomeAssistant, entry_id: str, failures: Iterable[str]) -> None:
    """Withdraw these issues raised from map updates, and count towards them from zero again."""
    for key in failures:
        ir.async_delete_issue(hass, DOMAIN, entry_issue_id(key, entry_id))
        hass.data.get(DATA_FAILURES, {}).get(entry_id, {}).pop(key, None)
        if key == CLOUD_UNAVAILABLE:
            hass.data.get(DATA_CLOUD_OUTAGE, {}).pop(entry_id, None)
        elif key == MAP_NOT_UPLOADED:
            hass.data.get(DATA_NOT_UPLOADED, {}).pop(entry_id, None)
        elif key == MAP_UNREADABLE:
            hass.data.get(DATA_UNREADABLE, {}).pop(entry_id, None)
            hass.data.get(DATA_FORMAT_WORKED, set()).discard(entry_id)


@callback
def async_check_settings(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """At setup, and when a flow changes the settings (a disabled entry has no setup): a failure about
    a setting that changed since the last setup says nothing about the current ones."""
    settings = hass.data.setdefault(DATA_SETTINGS, {})
    before = settings.get(entry.entry_id, entry.data)
    changed = {key for key in {*before, *entry.data} if before.get(key) != entry.data.get(key)}
    _async_withdraw_failures(
        hass, entry.entry_id, [failure for failure, depends_on in FAILURE_SETTINGS.items() if depends_on & changed]
    )
    settings[entry.entry_id] = entry.data


def persistent_failure(outcome: Exception | Status | None) -> str | None:
    """Which persistent failure an update outcome counts towards, if any."""
    if isinstance(outcome, DeviceNotFoundException):
        return DEVICE_NOT_FOUND
    if isinstance(outcome, InvalidDeviceTokenException) or outcome is Status.INVALID_TOKEN:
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
    _async_track_unreadable(hass, entry, outcome)
    _async_track_cloud_outage(hass, entry, outcome)
    _async_track_cloud_refusal(hass, entry, outcome)
    _async_track_not_uploaded(hass, entry, outcome)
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
            counts.update({key: previous[key] for key in MAP_FAILURES if key in previous})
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
    counters[entry.entry_id] = counts
    for failure, count in counts.items():
        threshold = LAN_UNREACHABLE_UPDATES if failure == VACUUM_UNREACHABLE else FAILURE_THRESHOLD
        if count >= threshold:
            _async_raise(hass, entry, failure, count)


@callback
def _async_track_unreadable(
    hass: HomeAssistant, entry: ConfigEntry, outcome: Exception | XiaomiCloudMapExtractorData
) -> None:
    """Raises `map_unreadable`, or `wrong_map_format` when the model has another format, once the maps that
    download keep being unreadable."""
    all_unreadable = hass.data.setdefault(DATA_UNREADABLE, {})
    issue_id = entry_issue_id(MAP_UNREADABLE, entry.entry_id)
    if persistent_failure(outcome if isinstance(outcome, Exception) else outcome.status) in UNREADABLE_CAUSES:
        all_unreadable.pop(entry.entry_id, None)
        for other in (issue_id, wrong_map_format_issue_id(entry.entry_id)):
            ir.async_delete_issue(hass, DOMAIN, other)
        return
    if not isinstance(outcome, XiaomiCloudMapExtractorData) or not outcome.map_requested:
        return
    if outcome.status is Status.OK:
        all_unreadable.pop(entry.entry_id, None)
        hass.data.setdefault(DATA_FORMAT_WORKED, set()).add(entry.entry_id)
        return
    if outcome.status is not Status.FAILED_MAP_PARSING:
        return
    now = time.monotonic()
    count, first = all_unreadable.get(entry.entry_id, (0, now))
    count += 1
    all_unreadable[entry.entry_id] = (count, first)
    if count < FAILURE_THRESHOLD or now - first < UNREADABLE_REPAIR_AFTER.total_seconds():
        return
    # A cause seen again would have started the count over, so it is outdated; and the maps do download.
    for cause in (*UNREADABLE_CAUSES, MAP_DOWNLOAD_FAILING):
        ir.async_delete_issue(hass, DOMAIN, entry_issue_id(cause, entry.entry_id))
    if ir.async_get(hass).async_get_issue(DOMAIN, wrong_map_format_issue_id(entry.entry_id)) is not None:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    model = str(entry.data.get(CONF_MODEL) or "")
    used = VacuumApi.configured(entry.data.get(CONF_USED_MAP_API), model)
    detected = VacuumApi.detect(model)
    recognised = detected is not VacuumApi.UNSUPPORTED
    format_worked = entry.entry_id in hass.data.get(DATA_FORMAT_WORKED, ())
    if recognised and detected is not used and not format_worked:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        ir.async_create_issue(
            hass,
            DOMAIN,
            wrong_map_format_issue_id(entry.entry_id),
            is_fixable=True,
            severity=ir.IssueSeverity.ERROR,
            translation_key=WRONG_MAP_FORMAT,
            translation_placeholders={
                "name": vacuum_name(entry), "model": model, "used_api": used.title(), "detected_api": detected.title(),
            },
            data={"entry_id": entry.entry_id, "detected_api": detected.value},
        )
        return
    if ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None:
        _LOGGER.warning("%s: %d downloaded maps could not be read, see Settings → Repairs", vacuum_name(entry), count)
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=MAP_UNREADABLE if recognised or format_worked else f"{MAP_UNREADABLE}_unknown_model",
        translation_placeholders={
            "name": vacuum_name(entry),
            "model": model,
            "map_format": used.title(),
            "report_url": REPORT_URL,
            "request_url": REQUEST_SUPPORT_URL,
        },
        data={"entry_id": entry.entry_id, "failure": MAP_UNREADABLE},
    )


@callback
def _async_track_not_uploaded(
    hass: HomeAssistant, entry: ConfigEntry, outcome: Exception | XiaomiCloudMapExtractorData
) -> None:
    """Raises `map_not_uploaded` once the vacuum keeps saying it has not uploaded its map; clears it once
    it names one."""
    if not isinstance(outcome, XiaomiCloudMapExtractorData) or not outcome.map_requested:
        return  # a failure before the vacuum was asked, or the cached map shown again: nothing new
    if outcome.map_name_lookup_failed:
        return  # neither a map name nor "not uploaded": nothing new either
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


def _cloud_not_asked(outcome: XiaomiCloudMapExtractorData) -> bool:
    """Whether the update says nothing about Xiaomi Cloud: it only showed the cached map, or a Roborock, which
    names its map on the LAN, named none (the other vendors that report `map_not_uploaded` don't use the LAN)."""
    return (
        not outcome.map_requested
        or outcome.map_name_lookup_failed
        or (outcome.map_not_uploaded and outcome.lan_reachable is not None)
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
        if _cloud_not_asked(outcome):
            return  # nothing new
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
        if not _cloud_not_asked(outcome) and outcome.status is not Status.CLOUD_UNAVAILABLE:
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


def _better_format(entry: ConfigEntry) -> VacuumApi | None:
    """The detected format of a vacuum set to the Xiaomi one, when its vendor has its own."""
    if entry.data.get(CONF_USED_MAP_API) != VacuumApi.XIAOMI:
        return None
    detected = VacuumApi.detect(entry.data.get(CONF_MODEL, ""))
    if detected in (None, VacuumApi.XIAOMI, VacuumApi.UNSUPPORTED):
        return None
    return detected


@callback
def async_check_map_format(hass: HomeAssistant, entry: ConfigEntry, status: Status) -> None:
    """Offer the vendor's map format after the Xiaomi one failed; withdraw it once the map works.

    Only a real parse failure raises the issue, so a vacuum whose map works in the Xiaomi format
    is never touched.
    """
    async_check_format_upgrade(hass, entry)
    issue_id = wrong_map_format_issue_id(entry.entry_id)
    if status is Status.OK:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    if status is not Status.FAILED_MAP_PARSING or (detected := _better_format(entry)) is None:
        return

    if ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None:
        _LOGGER.warning(
            "The map of %s (%s) could not be read in the Xiaomi map format; this model uses the %s "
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
    detected = VacuumApi.detect(entry.data.get(CONF_MODEL) or "")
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
    _async_withdraw_failures(hass, entry.entry_id, FAILURE_SETTINGS)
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
