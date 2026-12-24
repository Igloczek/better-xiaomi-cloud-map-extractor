# 2026-12-24: `vacuum_room_lookup` in the `map_parse` detail (council)

Raised by #204: the room a Dreame vacuum is in can stay unknown for several causes, and `map_parse` said
`ok` for all of them. The raw map in diagnostics does not help for encrypted models, whose key is redacted,
and `has_vacuum_position` is true even when the vacuum does not know its position.

**Shape.** `map_parse.detail.vacuum_room_lookup`, a string at every successful Dreame parse. The first that
applies:

- `saved_map_format`: the frame is a saved map on its own, which the parser reads in the wrong format. Checked
  first, because the misread map can also come out without rooms;
- `no_rooms`;
- `position_unknown`: `nr`, or 32767 as a coordinate or angle;
- `no_room_nearby`: no room pixel within the vacuum's radius;
- `room_not_listed`: a room pixel, but not in the parsed rooms (trimmed off the map);
- `found_nearby`: the nearest room pixel, not the one under the centre;
- `found`.

It is additive, so the schema version stays 1. No room id, name or coordinate goes in.

**Not a stage, and `map_parse` stays `ok`.** An unknown room is often correct (an unmapped area) and never a
failed parse; `degraded` would fill the event buffer as the vacuum moves. The value describes the current map,
so a later one replacing it is right.

**Always present, so its absence means an old version, another vendor or no parsed map.** It is not called
`vacuum_room`, which is already the room id in the same file.

**Other vendors do not have it**: their parsers set the room without saying how. A later one reuses the key and
the values that fit, and adds a value only for a new cause.

Source: [#204](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/204).
