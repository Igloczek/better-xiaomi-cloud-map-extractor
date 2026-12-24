"""The room a Dreame vacuum is in (#204).

vacuum-map-parser-dreame reads the rooms and the vacuum position but never says which room the vacuum
is in, so the "Vacuum room ID" and "Vacuum room name" sensors stayed unknown. The maps are built by
tests/dreame_map.py and read by the real parser.

The map used here is 20 x 10 pixels of 50 mm: Kitchen (room 1) on the left, a one pixel wall at x = 9,
Hall (room 2) from x = 10 to 13, and nothing mapped from x = 14.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.config_entries import RELOAD_AFTER_UPDATE_DELAY
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from vacuum_map_parser_base.config.color import ColorsPalette
from vacuum_map_parser_base.config.image_config import ImageConfig, TrimConfig
from vacuum_map_parser_base.config.size import Sizes
from vacuum_map_parser_base.map_data import MapData

from custom_components.better_xiaomi_cloud_map_extractor.connector.health import HealthRecorder
from custom_components.better_xiaomi_cloud_map_extractor.connector.utils.exceptions import FailedMapParseException
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.model import VacuumConfig
from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_dreame import DreameCloudVacuum
from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.client import (
    XiaomiCloudClient,
    XiaomiCloudDeviceInfo,
)
from custom_components.better_xiaomi_cloud_map_extractor.const import DOMAIN

from .const import TOKEN
from .dreame_map import PIXEL_SIZE, build_frame, plain_map, room_names, with_saved_map
from .fake_miio import lan_vacuum
from .harness import async_fire_time_changed
from .ijai_map import DEVICE_ID
from .vacuum_home import Vendor

WIDTH, HEIGHT = 20, 10
KITCHEN, HALL = 1, 2
NAMES = {KITCHEN: "Kitchen", HALL: "Hall"}
WALL_X = 9
HALL_END = 14
OUTSIDE, FLOOR, WALL = 0, 1, 2  # a live frame's pixel types, for pixels in no room
SAVED_WALL = 0x80
SAVED_CARPET = 0x40


def _pixels(kitchen: int, hall: int, wall: int) -> bytes:
    row = [kitchen] * WALL_X + [wall] + [hall] * (HALL_END - WALL_X - 1) + [OUTSIDE] * (WIDTH - HALL_END)
    return bytes(row * HEIGHT)


# A live frame holds the room id in the upper six bits; a saved map holds it in the lower six, under a
# carpet and a wall flag.
LIVE_PIXELS = _pixels(KITCHEN << 2 | FLOOR, HALL << 2 | FLOOR, WALL)
SAVED_PIXELS = _pixels(KITCHEN, HALL, SAVED_WALL | KITCHEN)


def at(x: int, y: int, *, left: int = 0, top: int = 0) -> tuple[int, int, int]:
    """The vacuum in the middle of pixel (x, y), in map coordinates."""
    return left + x * PIXEL_SIZE + PIXEL_SIZE // 2, top + y * PIXEL_SIZE + PIXEL_SIZE // 2, 90


def live_frame(position: tuple[int, int, int], *, names: dict[int, str] | None = None, **frame: Any) -> bytes:
    additional_data = {"ris": 1, "seg_inf": room_names(NAMES if names is None else names), **frame.pop("additional_data", {})}
    return build_frame(
        width=WIDTH, height=HEIGHT, vacuum_position=position,
        **{"pixels": LIVE_PIXELS, **frame}, additional_data=additional_data,
    )


def saved_map_frame(
    position: tuple[int, int, int], *, left: int = 0, top: int = 0, pixels: bytes = SAVED_PIXELS
) -> bytes:
    """A frame of a clean: the vacuum on a small live grid, over the saved map with its own origin."""
    saved = build_frame(
        width=WIDTH, height=HEIGHT, left=left, top=top, pixels=pixels,
        additional_data={"seg_inf": room_names(NAMES)},
    )
    return build_frame(width=3, height=2, vacuum_position=position, additional_data=with_saved_map(saved))


def dreame(image_config: ImageConfig | None = None) -> DreameCloudVacuum:
    model = "dreame.vacuum.p2008"
    device_info = XiaomiCloudDeviceInfo(
        device_id=DEVICE_ID, name="Vacuum", model=model, token=TOKEN, spec_type="", local_ip="192.0.2.10",
        mac="aa:bb:cc:dd:ee:01", server="de", home_id=1, user_id=1,
    )
    return DreameCloudVacuum(VacuumConfig(
        client=MagicMock(spec=XiaomiCloudClient), device_info=device_info, server="de", device_id=DEVICE_ID,
        host="192.0.2.10", token=TOKEN, model=model, palette=ColorsPalette(), drawables=[],
        image_config=image_config or ImageConfig(), sizes=Sizes({}), texts=[],
    ))


def read(frame: bytes, image_config: ImageConfig | None = None) -> MapData:
    return dreame(image_config).decode_and_parse(plain_map(frame))


def room(map_data: MapData) -> tuple[int | None, str | None]:
    return map_data.vacuum_room, map_data.vacuum_room_name


IN_KITCHEN = (KITCHEN, "Kitchen")
IN_HALL = (HALL, "Hall")
NO_ROOM = (None, None)


@pytest.mark.parametrize("frame", [live_frame, saved_map_frame], ids=["live", "saved map"])
@pytest.mark.parametrize(
    ("x", "y", "expected"),
    [(0, 0, IN_KITCHEN), (4, 5, IN_KITCHEN), (10, 0, IN_HALL), (13, 9, IN_HALL)],
)
def test_the_room_under_the_vacuum(frame, x: int, y: int, expected: tuple[int, str]) -> None:
    assert room(read(frame(at(x, y)))) == expected


@pytest.mark.parametrize("frame", [live_frame, saved_map_frame], ids=["live", "saved map"])
@pytest.mark.parametrize(("left", "top"), [(-600, -250), (1000, 2000)])
def test_the_map_does_not_start_at_the_origin(frame, left: int, top: int) -> None:
    for x, y, expected in ((4, 5, IN_KITCHEN), (12, 9, IN_HALL)):
        assert room(read(frame(at(x, y, left=left, top=top), left=left, top=top))) == expected


@pytest.mark.parametrize("frame", [live_frame, saved_map_frame], ids=["live", "saved map"])
@pytest.mark.parametrize(("position", "rooms_at", "expected"), [
    ((25, 25), {(3, 1): KITCHEN}, IN_KITCHEN),  # 158 mm away, though 3 pixels across and 1 up
    ((99, 25), {(0, 0): KITCHEN, (2, 0): HALL}, IN_HALL),  # 74 mm and 26 mm away, both one pixel off
    ((51, 25), {(0, 0): KITCHEN, (2, 0): HALL}, IN_KITCHEN),
    ((49, 25), {(4, 0): HALL}, NO_ROOM),  # 176 mm away
    ((51, 25), {(4, 0): HALL}, IN_HALL),  # 174 mm away
    ((49, 25), {(0, 0): KITCHEN, (1, 0): HALL}, IN_KITCHEN),  # the pixel under it wins
])
def test_the_nearest_room_is_measured_from_the_vacuum(
    frame, position: tuple[int, int], rooms_at: dict[tuple[int, int], int], expected: tuple[int | None, str | None],
) -> None:
    """In millimetres from where it stands, not in whole pixels."""
    pixels = bytearray(WIDTH * HEIGHT)
    for (x, y), room_id in rooms_at.items():
        pixels[y * WIDTH + x] = room_id << 2 if frame is live_frame else room_id

    assert room(read(frame((*position, 0), pixels=bytes(pixels)))) == expected


@pytest.mark.parametrize("frame", [live_frame, saved_map_frame], ids=["live", "saved map"])
@pytest.mark.parametrize("axis", ["x", "y"])
def test_two_rooms_meet_at_the_edge_of_a_pixel(frame, axis: str) -> None:
    """To the millimetre, on a map that starts below zero: neither rounding nor truncating to zero."""
    shift = 2 if frame is live_frame else 0
    kitchen, hall = KITCHEN << shift, HALL << shift
    if axis == "x":
        pixels = bytes(([kitchen] * 10 + [hall] * 10) * HEIGHT)
        edge = 10 * PIXEL_SIZE - 600
    else:
        pixels = bytes([kitchen] * WIDTH * 5 + [hall] * WIDTH * 5)
        edge = 5 * PIXEL_SIZE - 600

    for offset, expected in ((-49, IN_KITCHEN), (-1, IN_KITCHEN), (1, IN_HALL), (49, IN_HALL)):
        position = (edge + offset, -475, 0) if axis == "x" else (-475, edge + offset, 0)
        assert room(read(frame(position, left=-600, top=-600, pixels=pixels))) == expected, offset


def test_a_carpet_does_not_change_the_room() -> None:
    """The saved map flags carpet pixels, in a room or not."""
    row = [KITCHEN] * 3 + [SAVED_CARPET | KITCHEN] * 3 + [KITCHEN] * 3 + [OUTSIDE] * 5 + [SAVED_CARPET] * 6
    frames = [saved_map_frame(at(x, 5), pixels=bytes(row * HEIGHT)) for x in (0, 4, 8, 17)]

    assert [room(read(frame)) for frame in frames] == [IN_KITCHEN, IN_KITCHEN, IN_KITCHEN, NO_ROOM]


def test_a_room_that_is_all_carpet_reads_like_in_the_rooms_list() -> None:
    row = [KITCHEN] * 10 + [SAVED_CARPET | HALL] * 10
    map_data = read(saved_map_frame(at(15, 5), pixels=bytes(row * HEIGHT)))

    assert set(map_data.rooms) == {KITCHEN, SAVED_CARPET | HALL}
    assert room(map_data) == (SAVED_CARPET | HALL, map_data.rooms[SAVED_CARPET | HALL].name)


def test_a_saved_map_the_parser_does_not_use_does_not_count() -> None:
    saved = build_frame(width=WIDTH, height=HEIGHT, pixels=bytes([HALL] * WIDTH * HEIGHT))

    assert room(read(live_frame(at(4, 5), additional_data={**with_saved_map(saved), "ris": 1}))) == IN_KITCHEN


def test_the_ids_above_the_rooms_are_no_room() -> None:
    row = [KITCHEN << 2] * 5 + [62 << 2] * 8 + [63 << 2] * 7

    for x, expected in ((10, NO_ROOM), (17, NO_ROOM), (5, IN_KITCHEN)):
        assert room(read(live_frame(at(x, 5), pixels=bytes(row * HEIGHT)))) == expected


def test_a_saved_map_sent_on_its_own_names_no_room() -> None:
    """Without the live map's fields it is in the saved map's format, which the parser reads as a live
    frame: its rooms are wrong, so no room is better than a wrong one."""
    alone = build_frame(
        width=WIDTH, height=HEIGHT, vacuum_position=at(4, 5), pixels=bytes([4] * WIDTH * HEIGHT),
        additional_data={"seg_inf": room_names({1: "Kitchen", 4: "Bath"})},
    )
    map_data = read(alone)

    assert set(map_data.rooms) == {KITCHEN}
    assert room(map_data) == NO_ROOM


@pytest.mark.parametrize("key", ["fsm", "rpur", "iscleanlog"])
def test_a_live_frame_without_the_saved_map_status(key: str) -> None:
    frame = build_frame(
        width=WIDTH, height=HEIGHT, vacuum_position=at(4, 5), pixels=LIVE_PIXELS,
        additional_data={key: 1, "seg_inf": room_names(NAMES)},
    )

    assert room(read(frame)) == IN_KITCHEN


@pytest.mark.parametrize("frame", [live_frame, saved_map_frame], ids=["live", "saved map"])
def test_an_origin_between_two_pixels_is_rounded_like_the_drawn_map(frame) -> None:
    """From -1010 mm the parser draws the first pixel at -1000 mm, so the hall, 10 pixels on, at -500 mm."""
    pixels = bytes(([KITCHEN << 2] * 10 + [HALL << 2] * 10) * HEIGHT)
    if frame is saved_map_frame:
        pixels = bytes(([KITCHEN] * 10 + [HALL] * 10) * HEIGHT)

    for x, expected in ((-501, IN_KITCHEN), (-499, IN_HALL)):
        assert room(read(frame((x, -900, 0), left=-1010, top=-1010, pixels=pixels))) == expected


def test_a_room_above_another() -> None:
    """The y axis: the first rows of the map are the lowest coordinates."""
    pixels = bytes([KITCHEN << 2] * WIDTH * 5 + [HALL << 2] * WIDTH * 5)

    assert room(read(live_frame(at(4, 1), pixels=pixels))) == IN_KITCHEN
    assert room(read(live_frame(at(4, 8), pixels=pixels))) == IN_HALL


@pytest.mark.parametrize("frame", [live_frame, saved_map_frame], ids=["live", "saved map"])
def test_a_vacuum_over_a_pixel_of_no_room_is_in_the_room_it_touches(frame) -> None:
    """Its centre can be over a wall or an unmapped pixel, in a doorway or on the dock."""
    x, y, a = at(WALL_X, 5)

    assert room(read(frame((x, y, a)))) in (IN_KITCHEN, IN_HALL)
    assert room(read(frame(at(HALL_END + 2, 5)))) == IN_HALL


@pytest.mark.parametrize("frame", [live_frame, saved_map_frame], ids=["live", "saved map"])
@pytest.mark.parametrize("position", [
    at(HALL_END + 3, 5),  # on the map, further from the hall than the vacuum reaches
    at(-20, 5), at(4, -20), at(WIDTH + 20, 5), at(4, HEIGHT + 20),
    (32767, 32767, 32767),  # a position the vacuum does not know
    (*at(4, 5)[:2], 32767),
])
def test_a_vacuum_outside_every_room_is_in_none(frame, position: tuple[int, int, int]) -> None:
    assert room(read(frame(position))) == NO_ROOM


def test_a_frame_without_the_vacuum_names_no_room() -> None:
    assert room(read(live_frame(at(4, 5), additional_data={"nr": 1}))) == NO_ROOM


def test_a_map_without_rooms_names_none() -> None:
    assert room(read(live_frame(at(4, 5), pixels=bytes([FLOOR] * WIDTH * HEIGHT)))) == NO_ROOM
    assert room(read(build_frame(width=0, height=0))) == NO_ROOM


def test_an_unreadable_saved_map_leaves_the_rooms_of_the_frame() -> None:
    p_frame = bytearray(build_frame())
    p_frame[4] = 80

    assert room(read(live_frame(at(12, 5), additional_data=with_saved_map(bytes(p_frame))))) == IN_HALL


def test_a_room_without_a_name_reads_like_in_the_rooms_list() -> None:
    map_data = read(live_frame(at(12, 5), names={KITCHEN: "Kitchen"}))

    assert room(map_data) == (HALL, map_data.rooms[HALL].name) == (HALL, "2")


@pytest.mark.parametrize("frame", [live_frame, saved_map_frame], ids=["live", "saved map"])
@pytest.mark.parametrize("image_config", [
    ImageConfig(rotate=90), ImageConfig(rotate=45), ImageConfig(scale=3),
    ImageConfig(trim=TrimConfig(left=20, right=10, top=30, bottom=20)),
], ids=["rotated", "tilted", "scaled", "trimmed"])
def test_how_the_map_is_drawn_does_not_move_the_vacuum(frame, image_config: ImageConfig) -> None:
    assert room(read(frame(at(5, 5)), image_config)) == IN_KITCHEN
    assert room(read(frame(at(12, 5)), image_config)) == IN_HALL


def test_a_room_trimmed_off_the_map_is_not_named() -> None:
    """The rooms list does not have it, and the vacuum is not in the room next to it."""
    trimmed = ImageConfig(trim=TrimConfig(left=50, right=0, top=0, bottom=0))

    map_data = read(live_frame(at(8, 5)), trimmed)

    assert set(map_data.rooms) == {HALL}
    assert room(map_data) == NO_ROOM


SAVED_MAP_ALONE = {
    "width": WIDTH, "height": HEIGHT, "vacuum_position": at(4, 5), "additional_data": {"seg_inf": room_names(NAMES)},
}
HALL_ONLY = ImageConfig(trim=TrimConfig(left=50))


@pytest.mark.parametrize(("frame", "image_config", "lookup"), [
    (live_frame(at(4, 5)), None, "found"),
    (saved_map_frame(at(12, 5)), None, "found"),
    (live_frame(at(HALL_END + 2, 5)), None, "found_nearby"),
    (saved_map_frame(at(WALL_X, 5)), None, "found_nearby"),
    (live_frame(at(HALL_END + 3, 5)), None, "no_room_nearby"),
    (saved_map_frame(at(-20, 5)), None, "no_room_nearby"),
    (live_frame(at(4, 5), additional_data={"nr": 1}), None, "position_unknown"),
    (saved_map_frame((32767, 100, 0)), None, "position_unknown"),
    (saved_map_frame((100, 100, 32767)), None, "position_unknown"),
    (live_frame(at(8, 5)), HALL_ONLY, "room_not_listed"),
    (live_frame(at(4, 5), pixels=bytes(WIDTH * HEIGHT), additional_data={"nr": 1}), None, "no_rooms"),
    # Read as a live frame, the ids 1 to 3 of a saved map are no rooms, and the ids from 4 are wrong ones.
    (build_frame(**SAVED_MAP_ALONE, pixels=bytes([3] * WIDTH * HEIGHT)), None, "saved_map_format"),
    (build_frame(**SAVED_MAP_ALONE, pixels=bytes([4] * WIDTH * HEIGHT)), None, "saved_map_format"),
])
def test_diagnostics_say_how_the_room_was_looked_up(
    frame: bytes, image_config: ImageConfig | None, lookup: str,
) -> None:
    vacuum = dreame(image_config)

    map_data = vacuum.decode_and_parse(plain_map(frame))

    assert vacuum._parse_health_detail()["vacuum_room_lookup"] == lookup
    assert (room(map_data) != NO_ROOM) is (lookup in ("found", "found_nearby"))


async def test_a_frame_cut_short_is_still_an_empty_image() -> None:
    """The parser reads it as a map without an image; looking for the room must not hide that."""
    vacuum = dreame()
    vacuum._health = health = HealthRecorder()

    with (
        patch.object(vacuum, "get_map_name", AsyncMock(return_value="0")),
        patch.object(vacuum, "get_raw_map_data", AsyncMock(return_value=plain_map(live_frame(at(4, 5))[:100]))),
        pytest.raises(FailedMapParseException),
    ):
        await vacuum.get_map()

    map_parse = health.as_dict()["stages"]["map_parse"]
    assert (map_parse["status"], map_parse["reason"]) == ("failed", "empty_image")


async def test_the_sensors_follow_the_vacuum_during_a_clean(hass: HomeAssistant, setup_vacuum, freezer) -> None:
    """#204: position and rooms were right, the room sensors unknown."""
    route = [at(4, 5), at(12, 5), at(5, 2), at(HALL_END + 4, 5)]
    vacuum = setup_vacuum(Vendor(
        "dreame.vacuum.p2008", "DREAME", {(2, 1): 6}, {(2, 1): 1},
        lambda version: plain_map(saved_map_frame(route[version])),
    ))
    await vacuum.setup()
    registry = er.async_get(hass)
    sensors = [
        registry.async_get_entity_id("sensor", DOMAIN, f"{DEVICE_ID}_sensor_{key}")
        for key in ("vacuum_room_id", "vacuum_room_name")
    ]
    for sensor in sensors:
        registry.async_update_entity(sensor, disabled_by=None)  # disabled by default
    with lan_vacuum(vacuum.home.lan):
        freezer.tick(RELOAD_AFTER_UPDATE_DELAY + 1)  # Home Assistant reloads the entry by itself
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    def map_parse() -> dict[str, Any]:
        return vacuum.entry.runtime_data.coordinator.connector.health.as_dict()["stages"]["map_parse"]

    def states() -> list[str]:
        return [hass.states.get(sensor).state for sensor in sensors]

    vacuum.home.start_cleaning()
    seen, lookups = [states()], [map_parse()["detail"]["vacuum_room_lookup"]]
    while vacuum.home.map_version < len(route) - 1:
        vacuum.home.map_version += 1
        await vacuum.cycles(freezer)
        seen.append(states())
        lookups.append(map_parse()["detail"]["vacuum_room_lookup"])

    assert seen == [["1", "Kitchen"], ["2", "Hall"], ["1", "Kitchen"], ["unknown", "unknown"]]
    assert lookups == ["found", "found", "found", "no_room_nearby"]

    await vacuum.cycles(freezer)  # the same map again: the detail still describes the shown one

    assert map_parse()["counts"]["skipped"] == 1
    assert map_parse()["detail"]["vacuum_room_lookup"] == "no_room_nearby"
