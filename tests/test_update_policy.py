"""When to download the map: `MapUpdatePolicy`, a pure policy on an injected monotonic clock.

The connector used naive local wall-clock time for every interval, so at the autumn clock change
(wall clock back by an hour) every throttle stretched by an hour: a failed download meant to be
retried after a minute waited 61 minutes. These tests drive the policy directly with a fake clock;
the update cycle through Home Assistant is in `test_update_cycle.py`, the backoff in
`test_failure_backoff.py`.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.better_xiaomi_cloud_map_extractor import connector as connector_module
from custom_components.better_xiaomi_cloud_map_extractor.connector import XiaomiCloudMapExtractorConnector
from custom_components.better_xiaomi_cloud_map_extractor.connector.model import (
    XiaomiCloudMapExtractorConnectorStatus as Status,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.update_policy import (
    DOWNLOAD,
    FAILED_MAP_RETRY_INTERVAL,
    FAILURE_BACKOFF,
    FAILURE_BACKOFF_AFTER,
    IDLE_MAP_CHECK_INTERVAL,
    MAP_SIGNAL_CHECK_INTERVAL,
    NOISY_SIGNAL_CHANGES,
    NOT_UPLOADED_RETRY,
    NOT_UPLOADED_STUCK_AFTER,
    UNCHANGED_MAP_CHECK_INTERVAL,
    UNCHANGED_MAP_DOWNLOADS,
    MapUpdatePolicy,
    UpdateDecision,
)
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import FailedMapDownloadException
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.client import XiaomiCloudClient

SECOND = timedelta(seconds=1)


class FakeClock:
    """A monotonic clock the test moves by hand."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def tick(self, delta: timedelta) -> None:
        self.now += delta.total_seconds()


def _policy() -> tuple[MapUpdatePolicy, FakeClock]:
    clock = FakeClock()
    return MapUpdatePolicy(clock), clock


def _downloaded(policy: MapUpdatePolicy, *, changed: bool = True) -> None:
    policy.download_started()
    policy.download_worked(changed=changed)


def _failed(policy: MapUpdatePolicy, *, counted: bool = True) -> None:
    policy.download_started()
    policy.download_failed(counted=counted)


def skip(kind: str) -> UpdateDecision:
    return UpdateDecision(False, kind)


# --- Before asking the vacuum --------------------------------------------------------------------

# (setup, has_map, auto_update, expected): None means "ask the vacuum whether it moves".
BEFORE_STATUS: dict[str, tuple[Callable[[MapUpdatePolicy, FakeClock], None], bool, bool, UpdateDecision | None]] = {
    "no map yet": (lambda p, c: None, False, True, DOWNLOAD),
    "no map yet, auto update off": (lambda p, c: None, False, False, DOWNLOAD),
    "map shown": (lambda p, c: _downloaded(p), True, True, None),
    "auto update off": (lambda p, c: _downloaded(p), True, False, skip("skipped_auto_update_off")),
    "forced, auto update off": (lambda p, c: (_downloaded(p), p.force()), True, False, DOWNLOAD),
    "failing, not yet backing off": (
        lambda p, c: [_failed(p) for _ in range(FAILURE_BACKOFF_AFTER - 1)], False, True, DOWNLOAD,
    ),
    "backing off": (
        lambda p, c: [_failed(p) for _ in range(FAILURE_BACKOFF_AFTER)], False, True, skip("skipped_failure_backoff"),
    ),
    "backing off, map shown": (
        lambda p, c: [_failed(p) for _ in range(FAILURE_BACKOFF_AFTER)], True, True, skip("skipped_failure_backoff"),
    ),
    "backing off, first wait over": (
        lambda p, c: ([_failed(p) for _ in range(FAILURE_BACKOFF_AFTER)], c.tick(FAILURE_BACKOFF[0])),
        False, True, DOWNLOAD,
    ),
    "backing off, forced": (
        lambda p, c: ([_failed(p) for _ in range(FAILURE_BACKOFF_AFTER)], p.force()), False, True, DOWNLOAD,
    ),
    "off-the-LAN failures are not counted": (
        lambda p, c: [_failed(p, counted=False) for _ in range(FAILURE_BACKOFF_AFTER + 2)], False, True, DOWNLOAD,
    ),
    "a working download ends the backoff": (
        lambda p, c: ([_failed(p) for _ in range(FAILURE_BACKOFF_AFTER)], _downloaded(p)), True, True, None,
    ),
}


@pytest.mark.parametrize(("setup", "has_map", "auto_update", "expected"), BEFORE_STATUS.values(), ids=BEFORE_STATUS)
def test_decision_before_asking_the_vacuum(setup, has_map: bool, auto_update: bool, expected) -> None:
    policy, clock = _policy()
    setup(policy, clock)

    assert policy.decide_before_status(has_map=has_map, auto_update=auto_update) == expected


def test_force_is_used_once_and_resets_the_backoff() -> None:
    policy, _ = _policy()
    for _ in range(FAILURE_BACKOFF_AFTER):
        _failed(policy)
    policy.force()

    assert policy.decide_before_status(has_map=True, auto_update=True) == DOWNLOAD
    assert policy.failed_downloads == 0
    assert policy.decide_before_status(has_map=True, auto_update=True) is None


# --- Once the vacuum said whether it moves --------------------------------------------------------

# (setup, moving, lan_reachable, last_failed, expected)
AFTER_STATUS: dict[str, tuple[Callable[[MapUpdatePolicy, FakeClock], None], bool | None, bool | None, bool, UpdateDecision]] = {
    "moving": (lambda p, c: _downloaded(p), True, True, False, DOWNLOAD),
    "cannot tell, map still changing": (
        lambda p, c: [_downloaded(p, changed=False) for _ in range(UNCHANGED_MAP_DOWNLOADS - 1)],
        None, None, False, DOWNLOAD,
    ),
    "cannot tell, map unchanged": (
        lambda p, c: [_downloaded(p, changed=False) for _ in range(UNCHANGED_MAP_DOWNLOADS)],
        None, None, False, skip("skipped_unchanged_throttle"),
    ),
    "cannot tell, map unchanged, check due": (
        lambda p, c: ([_downloaded(p, changed=False) for _ in range(UNCHANGED_MAP_DOWNLOADS)],
                      c.tick(UNCHANGED_MAP_CHECK_INTERVAL)),
        None, None, False, DOWNLOAD,
    ),
    "cannot tell, map changed again": (
        lambda p, c: ([_downloaded(p, changed=False) for _ in range(UNCHANGED_MAP_DOWNLOADS)], _downloaded(p)),
        None, None, False, DOWNLOAD,
    ),
    "idle, never downloaded": (lambda p, c: None, False, True, False, DOWNLOAD),
    "idle": (lambda p, c: (_downloaded(p), c.tick(IDLE_MAP_CHECK_INTERVAL - SECOND)), False, True, False,
             skip("skipped_idle")),
    "idle, hourly check due": (lambda p, c: (_downloaded(p), c.tick(IDLE_MAP_CHECK_INTERVAL)), False, True, False,
                               DOWNLOAD),
    "idle, last download failed": (
        lambda p, c: (_failed(p), c.tick(FAILED_MAP_RETRY_INTERVAL - SECOND)), False, True, True, skip("skipped_idle"),
    ),
    "idle, last download failed, retry due": (
        lambda p, c: (_failed(p), c.tick(FAILED_MAP_RETRY_INTERVAL)), False, True, True, DOWNLOAD,
    ),
    "idle, off the LAN": (lambda p, c: (_downloaded(p), c.tick(IDLE_MAP_CHECK_INTERVAL)), False, False, False,
                          skip("skipped_idle")),
    "idle, changed signal followed": (
        lambda p, c: (_downloaded(p), p.map_signal_read("a"), p.map_signal_read("b")), False, True, False, DOWNLOAD,
    ),
    "idle, changed signal followed even off the LAN": (
        lambda p, c: (_downloaded(p), p.map_signal_read("a"), p.map_signal_read("b")), False, False, False, DOWNLOAD,
    ),
}


@pytest.mark.parametrize(
    ("setup", "moving", "lan_reachable", "last_failed", "expected"), AFTER_STATUS.values(), ids=AFTER_STATUS
)
def test_decision_once_the_vacuum_answered(setup, moving, lan_reachable, last_failed: bool, expected) -> None:
    policy, clock = _policy()
    setup(policy, clock)

    assert policy.decide(moving, lan_reachable=lan_reachable, last_failed=last_failed) == expected


# --- Backoff and the map signal --------------------------------------------------------------------


def test_retry_after_counts_down_the_backoff() -> None:
    policy, clock = _policy()
    for _ in range(FAILURE_BACKOFF_AFTER - 1):
        _failed(policy)
    assert policy.retry_after() is None

    _failed(policy)
    assert policy.retry_after() == FAILURE_BACKOFF[0].total_seconds()
    clock.tick(FAILURE_BACKOFF[0] - SECOND)
    assert policy.retry_after() == 1
    clock.tick(SECOND)
    assert policy.retry_after() is None

    _failed(policy)
    assert policy.retry_after() == FAILURE_BACKOFF[1].total_seconds()
    _failed(policy)
    assert policy.retry_after() == FAILURE_BACKOFF[-1].total_seconds()  # stays at the longest wait


def _failed_while(policy: MapUpdatePolicy, moving: bool | None, times: int = FAILURE_BACKOFF_AFTER) -> None:
    for _ in range(times):
        policy.download_started()
        policy.download_failed(moving=moving)


@pytest.mark.parametrize("moving_at_failure", [False, None], ids=["idle", "not asked (no map yet, forced)"])
def test_backoff_that_began_while_not_moving_ends_when_the_vacuum_moves(moving_at_failure: bool | None) -> None:
    """#135: the backoff of a docked vacuum held back the live map once it started cleaning. While it
    waits, the vacuum is still asked whether it moves; moving, the count starts again and it downloads."""
    policy, _ = _policy()
    _failed_while(policy, moving_at_failure)
    assert policy.retry_after() is not None

    assert policy.decide_before_status(has_map=True, auto_update=True, can_ask=True) is None
    assert policy.decide(False, lan_reachable=True, last_failed=True) == skip("skipped_failure_backoff")
    assert policy.decide_before_status(has_map=True, auto_update=True, can_ask=True) is None
    assert policy.decide(True, lan_reachable=True, last_failed=True) == DOWNLOAD
    assert policy.failed_downloads == 0
    assert policy.retry_after() is None


def test_backoff_of_a_vacuum_that_kept_failing_while_moving_holds() -> None:
    """The other side: a vacuum that keeps failing while it cleans (a slow upload) still waits, without
    a status read per update."""
    policy, _ = _policy()
    _failed_while(policy, True)

    assert policy.decide_before_status(has_map=True, auto_update=True, can_ask=True) == skip("skipped_failure_backoff")


def test_backoff_of_a_vacuum_moving_since_its_unasked_failures_holds() -> None:
    """Failures without a status read (no map yet) of a vacuum that then says it moves happened while it
    moved: the wait holds. Without a map it is still asked whether it moves at every update (a status
    read, no download: #169, its first reads after setup can say it moves while docked); once a map is
    shown it is not asked again until the wait ends."""
    policy, _ = _policy()
    _failed_while(policy, None)

    for _ in range(2):
        assert policy.decide_before_status(has_map=False, auto_update=True, can_ask=True) is None
        assert policy.decide(True, lan_reachable=True, last_failed=True, has_map=False) == skip(
            "skipped_failure_backoff"
        )
    assert policy.failed_downloads == FAILURE_BACKOFF_AFTER
    assert policy.decide_before_status(has_map=True, auto_update=True, can_ask=True) == skip(
        "skipped_failure_backoff"
    )


@pytest.mark.parametrize(
    ("can_ask", "auto_update"), [(False, True), (True, False)], ids=["vacuum not set up", "auto update off"]
)
def test_backoff_holds_when_the_vacuum_is_not_asked(can_ask: bool, auto_update: bool) -> None:
    policy, _ = _policy()
    _failed_while(policy, False)

    assert policy.decide_before_status(has_map=True, auto_update=auto_update, can_ask=can_ask) == skip(
        "skipped_failure_backoff"
    )


def test_vacuum_that_cannot_tell_is_asked_once_while_backing_off() -> None:
    """viomi.vacuum.x1 cannot report whether it moves: asked once, then the backoff waits without asking."""
    policy, _ = _policy()
    _failed_while(policy, None)

    assert policy.decide_before_status(has_map=True, auto_update=True, can_ask=True) is None
    assert policy.decide(None, lan_reachable=None, last_failed=True) == skip("skipped_failure_backoff")
    assert policy.decide_before_status(has_map=True, auto_update=True, can_ask=True) == skip(
        "skipped_failure_backoff"
    )


def test_moving_vacuum_that_keeps_failing_backs_off_again() -> None:
    """Ending the backoff when cleaning starts does not end it for good: failures while moving count."""
    policy, _ = _policy()
    _failed_while(policy, False)
    policy.decide_before_status(has_map=True, auto_update=True, can_ask=True)
    assert policy.decide(True, lan_reachable=True, last_failed=True) == DOWNLOAD

    _failed_while(policy, True)
    assert policy.retry_after() is not None
    assert policy.decide_before_status(has_map=True, auto_update=True, can_ask=True) == skip("skipped_failure_backoff")


def test_idle_map_without_a_new_upload_waits_for_the_hourly_check() -> None:
    """#135: an idle vacuum that named no new map keeps the shown one. Nothing counts towards the backoff,
    and the next try is the hourly check, even when the map status still says an earlier download failed."""
    policy, clock = _policy()
    _downloaded(policy)
    _failed_while(policy, False, times=1)
    clock.tick(FAILED_MAP_RETRY_INTERVAL)
    policy.download_started()
    policy.download_not_uploaded_idle()

    assert policy.failed_downloads == 1
    clock.tick(IDLE_MAP_CHECK_INTERVAL - SECOND)
    assert policy.decide(False, lan_reachable=True, last_failed=True) == skip("skipped_idle")
    clock.tick(SECOND)
    assert policy.decide(False, lan_reachable=True, last_failed=True) == DOWNLOAD


def test_idle_map_without_a_new_upload_stops_following_the_changed_signal() -> None:
    """A changed map signal the vacuum has not uploaded a map for is not downloaded again every minute."""
    policy, clock = _policy()
    _downloaded(policy)
    policy.map_signal_read("a")
    assert policy.map_signal_read("b")
    policy.download_started()
    policy.download_not_uploaded_idle()

    clock.tick(MAP_SIGNAL_CHECK_INTERVAL)
    assert policy.start_signal_check()
    assert not policy.map_signal_read("b")
    assert policy.decide(False, lan_reachable=True, last_failed=False) == skip("skipped_idle")


def test_signal_is_read_once_per_interval() -> None:
    policy, clock = _policy()
    assert policy.start_signal_check()
    assert not policy.start_signal_check()
    clock.tick(MAP_SIGNAL_CHECK_INTERVAL - SECOND)
    assert not policy.start_signal_check()
    clock.tick(SECOND)
    assert policy.start_signal_check()


def test_first_signal_is_the_baseline_and_a_change_is_followed_until_the_map_changes() -> None:
    policy, _ = _policy()
    _downloaded(policy)
    assert not policy.map_signal_read("a")
    assert not policy.map_signal_read("a")
    assert policy.map_signal_read("b")
    assert not policy.start_signal_check()  # following: no read needed

    _downloaded(policy, changed=False)  # the vacuum has not uploaded the edited map yet
    assert policy.decide(False, lan_reachable=True, last_failed=False) == DOWNLOAD
    _downloaded(policy, changed=True)
    assert policy.decide(False, lan_reachable=True, last_failed=False) == skip("skipped_idle")
    assert not policy.map_signal_read("b")  # the new baseline
    assert policy.signal_misses == 0


def test_failed_download_stops_following_until_the_next_read() -> None:
    policy, _ = _policy()
    _downloaded(policy)
    policy.map_signal_read("a")
    policy.map_signal_read("b")

    _failed(policy)

    assert policy.decide(False, lan_reachable=True, last_failed=True) == skip("skipped_idle")
    assert policy.map_signal_read("b")  # still changed: followed again


def test_noisy_signal_is_ignored_until_restart() -> None:
    policy, clock = _policy()
    _downloaded(policy)
    policy.map_signal_read(0)
    became_noisy = []
    for change in range(1, NOISY_SIGNAL_CHANGES + 1):
        assert policy.map_signal_read(change)
        for _ in range(UNCHANGED_MAP_DOWNLOADS):
            became_noisy.append(policy.download_worked(changed=False))
    assert became_noisy.count(True) == 1 and became_noisy[-1]
    assert policy.signal_ignored
    clock.tick(MAP_SIGNAL_CHECK_INTERVAL)
    assert not policy.start_signal_check()


# --- The connector keeps time on the monotonic clock -------------------------------------------------


class _AutumnWallClock(datetime):
    """Local wall-clock time that goes back an hour at 03:00 CEST, like Europe/Warsaw in October."""

    monotonic: FakeClock
    start = datetime(2026, 10, 25, 2, 59, 30)

    @classmethod
    def now(cls, tz=None):
        wall = cls.start + timedelta(seconds=cls.monotonic.now - 1000.0)
        return wall - timedelta(hours=1) if wall >= datetime(2026, 10, 25, 3, 0) else wall


async def test_autumn_clock_change_does_not_stretch_the_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed download of an idle vacuum is tried again a minute later, not 61 minutes later."""
    clock = FakeClock()
    _AutumnWallClock.monotonic = clock
    # The connector's only wall clock (the download times); the retry must not follow it.
    monkeypatch.setattr(connector_module.dt_util, "utcnow", lambda: _AutumnWallClock.now().replace(tzinfo=UTC))
    extractor = XiaomiCloudMapExtractorConnector(MagicMock(), MagicMock(model="roborock.vacuum.s5"), None)
    extractor._policy = MapUpdatePolicy(clock)
    extractor._cloud.client = MagicMock(spec=XiaomiCloudClient)
    extractor._cloud.client.has_service_token.return_value = True
    extractor._cloud.client.is_session_expiring.return_value = False
    vacuum = MagicMock()
    vacuum.get_map = AsyncMock(side_effect=FailedMapDownloadException())
    vacuum.should_update_map = AsyncMock(return_value=False)  # docked
    vacuum.map_signal = AsyncMock(return_value=3)  # the same map all along
    vacuum.lan_reachable = True
    extractor._vacuum = vacuum
    extractor._map_cache.map_data = MagicMock(name="map shown")

    await extractor.get_data()  # 02:59:30 CEST: the download fails, the map stays shown
    assert vacuum.get_map.await_count == 1
    assert extractor._map_cache.status is Status.FAILED_MAP_DOWNLOAD

    clock.tick(FAILED_MAP_RETRY_INTERVAL)  # 02:00:30 CET on the wall clock
    with contextlib.suppress(FailedMapDownloadException):
        await extractor.get_data()

    assert vacuum.get_map.await_count == 2


# --- "Update map" off without a map, and a moving vacuum's "not uploaded" (#135) -------------------


@pytest.mark.parametrize("failed", [1, FAILURE_BACKOFF_AFTER + 2], ids=["one failure", "past the backoff"])
def test_auto_update_off_without_a_map_tries_once(failed: int) -> None:
    """#135: with "Update map" off, a vacuum without a map was downloaded at every update (`not has_map`
    came before the switch), then every 5 minutes for good once the backoff began: 6 map requests in 7
    minutes after a Home Assistant restart. It now gets one try per setup; then only "Force map update"
    asks, and switching updates back on resumes them."""
    policy, clock = _policy()
    assert policy.decide_before_status(has_map=False, auto_update=False) == DOWNLOAD
    for _ in range(failed):
        _failed(policy)
    clock.tick(FAILURE_BACKOFF[-1])

    assert policy.decide_before_status(has_map=False, auto_update=False) == skip("skipped_auto_update_off")
    assert policy.decide_before_status(has_map=False, auto_update=False, can_ask=True) == skip(
        "skipped_auto_update_off"
    )
    policy.force()
    assert policy.decide_before_status(has_map=False, auto_update=False) == DOWNLOAD
    _failed(policy)
    assert policy.decide_before_status(has_map=False, auto_update=False) == skip("skipped_auto_update_off")
    assert policy.decide_before_status(has_map=False, auto_update=True) == DOWNLOAD


def _not_uploaded_while(policy: MapUpdatePolicy, moving: bool | None) -> None:
    policy.download_started()
    policy.download_failed(moving=moving, not_uploaded=True)


def test_moving_vacuum_that_has_not_uploaded_is_asked_at_the_next_update() -> None:
    """#135: a moving Roborock's "retry" means its upload is under way. 1.2.0-beta.3 asked again only
    30 s later and counted the answers towards the 1- and 5-minute failure backoff; a healthy S8's map
    keeps changing while it cleans, so every later ask started a new upload and got "retry" again for
    the whole clean. The next update asks again, and no backoff starts."""
    policy, clock = _policy()
    _downloaded(policy)
    for _ in range(FAILURE_BACKOFF_AFTER + 2):
        _not_uploaded_while(policy, True)
        assert policy.retry_after() is None
        assert policy.failed_downloads == 0
        assert policy.decide_before_status(has_map=True, auto_update=True, can_ask=True) is None
        assert policy.decide(True, lan_reachable=True, last_failed=True) == DOWNLOAD
        clock.tick(timedelta(seconds=10))

    _downloaded(policy)
    assert policy.retry_after() is None


def test_moving_vacuum_whose_upload_is_stuck_is_asked_every_30_seconds() -> None:
    """A run of "not uploaded" answers that lasts NOT_UPLOADED_STUCK_AFTER (the S6 MaxV, for hours) looks
    stuck: then one ask per NOT_UPLOADED_RETRY, never the 5-minute failure backoff, so the repair gets its
    answers and a recovered upload is seen within 30 s. A named map, an idle vacuum keeping its map, and
    any other failure end the run; "Force map update" asks at once."""
    policy, clock = _policy()
    _not_uploaded_while(policy, True)
    clock.tick(NOT_UPLOADED_STUCK_AFTER - SECOND)
    _not_uploaded_while(policy, True)
    assert policy.retry_after() is None
    clock.tick(SECOND)
    _not_uploaded_while(policy, True)
    assert policy.retry_after() == NOT_UPLOADED_RETRY.total_seconds()
    assert policy.decide_before_status(has_map=True, auto_update=True, can_ask=True) == skip(
        "skipped_failure_backoff"
    )
    clock.tick(NOT_UPLOADED_RETRY)
    assert policy.decide_before_status(has_map=True, auto_update=True, can_ask=True) is None
    assert policy.decide(True, lan_reachable=True, last_failed=True) == DOWNLOAD
    _not_uploaded_while(policy, True)
    assert policy.retry_after() == NOT_UPLOADED_RETRY.total_seconds()
    assert policy.failed_downloads == 0

    policy.force()
    assert policy.decide_before_status(has_map=True, auto_update=True, can_ask=True) == DOWNLOAD

    for end in (_downloaded, lambda p: p.download_not_uploaded_idle(), _failed):
        _not_uploaded_while(policy, True)
        assert policy.retry_after() == NOT_UPLOADED_RETRY.total_seconds()
        end(policy)
        clock.tick(timedelta(seconds=10))
        _not_uploaded_while(policy, True)
        assert policy.retry_after() is None, "a new run starts"
        clock.tick(NOT_UPLOADED_STUCK_AFTER)


@pytest.mark.parametrize("moving", [False, None], ids=["idle", "not asked"])
def test_not_uploaded_wait_is_only_for_a_moving_vacuum(moving: bool | None) -> None:
    policy, _ = _policy()
    _not_uploaded_while(policy, moving)

    assert policy.retry_after() is None


def test_moving_not_uploaded_answer_ends_a_failure_backoff() -> None:
    """Failures before the vacuum moved (no map while docked) do not hold back the asks of a clean: once
    it answers "not uploaded" while moving, the next update asks again."""
    policy, _ = _policy()
    for _ in range(FAILURE_BACKOFF_AFTER):
        _failed(policy)
    assert policy.retry_after() is not None
    _not_uploaded_while(policy, True)

    assert policy.retry_after() is None
    assert policy.failed_downloads == 0
