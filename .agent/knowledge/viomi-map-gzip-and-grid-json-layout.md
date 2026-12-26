# Viomi maps: gzip from the cloud, and a grid + JSON layout on newer firmware

Upstream [#746](https://github.com/PiotrMachowski/Home-Assistant-custom-components-Xiaomi-Cloud-Map-Extractor/issues/746) ("incorrect header check"): a commenter on 2026-12-12 found that for
a Viomi S9 (`viomi.vacuum.v18`) the cloud serves the map **gzip**-compressed (starts with `1f 8b`),
while vacuum-map-parser-viomi's `unpack_map` only calls `zlib.decompress`. The fork inflates in
`ViomiCloudVacuum.decode_and_parse` with `zlib.MAX_WBITS | 32` (zlib or gzip) and calls the
parser's `parse` only; health `map_parse` carries `compression`.

Once inflated, newer firmware's map is a second, different layout. **The Roidmi map format reads it**
(vacuum-map-parser-roidmi 0.1.3), and that is the format the integration detects for `viomi.vacuum.v18`.
Only an entry set to the Viomi format fails: "magic check failed", shown as `map_parse_failed`, with health
`map_parse` failed `unsupported_layout`, `layout: grid_json`. The way out is the Roidmi format, not a new
parser: [#220](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/220) wrote one and its
author closed it as not needed.

The layout: a 16-byte header (little-endian uint32 grid length, then 12 zero bytes), a raw uint8 grid (bottom
row first), then a JSON document (`width`, `height`, `resolution`, `x_min` and `y_min` in metres; positions
in mm; `autoArea` rooms, `area` restrictions, `posArray` path as a JSON string).

| Cell | Meaning |
|---|---|
| 127 | outside |
| 0 | wall |
| 255 | floor in no room (`MAP_UNKNOWN` in the Roidmi parser) |
| 1..n | room id |

An earlier version of this note, from the upstream description, had 0 and 255 swapped.

**Confirmed by a user** on a real `viomi.vacuum.v18` with released 1.5.0 and the Roidmi format
([comment](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/220#issuecomment-8070832176)):
all 10 rooms with names, the charger, the 3 restricted areas and the path show; cleaning a room from the
map card works; 255 is floor in no room, which the parser draws black
([#223](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/223); the fork
[draws it in the Scan colour](../decisions/2026-12-26-roidmi-floor-in-no-room-is-scan.md)); room names keep `+` for
spaces ([#222](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/222)); room coordinates
are in millimetres.

**From code only:** 0 = wall and 127 = outside (the constants of the Roidmi parser, and #220's parser, which
its author checked against one capture of the same vacuum), and the header's fields (#220). Neither virtual
walls (2 vertices) nor no-mop areas (`forbidType: mop`) were in that capture. It was taken docked and had no
`posArray`, only `pathId`; the Roidmi parser draws a path only from `posArray`. The fork still has no raw map.

The inflate has no output-size limit, [on purpose](../decisions/2026-12-24-no-https-or-size-check-on-map-downloads.md).

Room names come form-encoded: that user's S9 showed `Living+room`
([#222](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/222)). `vacuum_roidmi.py`
decodes them with `unquote_plus` for `viomi.vacuum.*` only, before the parser draws them. A real S9 confirmed
the form encoding ([denymen's test](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/222#issuecomment-8093258255)): the raw map has `+` for a space, `%2B` for a plus and
percent-encoded UTF-8 (`Living+%C3%A9%C5%91`).
