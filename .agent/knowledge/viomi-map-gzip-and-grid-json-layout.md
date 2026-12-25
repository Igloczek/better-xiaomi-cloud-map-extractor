# Viomi maps: gzip from the cloud, and a grid + JSON layout on newer firmware

Upstream [#746](https://github.com/PiotrMachowski/Home-Assistant-custom-components-Xiaomi-Cloud-Map-Extractor/issues/746) ("incorrect header check"): a commenter on 2026-12-12 found that for
a Viomi S9 (`viomi.vacuum.v18`) the cloud serves the map **gzip**-compressed (starts with `1f 8b`),
while vacuum-map-parser-viomi's `unpack_map` only calls `zlib.decompress`. The fork inflates in
`ViomiCloudVacuum.decode_and_parse` with `zlib.MAX_WBITS | 32` (zlib or gzip) and calls the
parser's `parse` only; health `map_parse` carries `compression`.

Once inflated, newer firmware's map is a second, different layout, read by
`connector/vacuums/viomi_grid_map.py`: a 16-byte header (little-endian uint32 grid length, then 12
zero bytes), a raw uint8 grid (rows from the lowest y upwards: 127 outside, 0 wall, 255 floor in no
room, 1..n room id), then a JSON document (`width`, `height`, `resolution` and `x_min`/`y_min` in
metres; `pos`, `robotPos`, `chargeHandlePos`, `area[].vertexs` in mm; `robotPhi`,
`chargeHandlePhi` in mrad; `autoArea` rooms with "+" for spaces; `area` restrictions). The cell
values and units were checked against one viomi.vacuum.v18 capture taken docked (2026-12-23): room
ids match `autoArea`. Not seen in it: a path (the JSON has
`pathId` only; an upstream commenter describes `posArray`, so it may appear while cleaning),
`forbidType` other than "all", and virtual walls (read as 2 vertices, unconfirmed).

The inflate has no output-size limit, [on purpose](../decisions/2026-12-24-no-https-or-size-check-on-map-downloads.md).
