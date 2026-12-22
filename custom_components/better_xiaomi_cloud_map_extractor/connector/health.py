"""Always-on, bounded, redacted per-entry health record for diagnostics.

Tracks the outcome of each stage of a map update (cloud session, device lookup, run state,
map signal, map name, map URL, map download, parse, render, and vendor-specific stages), the
answers to the vacuum's map-name lookups over the last day, plus a bounded ring buffer of notable
events. All values are primitive and redacted by construction
so diagnostics can be attached to public issues without debug logging or reproduction.
"""

from __future__ import annotations

import datetime as dt
import threading
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Self

if TYPE_CHECKING:
    from .vacuums.base.vacuum_base import MapUpdateTimings

StageStatus = Literal["ok", "degraded", "failed", "skipped"]
UpdateKind = Literal[
    "downloaded",
    "skipped_idle",
    "skipped_unchanged_throttle",
    "skipped_auto_update_off",
    "skipped_failure_backoff",
    "skipped_unsupported_model",
    "failed",
]

# What a vacuum's map-name lookup answered: a map to download (`named`); the vacuum saying it has not
# uploaded one (a Roborock's "retry") when a map was needed (`not_uploaded`: moving, no map shown, or
# "Force map update"), or while idle with its shown map kept (`not_uploaded_idle`, a healthy docked
# vacuum's usual answer); or no usable answer (`no_answer`: off the LAN, none, empty).
MapNameAnswer = Literal["named", "not_uploaded", "not_uploaded_idle", "no_answer"]
MAP_NAME_ANSWERS: tuple[MapNameAnswer, ...] = ("named", "not_uploaded", "not_uploaded_idle", "no_answer")

HEALTH_SCHEMA_VERSION = 1
MAX_RECENT_EVENTS = 40
# How far back an event of the same stage, status and reason is merged into (`_append_event`).
EVENT_MERGE_WINDOW = 4
MAX_DETAIL_STR_LEN = 120
# Map-name lookups are counted per minute for the last day: fixed memory at any update rate.
MAP_NAME_BUCKET_SECONDS = 60
MAP_NAME_BUCKETS = 24 * 60

# Rare lifecycle milestones worth keeping in recent_events even when their status is "ok".
MILESTONE_EVENTS: frozenset[tuple[str, str]] = frozenset({
    ("cloud_session", "renewed"),
    ("cloud_session", "password_login_ok"),
    ("device_lookup", "ok"),
})


def _iso(moment: dt.datetime) -> str:
    return moment.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _now_iso() -> str:
    return _iso(dt.datetime.now(dt.UTC))


def _sanitize_detail(detail: dict[str, Any] | None) -> dict[str, int | float | bool | str | None]:
    """Keep only primitive values and cap string length so raw objects/blobs never enter health."""
    if not detail:
        return {}
    clean: dict[str, int | float | bool | str | None] = {}
    for key, value in detail.items():
        if not isinstance(key, str):
            continue
        if value is None or isinstance(value, (bool, int, float)):
            clean[key] = value
        elif isinstance(value, str):
            clean[key] = value[:MAX_DETAIL_STR_LEN]
    return clean


def http_failure_reason(http_status: int | None, error_type: str | None) -> tuple[str, dict[str, Any]]:
    """Map an HTTP status or download exception type to a unified machine-readable reason."""
    if http_status is not None:
        if http_status == 401:
            reason = "http_401"
        elif http_status == 403:
            reason = "http_403"
        elif http_status == 404:
            reason = "http_404"
        elif 500 <= http_status <= 599:
            reason = "http_5xx"
        else:
            reason = "http_error"
        return reason, {"http_status": http_status}
    if error_type:
        return "download_error", {"error_type": error_type}
    return "download_error", {}


@dataclass
class _StageRecord:
    status: StageStatus
    reason: str
    detail: dict[str, int | float | bool | str | None] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=lambda: {"ok": 0, "degraded": 0, "failed": 0, "skipped": 0})
    consecutive_failures: int = 0
    last_at: str | None = None
    last_ok_at: str | None = None
    last_failure_at: str | None = None
    last_failure_reason: str | None = None
    last_failure_detail: dict[str, int | float | bool | str | None] | None = None

    def as_dict(self: Self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason": self.reason,
            "detail": dict(self.detail),
            "counts": dict(self.counts),
            "consecutive_failures": self.consecutive_failures,
            "last_at": self.last_at,
            "last_ok_at": self.last_ok_at,
            "last_failure_at": self.last_failure_at,
            "last_failure_reason": self.last_failure_reason,
            "last_failure_detail": dict(self.last_failure_detail) if self.last_failure_detail is not None else None,
        }


class HealthRecorder:
    """Thread-safe, bounded, in-memory health recorder for one config entry."""

    def __init__(self: Self) -> None:
        self._lock = threading.Lock()
        self._started_at = _now_iso()
        self._stages: dict[str, _StageRecord] = {}
        self._recent_events: deque[dict[str, Any]] = deque(maxlen=MAX_RECENT_EVENTS)
        self._updates: dict[str, Any] = {
            "total": 0,
            "downloaded": 0,
            "skipped_idle": 0,
            "skipped_unchanged_throttle": 0,
            "skipped_auto_update_off": 0,
            "skipped_failure_backoff": 0,
            "skipped_unsupported_model": 0,
            "failed": 0,
            "last_outcome": None,
            "last_outcome_at": None,
            "last_timings_ms": None,
        }
        # Map-name lookups: (minute, counts by answer) for the last MAP_NAME_BUCKETS minutes, the last
        # named map, and the current run of "not uploaded" answers since it.
        self._map_name_buckets: deque[tuple[int, dict[str, int]]] = deque(maxlen=MAP_NAME_BUCKETS)
        self._last_named_at: str | None = None
        self._not_uploaded_since: str | None = None
        self._not_uploaded_in_a_row = 0

    def record(
        self: Self,
        stage: str,
        status: StageStatus,
        reason: str,
        detail: dict[str, Any] | None = None,
    ) -> None:
        """Record the outcome of one pipeline stage."""
        now = _now_iso()
        clean = _sanitize_detail(detail)
        with self._lock:
            existing = self._stages.get(stage)
            if existing is None:
                rec = _StageRecord(status=status, reason=reason, detail=clean, last_at=now)
                self._stages[stage] = rec
                prev_status: StageStatus | None = None
            else:
                rec = existing
                prev_status = rec.status
                rec.last_at = now

            rec.counts[status] += 1

            if status == "skipped":
                # A skip shows only until the stage has a real outcome; it never hides one.
                if prev_status in (None, "skipped"):
                    rec.status, rec.reason, rec.detail = status, reason, clean
                return

            rec.status, rec.reason, rec.detail = status, reason, clean
            if status == "failed":
                rec.consecutive_failures += 1
                rec.last_failure_at = now
                rec.last_failure_reason = reason
                rec.last_failure_detail = dict(clean)
            else:
                rec.consecutive_failures = 0
            if status == "ok":
                rec.last_ok_at = now
                # An "ok" is an event only as a recovery or a rare milestone.
                if prev_status not in ("failed", "degraded") and (stage, reason) not in MILESTONE_EVENTS:
                    return
            self._append_event(now, stage, status, reason, clean)

    def record_update(
        self: Self,
        kind: UpdateKind,
        outcome: str,
        timings: MapUpdateTimings | None = None,
    ) -> None:
        """Record one top-level update cycle outcome."""
        now = _now_iso()
        timings_dict: dict[str, Any] | None = None
        if timings is not None:
            timings_dict = {
                "map_name": round(float(timings.name_ms), 1),
                "url": round(float(timings.url_ms), 1),
                "download": round(float(timings.download_ms), 1),
                "parse": round(float(timings.parse_ms), 1),
                "render": round(float(timings.render_ms), 1),
                "total": round(float(timings.total_ms), 1),
                "unchanged": bool(timings.unchanged),
                "skipped_download": bool(timings.skipped_download),
                "skipped_parse": bool(timings.skipped_parse),
                "skipped_render": bool(timings.skipped_render),
            }
        with self._lock:
            self._updates["total"] += 1
            self._updates[kind] += 1
            self._updates["last_outcome"] = outcome
            self._updates["last_outcome_at"] = now
            if timings_dict is not None:
                self._updates["last_timings_ms"] = timings_dict

    def record_map_name_request(self: Self, answer: MapNameAnswer) -> None:
        """Count one map-name lookup (on a Roborock, one `get_map_v1` request to the vacuum) by its answer.

        `named` ends a run of `not_uploaded` answers; the other answers leave it as it is. The counts cover
        this config entry since `started_at` only: requests from the Xiaomi Home app are not seen.
        """
        now = dt.datetime.now(dt.UTC)
        minute = int(now.timestamp()) // MAP_NAME_BUCKET_SECONDS
        with self._lock:
            if not self._map_name_buckets or self._map_name_buckets[-1][0] != minute:
                self._map_name_buckets.append((minute, dict.fromkeys(MAP_NAME_ANSWERS, 0)))
            self._map_name_buckets[-1][1][answer] += 1
            if answer == "named":
                self._last_named_at = _iso(now)
                self._not_uploaded_since = None
                self._not_uploaded_in_a_row = 0
            elif answer == "not_uploaded":
                if self._not_uploaded_since is None:
                    self._not_uploaded_since = _iso(now)
                self._not_uploaded_in_a_row += 1

    def _map_name_requests(self: Self) -> dict[str, Any]:
        minute = int(dt.datetime.now(dt.UTC).timestamp()) // MAP_NAME_BUCKET_SECONDS
        windows = {"last_1h": 60, "last_24h": MAP_NAME_BUCKETS}
        totals: dict[str, dict[str, int]] = {name: dict.fromkeys(MAP_NAME_ANSWERS, 0) for name in windows}
        for bucket_minute, counts in self._map_name_buckets:
            for name, minutes in windows.items():
                if minute - bucket_minute < minutes:
                    for answer, count in counts.items():
                        totals[name][answer] += count
        return {
            **totals,
            "last_named_at": self._last_named_at,
            "not_uploaded_since": self._not_uploaded_since,
            "not_uploaded_in_a_row": self._not_uploaded_in_a_row,
        }

    def _append_event(
        self: Self,
        now: str,
        stage: str,
        status: StageStatus,
        reason: str,
        detail: dict[str, int | float | bool | str | None],
    ) -> None:
        # The same outcome merges into its stage's latest event while only events of other stages
        # follow it, within the last few: two stages failing at every update (an S40 Pro's trajectory
        # and map path while cleaning) must not push everything else out of the buffer.
        for event in list(self._recent_events)[-1 : -EVENT_MERGE_WINDOW - 1 : -1]:
            if event["stage"] != stage:
                continue
            if event["status"] == status and event["reason"] == reason:
                event["count"] += 1
                event["last_at"] = now
                event["detail"] = dict(detail)
                return
            break
        self._recent_events.append({
            "at": now,
            "last_at": now,
            "stage": stage,
            "status": status,
            "reason": reason,
            "count": 1,
            "detail": dict(detail),
        })

    def as_dict(self: Self) -> dict[str, Any]:
        """Return a JSON-serializable snapshot of the health record."""
        with self._lock:
            updates = dict(self._updates)
            if isinstance(updates.get("last_timings_ms"), dict):
                updates["last_timings_ms"] = dict(updates["last_timings_ms"])
            return {
                "schema_version": HEALTH_SCHEMA_VERSION,
                "started_at": self._started_at,
                "collected_at": _now_iso(),
                "updates": updates,
                "stages": {name: rec.as_dict() for name, rec in self._stages.items()},
                "map_name_requests": self._map_name_requests(),
                "recent_events": [
                    {**event, "detail": dict(event["detail"])}
                    for event in self._recent_events
                ],
            }
