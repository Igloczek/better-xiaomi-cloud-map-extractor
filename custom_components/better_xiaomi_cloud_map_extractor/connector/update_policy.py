"""When to download the map: a pure policy on a monotonic clock.

The connector asks the vacuum whether it moves and reads its map signal (`BaseXiaomiCloudVacuum`), and
tells the policy what came of each download; the policy only decides. It keeps time with an injected
monotonic clock, so a wall-clock change (the autumn clock change, an NTP correction) never stretches or
shortens a throttle.
"""
import time
from collections.abc import Callable, Hashable
from dataclasses import dataclass
from datetime import timedelta
from typing import Self

from .health import UpdateKind

# A vacuum that cannot report whether it moves (no status over the local network) gets its map
# downloaded every update only while the map changes. After this many identical downloads it is
# checked once per UNCHANGED_MAP_CHECK_INTERVAL until it changes again (upstream #764, #719).
UNCHANGED_MAP_DOWNLOADS = 3
UNCHANGED_MAP_CHECK_INTERVAL = timedelta(minutes=1)
# A vacuum that reports it is idle or docked is not downloaded every minute: a download costs cloud
# calls and parsing, and makes a Roborock upload its map. A map edited in the Xiaomi Home app meanwhile
# (another map, rooms, no-go zones) is noticed from the vendor's map signal, a few properties read
# without downloading (`BaseXiaomiCloudVacuum.map_signal`) once per MAP_SIGNAL_CHECK_INTERVAL. A changed
# signal is followed by up to UNCHANGED_MAP_DOWNLOADS downloads until the map changes (the vacuum
# uploads the edited map after the property changes). A signal that changes NOISY_SIGNAL_CHANGES times
# without the map changing is ignored until restart. Every idle vacuum is still downloaded once per
# IDLE_MAP_CHECK_INTERVAL, for what no signal shows; "Force map update" downloads at once.
MAP_SIGNAL_CHECK_INTERVAL = timedelta(minutes=1)
NOISY_SIGNAL_CHANGES = 3
IDLE_MAP_CHECK_INTERVAL = timedelta(hours=1)
# A download that failed while the vacuum is idle (a short Xiaomi Cloud outage) is tried again after
# this long, not at the next hourly check: the map and its status come back, and a failure that keeps
# happening reaches the repair from real attempts.
FAILED_MAP_RETRY_INTERVAL = timedelta(minutes=1)
# A download that keeps failing (no map uploaded, a map file the cloud refuses, a vacuum without a
# state whose map fails) is not tried at every update: after FAILURE_BACKOFF_AFTER failures in a row the
# next attempt waits FAILURE_BACKOFF[0], every later one FAILURE_BACKOFF[1]. A working download or
# "Force map update" ends the wait. A failure because the vacuum does not answer on the LAN is not
# counted: the LAN repair counts updates. A vacuum that was not moving at the last failure is still asked
# whether it moves during the wait (a status read, not a download): once it starts cleaning, the count
# starts again and the map downloads at once. Failures while it moves back off as before.
# An idle vacuum that has not uploaded a map since the one shown (a docked Roborock answering "retry")
# keeps that map: no failure, and the next try is the hourly check (`download_not_uploaded_idle`).
FAILURE_BACKOFF_AFTER = 3
FAILURE_BACKOFF = (timedelta(minutes=1), timedelta(minutes=5))
# A moving vacuum that answered it has not uploaded its map (a Roborock's "retry": its upload is under
# way, ask again shortly) was already asked again within a few seconds in the same update
# (`NOT_UPLOADED_REASK` in `base/vacuum_base.py`), and is asked at the next update after that: its map
# keeps changing while it moves, so an ask 30 s or minutes later starts a new upload and gets "retry"
# again (#135, a healthy S8 for a whole clean). These answers are not failures and start no backoff.
# Only once a run of them has lasted NOT_UPLOADED_STUCK_AFTER does the upload look stuck: then it is asked
# once per NOT_UPLOADED_RETRY, fewer requests while the `map_not_uploaded` repair explains it.
NOT_UPLOADED_STUCK_AFTER = timedelta(minutes=10)
NOT_UPLOADED_RETRY = timedelta(seconds=30)


@dataclass(frozen=True, slots=True)
class UpdateDecision:
    """Whether this update downloads the map, and if not, why (the health record's update kind)."""

    download: bool
    skipped: UpdateKind | None = None


DOWNLOAD = UpdateDecision(True)


def _skip(kind: UpdateKind) -> UpdateDecision:
    return UpdateDecision(False, kind)


class MapUpdatePolicy:
    """Decides when to download the map, from what the vacuum and the last downloads said."""

    def __init__(self: Self, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock if clock is not None else time.monotonic
        self._forced = False
        self._login_retry_at: float | None = None
        self._last_download: float | None = None
        self._unchanged_downloads = 0
        self._failed_downloads = 0
        # While backing off: whether the vacuum is asked if it moves (it did not say it moved at the last
        # counted failure, nor since), and whether it said it is idle (then moving means cleaning started).
        self._ask_moving_in_backoff = False
        self._idle_in_backoff = False
        # The last download found no new upload of an idle vacuum: its shown map was kept.
        self._kept_idle_map = False
        # Since when a moving vacuum has answered it has not uploaded its map, in a row (None: it has not).
        self._not_uploaded_since: float | None = None
        # The last counted failure was the vacuum saying it has not uploaded its map while it was not asked
        # whether it moves (no map shown yet): once it says it moves, that answer was a moving one.
        self._not_uploaded_unasked = False
        # A download was tried since setup: with auto update off, a vacuum without a map is not tried again.
        self._tried = False
        # The map signal the shown map matches, a changed one being followed, and when it was last read.
        self._map_signal: Hashable | None = None
        self._new_map_signal: Hashable | None = None
        self._signal_downloads = 0
        self._signal_misses = 0
        self._last_signal_check: float | None = None

    @property
    def failed_downloads(self: Self) -> int:
        """Downloads that failed in a row (those counted towards the backoff)."""
        return self._failed_downloads

    @property
    def signal_misses(self: Self) -> int:
        return self._signal_misses

    @property
    def signal_ignored(self: Self) -> bool:
        """The map signal changed too often without the map changing; it is ignored until restart."""
        return self._signal_misses >= NOISY_SIGNAL_CHANGES

    def _since(self: Self, moment: float | None) -> timedelta | None:
        return None if moment is None else timedelta(seconds=self._clock() - moment)

    @property
    def forced(self: Self) -> bool:
        """"Force map update" was pressed and the next update downloads."""
        return self._forced

    def force(self: Self) -> None:
        """"Force map update": the next update downloads, whatever the backoff."""
        self._forced = True

    def login_retry_after(self: Self) -> float | None:
        """Remaining login wait for the coordinator, independent of download backoff."""
        if self._login_retry_at is None:
            return None
        remaining = self._login_retry_at - self._clock()
        return remaining if remaining > 0 else None

    def retry_after(self: Self) -> float | None:
        """Seconds until a download that keeps failing is tried again; None when the next update tries."""
        if self._last_download is None or self._login_retry_at is not None:
            return None
        stuck = self._since(self._not_uploaded_since)
        wait = NOT_UPLOADED_RETRY if stuck is not None and stuck >= NOT_UPLOADED_STUCK_AFTER else timedelta(0)
        if self._failed_downloads >= FAILURE_BACKOFF_AFTER:
            backoff = FAILURE_BACKOFF[min(self._failed_downloads - FAILURE_BACKOFF_AFTER, len(FAILURE_BACKOFF) - 1)]
            wait = max(wait, backoff)
        remaining = (wait - timedelta(seconds=self._clock() - self._last_download)).total_seconds()
        return remaining if remaining > 0 else None

    def decide_before_status(
        self: Self, *, has_map: bool, auto_update: bool, can_ask: bool = False
    ) -> UpdateDecision | None:
        """The decision that needs nothing from the vacuum; None when it depends on whether it moves.

        `can_ask`: the vacuum can be asked whether it moves (it was set up).
        """
        if self._forced:
            self._forced = False
            self._failed_downloads = 0
            return DOWNLOAD
        if self.login_retry_after() is not None:
            if auto_update and has_map:
                return None  # still observe the LAN while login waits
            return _skip("skipped_failure_backoff")
        if self.retry_after() is not None:
            if can_ask and auto_update and self._ask_moving_in_backoff:
                return None  # waiting, unless it started moving since (`decide`)
            return _skip("skipped_failure_backoff")
        if not has_map and (auto_update or not self._tried):
            # Without a map, auto update off still gets one try per setup; then only "Force map update".
            return DOWNLOAD
        if not auto_update:
            return _skip("skipped_auto_update_off")
        return None

    def start_signal_check(self: Self) -> bool:
        """Whether to read the idle vacuum's map signal now; True counts as the read."""
        if self._signal_downloads or self.signal_ignored:
            return False
        since = self._since(self._last_signal_check)
        if since is not None and since < MAP_SIGNAL_CHECK_INTERVAL:
            return False
        self._last_signal_check = self._clock()
        return True

    def map_signal_read(self: Self, signal: Hashable) -> bool:
        """Whether the signal read (not None) shows the map changed; a change is then followed."""
        if self._map_signal is None:
            # The first idle read after setup, which downloaded the map. Later downloads do not move it,
            # so an edit made while the vacuum moved is not missed: a changed signal is followed instead.
            self._map_signal = signal
            return False
        if signal == self._map_signal:
            return False
        self._new_map_signal = signal
        self._signal_downloads = UNCHANGED_MAP_DOWNLOADS
        return True

    def decide(self: Self, moving: bool | None, *, lan_reachable: bool | None, last_failed: bool) -> UpdateDecision:
        """The decision once the vacuum said whether it moves (None: it cannot tell).

        `last_failed`: the last download failed, so an idle vacuum is tried
        again after FAILED_MAP_RETRY_INTERVAL instead of the hourly check.
        """
        if self.login_retry_after() is not None:
            return _skip("skipped_failure_backoff")
        if self.retry_after() is not None:
            if moving and (self._idle_in_backoff or self._not_uploaded_unasked):
                # Idle when it failed or since, and moving now (cleaning started): its map changes now.
                # Or it said "not uploaded" before it was asked whether it moves: its upload is under way.
                self._failed_downloads = 0
                return DOWNLOAD
            if moving is False:
                self._idle_in_backoff = True
            else:
                # It cannot tell, or it was moving all along (it failed while not asked): the failures
                # happen while it moves, so the wait holds without asking again.
                self._ask_moving_in_backoff = False
            return _skip("skipped_failure_backoff")
        if moving:
            return DOWNLOAD
        # Once the login wait expires, even an idle or unchanged map is due.
        since = self._since(self._last_download) if self._login_retry_at is None else None
        if moving is None:
            if (
                self._unchanged_downloads < UNCHANGED_MAP_DOWNLOADS
                or since is None
                or since >= UNCHANGED_MAP_CHECK_INTERVAL
            ):
                return DOWNLOAD
            return _skip("skipped_unchanged_throttle")
        if self._signal_downloads:
            return DOWNLOAD  # a changed signal is followed until the map changes
        if lan_reachable is False:
            # Not moving because the vacuum did not answer on the LAN (Roborock), where it names its
            # current map: a download would fail. The LAN repair tells the user.
            return _skip("skipped_idle")
        if since is None:
            return DOWNLOAD
        retry_soon = last_failed and not self._kept_idle_map
        if since >= (FAILED_MAP_RETRY_INTERVAL if retry_soon else IDLE_MAP_CHECK_INTERVAL):
            return DOWNLOAD
        return _skip("skipped_idle")

    def login_wait(self: Self, seconds: float | None) -> None:
        """A pending login sets its own retry time without counting another failed download."""
        self.download_failed(counted=False)
        self._login_retry_at = None if seconds is None else self._clock() + seconds

    def download_started(self: Self) -> None:
        self._login_retry_at = None
        self._last_download = self._clock()
        self._tried = True

    def download_worked(self: Self, *, changed: bool) -> bool:
        """A download worked; `changed`: the map differs from the last one.

        Returns True when this made the map signal count as noisy (it is ignored from now on).
        """
        self._failed_downloads = 0
        self._kept_idle_map = False
        self._not_uploaded_since = None
        self._not_uploaded_unasked = False
        if changed:
            self._unchanged_downloads = 0
        else:
            self._unchanged_downloads += 1
        if not self._signal_downloads:
            return False
        if changed:
            self._signal_downloads = 0
            self._signal_misses = 0
            self._map_signal = self._new_map_signal
            return False
        self._signal_downloads -= 1
        if self._signal_downloads:
            return False
        self._map_signal = self._new_map_signal
        self._signal_misses += 1
        return self.signal_ignored

    def download_failed(
        self: Self, *, counted: bool = True, moving: bool | None = None, not_uploaded: bool = False
    ) -> None:
        """A download failed; `counted` towards the backoff unless the vacuum was off the LAN.

        `moving`: what the vacuum said this update (None when it was not asked or cannot tell).
        `not_uploaded`: the vacuum itself answered it has not uploaded its map (a Roborock's "retry").
        While it moves that is no failure: its upload is under way, and the next update asks again
        (NOT_UPLOADED_RETRY apart once the run has lasted NOT_UPLOADED_STUCK_AFTER).
        """
        self._kept_idle_map = False
        self._not_uploaded_unasked = counted and not_uploaded and moving is None
        if counted and not_uploaded and moving is True:
            if self._not_uploaded_since is None:
                self._not_uploaded_since = self._clock()
            self._failed_downloads = 0
            self._ask_moving_in_backoff = False
            self._idle_in_backoff = False
            self._signal_downloads = 0
            return
        self._not_uploaded_since = None
        if counted:
            self._failed_downloads += 1
            self._ask_moving_in_backoff = moving is not True
            self._idle_in_backoff = moving is False
        # The signal stays changed, so it is read and followed again a minute later.
        self._signal_downloads = 0

    def download_not_uploaded_idle(self: Self) -> None:
        """An idle vacuum named no new map to download (it has not uploaded one): the shown map stays.

        Not a failure: no backoff, and the next try is the hourly check. A changed map signal counts as
        followed, so it is not downloaded again every minute; the hourly check picks the upload up.
        """
        self._kept_idle_map = True
        self._not_uploaded_since = None
        if self._signal_downloads:
            self._signal_downloads = 0
            self._map_signal = self._new_map_signal
