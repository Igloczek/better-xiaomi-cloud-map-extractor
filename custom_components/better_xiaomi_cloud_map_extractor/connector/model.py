import base64
import enum
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import IntEnum
from typing import Self, Any

from vacuum_map_parser_base.config.color import ColorsPalette
from vacuum_map_parser_base.config.drawable import Drawable
from vacuum_map_parser_base.config.image_config import ImageConfig
from vacuum_map_parser_base.config.size import Sizes
from vacuum_map_parser_base.config.text import Text
from vacuum_map_parser_base.map_data import MapData

from .vacuums.base.model import UnsupportedCause, VacuumApi
from .utils.dict_operations import as_dict_of_dict
from .utils.list_operations import as_list_of_dict


class XiaomiCloudMapExtractorConnectorStatus(IntEnum):
    UNKNOWN = enum.auto()
    UNINITIALIZED = enum.auto()
    OK = enum.auto()
    FAILED_LOGIN = enum.auto()
    INVALID_CREDENTIALS = enum.auto()
    TWO_FACTOR_REQUIRED = enum.auto()
    DEVICE_NOT_FOUND = enum.auto()
    INVALID_TOKEN = enum.auto()
    FAILED_MAP_DOWNLOAD = enum.auto()
    FAILED_MAP_PARSING = enum.auto()
    MAP_SAVING_DISABLED = enum.auto()
    MAP_ENCRYPTED = enum.auto()
    # Xiaomi Cloud did not answer (an outage, a 5xx, a timeout); the last map is kept.
    CLOUD_UNAVAILABLE = enum.auto()
    # No release reads the configured map format: a placeholder is shown, the cloud is never asked.
    UNSUPPORTED_MODEL = enum.auto()


@dataclass(kw_only=True)
class XiaomiCloudMapExtractorConnectorConfiguration:
    # Secrets stay out of repr(): this object can reach debug logs.
    host: str = field(repr=False)
    token: str = field(repr=False)
    # None after a QR login or a YAML import without credentials: the session alone is used then.
    username: str | None = field(repr=False)
    password: str | None = field(repr=False)
    # None when the vacuum's region is not known yet (YAML import): every region is asked.
    server: str | None
    used_api: VacuumApi
    device_id: str
    # None in entries imported from YAML before the vacuum was looked up in the cloud.
    mac: str | None
    model: str
    image_config: ImageConfig
    colors: ColorsPalette
    drawables: list[Drawable]
    sizes: Sizes
    texts: list[Text]
    fit_to_explored: bool = False
    # Why the configured format is UNSUPPORTED (`unsupported_cause`); None for a readable format.
    unsupported_cause: UnsupportedCause | None = None


def _utc_iso(moment: datetime | None) -> str | None:
    """A time in diagnostics, as the health record writes them: UTC to the second."""
    if moment is None:
        return None
    return moment.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@dataclass
class XiaomiCloudMapExtractorData:
    """Equal to the previous update when the map and the status are the same.

    The coordinator skips updating the entities then, so an update that only ran again writes no
    new state (logbook, recorder). The timestamps of that update do not count.
    """
    map_data: MapData | None = field(default=None, compare=False)
    map_data_raw: bytes | None = None
    map_image: bytes | None = None
    two_factor_url: str | None = None
    last_update_timestamp: datetime | None = field(default=None, compare=False)
    last_successful_update_timestamp: datetime | None = field(default=None, compare=False)
    last_real_update_timestamp: datetime | None = None
    status: XiaomiCloudMapExtractorConnectorStatus = XiaomiCloudMapExtractorConnectorStatus.UNKNOWN
    additional_vacuum_data: dict[str, Any] | None = field(default=None, compare=False)
    # Whether the vacuum answered on the local network during this update; None when it was not asked.
    lan_reachable: bool | None = field(default=None, compare=False)
    # Whether the map itself needs the vacuum on the local network (`BaseXiaomiCloudVacuum.map_needs_lan`).
    map_needs_lan: bool = field(default=False, compare=False)
    # The last download failed because the vacuum named no map: it has not uploaded one (coordinator.py).
    map_not_uploaded: bool = field(default=False, compare=False)
    # This update asked for the map and the vacuum itself answered that it has not uploaded one (a
    # Roborock's "retry", not a missing answer), and the shown map was not kept: counted towards the
    # `map_not_uploaded` repair instead of `map_download_failing` (issues.py).
    map_not_uploaded_answer: bool = field(default=False, compare=False)
    # The map name lookup itself failed: no evidence that the vacuum uploads again, so the
    # `map_not_uploaded` repair and its count stay (issues.py).
    map_name_lookup_failed: bool = field(default=False, compare=False)
    # Whether this update tried to download the map. An update that showed the cached map (a docked
    # vacuum) repeats the last status without trying again, so it is no new failure (issues.py).
    map_requested: bool = field(default=False, compare=False)

    @property
    def map_waits_for_lan(self: Self) -> bool:
        """Whether the vacuum's silence on the local network explains a missing map: other maps come from the
        cloud whether or not it answers there."""
        return self.map_needs_lan and self.lan_reachable is False

    @property
    def shows_map(self: Self) -> bool:
        """Whether the vacuum's own map is shown: not the "NO MAP" or unsupported-model picture."""
        return (
            self.status is XiaomiCloudMapExtractorConnectorStatus.OK
            and self.map_data is not None
            and self.map_data.image is not None
            and not self.map_data.image.is_empty
        )

    def as_dict(self: Self) -> dict[str, Any]:
        map_data_dict = self.map_data and {
            "blocks": self.map_data.blocks,
            "charger": self.map_data.charger and self.map_data.charger.as_dict(),
            "goto": self.map_data.goto and self.map_data.goto.as_dict(),
            "goto_path": self.map_data.goto_path and self.map_data.goto_path.as_dict(),
            "image": self.map_data and self.map_data.image and self.map_data.image.as_dict(),
            "no_go_areas": as_list_of_dict(self.map_data.no_go_areas),
            "no_mopping_areas": as_list_of_dict(self.map_data.no_mopping_areas),
            "no_carpet_areas": as_list_of_dict(self.map_data.no_carpet_areas),
            "carpet_map": list(self.map_data.carpet_map or []),
            "obstacles": as_list_of_dict(self.map_data.obstacles),
            "ignored_obstacles": as_list_of_dict(self.map_data.ignored_obstacles),
            "obstacles_with_photo": as_list_of_dict(self.map_data.obstacles_with_photo),
            "ignored_obstacles_with_photo": as_list_of_dict(self.map_data.ignored_obstacles_with_photo),
            "path": self.map_data.path and self.map_data.path.as_dict(),
            "predicted_path": self.map_data.predicted_path and self.map_data.predicted_path.as_dict(),
            "mop_path": self.map_data.mop_path and self.map_data.mop_path.as_dict(),
            "rooms": as_dict_of_dict(self.map_data.rooms),
            "vacuum_position": self.map_data.vacuum_position and self.map_data.vacuum_position.as_dict(),
            "vacuum_room": self.map_data.vacuum_room,
            "vacuum_room_name": self.map_data.vacuum_room_name,
            "walls": as_list_of_dict(self.map_data.walls),
            "zones": as_list_of_dict(self.map_data.zones),
            "cleaned_rooms": list(self.map_data.cleaned_rooms or []),
            "map_name": self.map_data.map_name,
            "additional_parameters": self.map_data.additional_parameters,
            "calibration": self.map_data.calibration(),
            "additional_vacuum_data": self.additional_vacuum_data,
        }
        return {
            "map_data": map_data_dict,
            "map_data_raw": self.map_data_raw and base64.b64encode(self.map_data_raw).decode(),
            "map_image": self.map_image and base64.b64encode(self.map_image).decode(),
            "last_update_timestamp": _utc_iso(self.last_update_timestamp),
            "last_successful_update_timestamp": _utc_iso(self.last_successful_update_timestamp),
            "last_real_update_timestamp": _utc_iso(self.last_real_update_timestamp),
            "status": self.status,
        }
