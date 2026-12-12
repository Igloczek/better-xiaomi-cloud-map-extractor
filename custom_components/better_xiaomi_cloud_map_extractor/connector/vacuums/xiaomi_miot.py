"""What the MIoT properties of Xiaomi-format vacuums say about the map, and fixes to the map payload.

Which property holds the status, the current map and the live position differs between model
families. The layouts below come from each model's spec on miot-spec.org (recorded in
`tests/fixtures/xiaomi/miot_spec.json`, which the tests check them against):

- `map-obj-name` names the current map's cloud object (`"<uid>/<did>/<map>"`, plain or in JSON);
  `current-map-id` (`cur-map-id` on older models) is its number.
- `trajectory-obj-name` names a second cloud object holding the path of the current clean, and
  `vacuum-position` is `{"position": [x, y, yaw in mrad]}` (upstream PR #781). The cloud map object
  itself has neither (upstream #720).
- `map_signal` are the properties a map edit in the Xiaomi Home app changes, read while the vacuum is
  idle instead of downloading the map: the current map (`map-obj-name`, `current-map-id`,
  `map-management`), the rooms (`room-information`, `room-info` on the S20+) and the no-go zones and
  walls (`restricted-sweep-areas`, `restricted-walls`, which the app writes).
"""

from __future__ import annotations

import base64
import contextlib
import json
import logging
import re
import struct
import zlib
from dataclasses import dataclass
from typing import Any

from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad
from vacuum_map_parser_xiaomi.status_mapping import get_status_mapping

_LOGGER = logging.getLogger(__name__)

Property = tuple[int, int]


@dataclass(frozen=True)
class XiaomiMiotLayout:
    status: Property
    # Statuses during which the robot stands still, so the map does not change.
    idle_at: tuple[int, ...]
    # Statuses at the dock, where the trajectory property still names the previous clean's path.
    docked_at: tuple[int, ...] = ()
    map_obj_name: Property | None = None
    current_map_id: Property | None = None
    trajectory_obj_name: Property | None = None
    vacuum_position: Property | None = None
    map_signal: tuple[Property, ...] = ()


# b106, b112, c101-c104, e101gl: `cur-map-id` (10/2) is a number; no live position. Their spec has no
# room or no-go zone property, so the map signal is the current map only.
_LEGACY = XiaomiMiotLayout(
    status=(2, 1), idle_at=(0, 1, 2, 4, 8, 10), current_map_id=(10, 2), map_signal=((10, 2),),
)
# S20+: map service 7; 1 Idle, 2 Charging, 3 BreakCharging, 5 Paused, 8 Charged, 10 Updating.
_B108GL = XiaomiMiotLayout(
    status=(2, 1), idle_at=(1, 2, 3, 5, 8, 10), docked_at=(2, 8),
    map_obj_name=(7, 1), trajectory_obj_name=(7, 2), vacuum_position=(7, 4),
    map_signal=((7, 1), (6, 10), (2, 11), (2, 12)),
)
# Map service 9; the status is only 1 Idle, 2 Busy, 3 Delay.
_SERVICE_9 = XiaomiMiotLayout(
    status=(2, 2), idle_at=(1, 3),
    map_obj_name=(9, 1), current_map_id=(9, 6), trajectory_obj_name=(9, 2), vacuum_position=(9, 4),
    map_signal=((9, 1), (9, 6), (9, 5), (2, 16), (2, 13), (2, 14)),
)
# Map service 10, 2/1 is the firmware version; 1 Idle, 2 Charging, 3 BreakCharging, 5 Paused,
# 9 Charged, 11 Updating.
_SERVICE_10 = XiaomiMiotLayout(
    status=(2, 2), idle_at=(1, 2, 3, 5, 9, 11), docked_at=(2, 9),
    map_obj_name=(10, 1), current_map_id=(10, 6), trajectory_obj_name=(10, 2), vacuum_position=(10, 4),
    map_signal=((10, 1), (10, 6), (10, 5), (2, 16), (2, 13), (2, 14)),
)
# Models whose spec has no map property; their own status values.
_B108 = XiaomiMiotLayout(status=(2, 1), idle_at=(1,), map_signal=((2, 17), (2, 19)))
_C108 = XiaomiMiotLayout(status=(2, 1), idle_at=(1, 3, 5, 7), docked_at=(5, 7))
_C102CN = XiaomiMiotLayout(status=(2, 1), idle_at=(2, 3, 6, 13, 14), docked_at=(6, 13))

_LAYOUTS: dict[XiaomiMiotLayout, tuple[str, ...]] = {
    _LEGACY: ("b106bk", "b106eu", "b106tr", "b112", "b112bk", "b112gl", "b112tr", "c101", "c101eu", "c102",
              "c103", "c104", "d106gl", "e101gl"),
    _B108GL: ("b108gl",),
    _SERVICE_9: ("b108gp", "ov32gl", "ov43gl", "ov51", "ov81"),
    _SERVICE_10: ("c107", "d101", "d102cn", "d102ev", "d102gl", "d105", "d109gl", "d110cn", "e101gb", "ov21cn",
                  "ov21gl", "ov31cn", "ov31gl", "ov42cn", "ov42gl", "ov43gb", "ov51gl", "ov71gl", "ov81cn",
                  "ov81gl", "pv11cn", "pv11gl", "pv21cn", "pv21gl", "pv31cn", "pv32cn", "pv32gl", "pv51gl",
                  "pv81gl", "qv12cn", "qv12gl", "qv41cn", "qv41gl", "qv42gl", "qv71gl"),
    _B108: ("b108",),
    _C108: ("c108",),
    _C102CN: ("c102cn", "c102gl", "d103cn", "d110ch"),
}
_BY_MODEL = {f"xiaomi.vacuum.{suffix}": layout for layout, suffixes in _LAYOUTS.items() for suffix in suffixes}


def layout_for(model: str) -> XiaomiMiotLayout:
    if model in _BY_MODEL:
        return _BY_MODEL[model]
    # A model the spec list does not know reads what v3.0.0-alpha-24 read.
    status = get_status_mapping(model)
    return XiaomiMiotLayout(status=(status.siid, status.piid), idle_at=tuple(status.idle_at), map_obj_name=(10, 1))


def as_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def object_name(value: Any) -> str | None:
    """The last part of an object name property: a number, `{"obj_name": "a/b/c"}` or `"a/b/c"`."""
    if as_int(value) is not None:
        return str(value)
    path = object_path(value)
    if path is not None:
        return path.split("/")[-1]
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return None
        return str(parsed) if as_int(parsed) is not None else None
    return None


def object_path(value: Any) -> str | None:
    """The whole object name (`"<uid>/<did>/<name>"`) when the property carries a path.

    The uid is the one the vacuum stores its objects under, which may not be the account's
    (upstream #762).
    """
    if not isinstance(value, str):
        return None
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        parsed = value
    if isinstance(parsed, dict):
        parsed = parsed.get("obj_name")
    if not isinstance(parsed, str) or "/" not in parsed or not parsed.split("/")[-1]:
        return None
    return parsed


_LONG_NUMBER = re.compile(r"\d{6,}")
_HEX_TOKEN = re.compile(r"[0-9a-fA-F]{16,}")


def describe_object_name(value: Any, account_uid: str, did: str) -> str:
    """The redacted shape of an object name property, for the debug log (#80).

    Says what kind of value it is and, for a path, its last segment; uids, dids, numbers long enough
    to be one, URLs and free text never appear.
    """
    if value is None:
        return "nothing"
    if as_int(value) is not None:
        return f"the number {_redact(str(value))}"
    if not isinstance(value, str):
        return type(value).__name__
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        parsed = value
    if isinstance(parsed, dict):
        keys = ", ".join(f'"{_redact(str(k))[:20]}"' for k in list(parsed)[:6])
        inner = parsed.get("obj_name")
        shape = f"JSON with keys {keys}"
        return f"{shape}, obj_name {_describe_text(inner, account_uid, did)}" if inner is not None else shape
    if as_int(parsed) is not None:
        return f"the number {_redact(str(parsed))} as text"
    return _describe_text(parsed, account_uid, did)


def _describe_text(value: Any, account_uid: str, did: str) -> str:
    if not isinstance(value, str):
        return type(value).__name__
    if "://" in value:
        return "a URL"
    if "/" not in value:
        return f"text of {len(value)} characters"
    *head, name = value.split("/")
    known = {account_uid: "<account uid>", did: "<did>"}
    parts = [known.get(p, "<other did>" if i == len(head) - 1 else "<other uid>") for i, p in enumerate(head)]
    return f"the path {'/'.join([*parts, _redact(name)[:40] or '(no name)'])}"


def _redact(text: str) -> str:
    text = _HEX_TOKEN.sub(lambda m: f"<{len(m.group())} hex>", text)
    return _LONG_NUMBER.sub(lambda m: f"<{len(m.group())} digits>", text)


def describe_map_paths(payload: dict[str, Any]) -> str:
    """The redacted shape of a map object's own path, for the debug log (#80).

    On the service-10 models the live map object carries the path of the current clean
    (`"paths": {"points": [{"x", "y", "type", "sweep_mop_mode", ...}]}`, upstream #704). Says which
    keys and how many points of which kind it has; a coordinate or other value never appears.
    """
    if "paths" not in payload:
        return f"no \"paths\" (map keys {_keys(payload, 20)})"
    paths = payload["paths"]
    if isinstance(paths, dict):
        shape = f"\"paths\" with keys {_keys(paths, 6)}"
        return f"{shape}; points: {_describe_value(paths['points'])}" if "points" in paths else shape
    return f"\"paths\": {_describe_value(paths)}"


def _keys(value: dict[str, Any], limit: int) -> str:
    keys = ", ".join(f'"{_redact(str(k))[:20]}"' for k in list(value)[:limit])
    return f"{keys}, ..." if len(value) > limit else keys or "none"


def _describe_value(value: Any) -> str:
    if isinstance(value, list):
        if not value:
            return "an empty list"
        return f"a list of {len(value)} {_describe_item(value[0])}"
    if isinstance(value, str):
        return describe_text_shape(value)
    return type(value).__name__


_NUMBER_RUN = re.compile(r"-?\d+(?:\.\d+)?")
_LETTER_RUN = re.compile(r"[A-Za-z]+")
_SHAPE_LENGTH = 60


def describe_text_shape(text: str) -> str:
    """The shape of a text value without any value in it, for the debug log (#80).

    JSON is described like the parsed value. Otherwise its skeleton (`text_skeleton`; left out for
    base64, where it says nothing), then whether it decodes as base64 and that as zlib.
    """
    facts = text_facts(text)
    if facts["json"]:
        return (f'JSON text of {len(text)} characters holding {_describe_value(json.loads(text))}: '
                f'"{facts["shape"]}"')
    head = f"text of {len(text)} characters"
    if "shape" in facts:
        head = f'{head}: "{facts["shape"]}"'
    if facts["base64_bytes"] is None:
        return f"{head}, not base64"
    zlib_part = "not zlib" if facts["zlib_bytes"] is None else f"zlib of {facts['zlib_bytes']} bytes"
    return f"{head}, base64 of {facts['base64_bytes']} bytes, {zlib_part}"


def text_facts(text: str) -> dict[str, Any]:
    """Primitive, value-free facts about a text value for the health record (#80).

    `json` whether it parses as a JSON list or object; `base64_bytes` and `zlib_bytes` the decoded
    sizes (None when it is not base64 or not zlib); `shape` the skeleton, except for base64 that
    inflates as zlib (plain letters and digits also pass as base64, so that alone proves nothing).
    """
    is_json = False
    with contextlib.suppress(ValueError):
        is_json = isinstance(json.loads(text), list | dict)
    raw = None if is_json else _base64(text)
    inflated = _inflate(raw) if raw is not None else None
    facts: dict[str, Any] = {
        "value_type": "text",
        "length": len(text),
        "json": is_json,
        "base64_bytes": len(raw) if raw is not None else None,
        "zlib_bytes": len(inflated) if inflated is not None else None,
    }
    if inflated is None:
        facts["shape"] = text_skeleton(text)
    return facts


# Punctuation and spaces stay in a skeleton; any other character becomes `?`.
_OTHER_RUN = re.compile("[^9a" + re.escape(" !\"#$%&'()*+,-./:;<=>@[\\]^_`{|}~") + "]+")


def text_skeleton(text: str) -> str:
    """Text with every number as `9`, every run of ASCII letters as `a` and any other run of
    characters (non-ASCII letters, control characters) as `?`: separators only, never a value."""
    skeleton = _OTHER_RUN.sub("?", _LETTER_RUN.sub("a", _NUMBER_RUN.sub("9", text)))
    return skeleton if len(skeleton) <= _SHAPE_LENGTH else f"{skeleton[:_SHAPE_LENGTH]}..."


def _base64(text: str) -> bytes | None:
    """The bytes of base64 text (standard or URL-safe alphabet, padding optional)."""
    compact = text.strip()
    if not compact or not re.fullmatch(r"[A-Za-z0-9+/_-]+=*", compact):
        return None
    padded = compact.rstrip("=") + "=" * (-len(compact.rstrip("=")) % 4)
    try:
        return base64.b64decode(padded.replace("-", "+").replace("_", "/"), validate=True)
    except ValueError:
        return None


def text_path_points(text: str) -> tuple[list[dict[str, Any]], str] | None:
    """The points of a map's `paths.points` given as text (#80), and the form it was read in.

    Only forms other Xiaomi objects use: JSON of point objects or `[x, y]` pairs, or base64 of the
    zlib `<u8 marker, i32 x, i32 y>` records a trajectory object holds. None for anything else
    (empty text is the caller's).
    """
    with contextlib.suppress(ValueError):
        parsed = json.loads(text)
        if isinstance(parsed, list) and parsed:
            if all(isinstance(p, dict) and _is_number(p.get("x")) and _is_number(p.get("y")) for p in parsed):
                return parsed, "json_objects"
            if pairs := _number_pairs(parsed):
                return pairs, "json_pairs"
        return None
    raw = _base64(text)
    inflated = _inflate(raw) if raw is not None else None
    if inflated is None:
        return None
    points = decode_trajectory(inflated)
    return (points, "base64_zlib_records") if points else None


@dataclass(frozen=True)
class MapPath:
    """What a map object's own `paths` held (#80), for drawing and the `map_path` health stage.

    `points` is the list the parser draws (None when nothing could be read); `format` an open set
    of values (`list`, `pairs`, `empty`, `json_objects`, `json_pairs`, `base64_zlib_records`): a later model's format
    adds a value. `facts` describe an unreadable value without any value in it.
    """

    points: list[dict[str, Any]] | None
    format: str | None = None
    facts: dict[str, Any] | None = None


def read_map_path(paths: Any) -> MapPath:
    """The points of a map's `paths` (a dict with `points`, or the value itself).

    A list with at least one object with numeric `x` and `y` is left to the parser, which skips
    items that are not objects and reads a missing coordinate as 0; a list of `[x, y]` number
    pairs is read as points. Every
    empty form (None, blank text, JSON `[]`, `{}` or `null`, an empty list, a dict with nothing but
    `pose_id`) is an empty path, not a failure. A dict with other keys but no `points` is unknown.
    """
    if isinstance(paths, dict) and "points" not in paths:
        others = [k for k in paths if k != "pose_id"]
        if others:
            return MapPath(None, facts={"value_type": "dict", "keys": _keys(paths, 6)})
        return MapPath([], "empty")
    source = paths.get("points") if isinstance(paths, dict) else paths
    if isinstance(source, str):
        with contextlib.suppress(ValueError):
            if json.loads(source) in ([], {}, None):
                return MapPath([], "empty")
        if not source.strip():
            return MapPath([], "empty")
        read = text_path_points(source)
        if read is not None:
            return MapPath(read[0], read[1])
        return MapPath(None, facts=text_facts(source))
    if isinstance(source, list):
        objects = [p for p in source if isinstance(p, dict)]
        if not source or any(_is_number(p.get("x")) and _is_number(p.get("y")) for p in objects):
            return MapPath(objects, "list")
        if pairs := _number_pairs(source):
            return MapPath(pairs, "pairs")
        facts: dict[str, Any] = {
            "value_type": "list",
            "length": len(source),
            "item_types": ",".join(sorted({type(p).__name__ for p in source})),
        }
        if objects:
            facts["keys"] = _keys(objects[0], 6)
        return MapPath(None, facts=facts)
    if source is None:
        return MapPath([], "empty")
    return MapPath(None, facts={"value_type": type(source).__name__})


def _number_pairs(items: list[Any]) -> list[dict[str, Any]] | None:
    """`[[x, y, ...], ...]` as points, or None unless every item is such a list."""
    if all(isinstance(p, list) and len(p) >= 2 and _is_number(p[0]) and _is_number(p[1]) for p in items):
        return [{"x": p[0], "y": p[1]} for p in items]
    return None


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _describe_item(item: Any) -> str:
    if isinstance(item, dict):
        return f"objects with keys {_keys(item, 6)}"
    if isinstance(item, list):
        kinds = {"numbers" if isinstance(v, int | float) and not isinstance(v, bool) else type(v).__name__
                 for v in item}
        return f"lists of {len(item)} {'/'.join(sorted(kinds)) or 'items'}"
    if isinstance(item, int | float) and not isinstance(item, bool):
        return "numbers"
    return f"{type(item).__name__} items"


# The parser's marker for a position the robot does not know.
POSITION_UNKNOWN = 1100


def vacuum_position(value: Any) -> dict[str, Any] | None:
    """`{"position": [x, y, yaw in mrad]}` as the parser's position (yaw in radians)."""
    try:
        position = json.loads(value).get("position") if isinstance(value, str) else None
    except (json.JSONDecodeError, AttributeError):
        return None
    if not isinstance(position, list) or len(position) < 2:
        return None
    if not all(isinstance(v, int | float) and not isinstance(v, bool) for v in position[:3]):
        return None
    if POSITION_UNKNOWN in position[:2] or not any(position[:2]):
        return None
    yaw = position[2] / 1000 if len(position) > 2 else 0
    return {"x": position[0], "y": position[1], "yaw": yaw}


_TRAJECTORY_RECORD = struct.Struct("<Bii")
_TRAJECTORY_MARKERS = (2, 3)  # 2 sweeping, 3 mopping
_IV = b"ABCDEF1234123412"


def decode_trajectory(raw: bytes, key: bytes | None = None) -> list[dict[str, Any]]:
    """The points of a trajectory object: zlib of `<u8 marker, i32 x, i32 y>` records (PR #781).

    The object may come wrapped like the map (`{"data": base64}`) and, if it does not inflate,
    encrypted with the map key.
    """
    try:
        raw = base64.b64decode(json.loads(raw)["data"])
    except (ValueError, KeyError, TypeError):
        with contextlib.suppress(ValueError):
            raw = base64.b64decode(raw, validate=True)
    data = _inflate(raw)
    if data is None and key is not None and raw and len(raw) % AES.block_size == 0:
        try:
            data = _inflate(unpad(AES.new(key, AES.MODE_CBC, _IV).decrypt(raw), AES.block_size))
        except ValueError:
            data = None
    if data is None:
        data = raw
    points, i = [], 0
    while i + _TRAJECTORY_RECORD.size <= len(data):
        marker, x, y = _TRAJECTORY_RECORD.unpack_from(data, i)
        if marker not in _TRAJECTORY_MARKERS or abs(x) > 1_000_000 or abs(y) > 1_000_000:
            i += 1  # header or out-of-step byte
            continue
        points.append({"x": x, "y": y})
        i += _TRAJECTORY_RECORD.size
    return points


def _inflate(data: bytes) -> bytes | None:
    try:
        return zlib.decompress(data)
    except zlib.error:
        return None


def with_live_data(
    payload: dict[str, Any], path: list[dict[str, Any]], position: dict[str, Any] | None
) -> dict[str, Any]:
    """The map payload with the live path and position the cloud map lacks (PR #781).

    A path whose points lie mostly outside the map is dropped: the trajectory decoder scans for
    marker bytes and is confirmed on the S20+ only, so another record layout reads as garbage.
    """
    if path and not mostly_on_map(payload, path):
        _LOGGER.debug("Most of the %d live path points lie outside the map, dropping the live path", len(path))
        path = []
    if not path and position is None:
        return payload
    payload = dict(payload)
    if path and not payload.get("paths"):
        payload["paths"] = path
    if position is not None:
        payload["position"] = position
    elif path and not isinstance(payload.get("position"), dict):
        payload["position"] = {**path[-1], "yaw": 0}
    return payload


def mostly_on_map(payload: dict[str, Any], path: list[dict[str, Any]]) -> bool:
    """Whether at least half the points lie within the map's bounds (True when the map has none)."""
    try:
        resolution = float(payload.get("resolution", 50))
        left, bottom = float(payload.get("origin_x", 0)), float(payload.get("origin_y", 0))
        right = left + float(payload["width"]) * resolution
        top = bottom + float(payload["height"]) * resolution
    except (KeyError, TypeError, ValueError):
        return True
    outside = sum(1 for p in path if not (left <= p["x"] <= right and bottom <= p["y"] <= top))
    return outside * 2 <= len(path)


# Models whose rooms are always keyed by grid id: every room's `room_id` is 0.
GRID_ID_ROOM_MODELS = frozenset({"xiaomi.vacuum.ov21gl"})


def _room_ids(payload: dict[str, Any]) -> list[Any] | None:
    info = payload.get("map_room_info")
    if not isinstance(info, list):
        return None
    return [e.get("room_id") for e in info if isinstance(e, dict) and e.get("grid_id") is not None]


def room_key_rule(payload: dict[str, Any], model: str) -> str | None:
    """How `with_unique_room_ids` keys this map's rooms, for the log: None when nothing is unusual.

    "model": the model is in GRID_ID_ROOM_MODELS. "same id": every room shares one `room_id`, so
    rooms are keyed by grid id; a model that always does belongs in GRID_ID_ROOM_MODELS. "kept":
    some ids repeat and the ids the vacuum sends are kept.
    """
    room_ids = _room_ids(payload)
    if room_ids is None:
        return None
    if model in GRID_ID_ROOM_MODELS:
        return "model"
    if len(room_ids) >= 2 and len(set(room_ids)) == 1:
        return "same id"
    if len(set(room_ids)) != len(room_ids):
        return "kept"
    return None


ROOM_KEY_LOG = {
    "model": "The %s map's rooms are keyed by grid id (a model that gives its rooms no usable room id)",
    "same id": "The %s map gives every room the same room id; keying its rooms by grid id",
    "kept": "The %s map repeats some room ids; keeping the room ids it sends",
}


def with_unique_room_ids(payload: dict[str, Any], model: str) -> dict[str, Any]:
    """Rooms keyed by grid id on the models that need it (PR #748).

    The parser keys rooms by `room_id`. The ov21gl gives every room `room_id` 0, so all rooms
    collapsed into one: its rooms are always keyed by grid id, also on a one-room map, so the
    keys do not change when a room is added. On other models, rooms are keyed by grid id only
    when two or more rooms all share one `room_id`. A map where only some ids repeat keeps the
    ids the vacuum sends: those are the ids it cleans rooms by. When rooms are keyed by grid id,
    `room_attrs` name them by grid id (`id`), so their `room_id` is dropped too.
    """
    room_ids = _room_ids(payload)
    if room_ids is None:
        return payload
    if model not in GRID_ID_ROOM_MODELS and (len(room_ids) < 2 or len(set(room_ids)) != 1):
        return payload
    info = payload["map_room_info"]
    payload = dict(payload)
    payload["map_room_info"] = [
        {**e, "room_id": e["grid_id"]} if isinstance(e, dict) and e.get("grid_id") is not None else e for e in info
    ]
    attrs = payload.get("room_attrs")
    if isinstance(attrs, list):
        payload["room_attrs"] = [
            {k: v for k, v in a.items() if k != "room_id"}
            if isinstance(a, dict) and (a.get("grid_id") is not None or a.get("id") is not None) else a
            for a in attrs
        ]
    return payload
