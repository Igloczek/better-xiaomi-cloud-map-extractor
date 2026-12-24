# How a Dreame map says which room a pixel is in

A Dreame frame has two pixel formats, both read by vacuum-map-parser-dreame:

- the live frame: room id in the upper six bits (`px >> 2`, 1 to 61), pixel type in the lower two;
- the saved map inside it (`rism`, used when `ris` is 2): room id in the lower six bits, `0x40` marks
  carpet, `0x80` a wall. The parser takes the lower seven bits as the id, so `rooms` lists the carpet of
  room 1 as a room 65 of its own, and room 1 without it.

A frame whose JSON has none of `ris`, `fsm`, `rpur` and `iscleanlog` is a saved map on its own, in the saved
format. The parser reads it as a live one, so its rooms are wrong. Whether the md1808's saved map (slot 1)
is such a frame is not known.

During a clean the parser takes the rooms and the image from the saved map, which has its own origin and
size, and the vacuum position from the outer frame. Both use the same map coordinates (mm), so anything
that looks up a pixel under the vacuum must use the saved map's header, not the outer one's. `nr` in the
JSON, or 32767 as a coordinate or angle, means the position is unknown.

The parser (0.1.3) never fills `vacuum_room` or `vacuum_room_name`; `connector/vacuums/dreame_parser.py`
does. The carpet flag, the lone saved map and `nr` come from the
decoder of Tasshack/dreame-vacuum (`map.py`). Checked on synthetic maps only, not yet on a real one.

Source: [#204](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/204).
