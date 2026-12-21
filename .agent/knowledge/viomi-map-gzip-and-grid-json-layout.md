# Viomi maps: gzip from the cloud, and a grid + JSON layout on newer firmware

Upstream [#746](https://github.com/PiotrMachowski/Home-Assistant-custom-components-Xiaomi-Cloud-Map-Extractor/issues/746) ("incorrect header check"): a commenter on 2026-12-12 found that for
a Viomi S9 (`viomi.vacuum.v18`) the cloud serves the map **gzip**-compressed (starts with `1f 8b`),
while vacuum-map-parser-viomi's `unpack_map` only calls `zlib.decompress`. The fork inflates in
`ViomiCloudVacuum.decode_and_parse` with `zlib.MAX_WBITS | 32` (zlib or gzip) and calls the
parser's `parse` only; health `map_parse` carries `compression`.

Once inflated, newer firmware's map is a second, different layout: a 16-byte header (little-endian
uint32 grid length, then 12 zero bytes), a raw uint8 grid (bottom row first: 127 unknown, 0 floor,
255 wall, 1..n room id), then a JSON document (`width`, `height`, `resolution`, `x_min`,
`y_min`, positions in mm, `autoArea` rooms, `area` no-go zones, `posArray` path as a JSON
string). The parser fails with "magic check failed". No raw map of it exists in the fork, so there
is no parser for it: it stays the translated `map_parse_failed`, with health `map_parse` failed
`unsupported_layout`, `layout: grid_json`. The commenter's description and stop-gap patch are on
the upstream issue; a capture (scrubbed) is what support for it needs.

The inflate has no output-size bound, like the parser's `unpack_map` it replaced and every other
vendor's `zlib.decompress` (iJai, MIoT, Xiaomi). The 2026-12-21 refactor round left it so: the map
comes from the Xiaomi cloud's signed storage over HTTPS, and a bound for one vendor only would be
a new failure mode with no report behind it. A bound belongs in all vendors at once, with a limit
taken from real map sizes and its own health reason.
