# Xiaomi S40 Pro (xiaomi.vacuum.ov71gl): live path is text in the map

The robot icon moved but no path was drawn; the Xiaomi Home app shows one. The trajectory
object the vacuum names in property 10/2 (`<uid>/<did>/1`) is not in the cloud (404). On the
service-10 family (S40, X20+, 7 Max; e.g. ov81gl from upstream #704) the live map object
`.../0` itself carries the current path in `paths.points` as a list of point objects, which the
parser draws.

The S40 Pro's live map has `"paths": {"pose_id": ..., "points": <text>}`: `points` is a
string (107 characters in the first report, 2–3 minutes into a clean), not a list, so
`vacuum-map-parser-xiaomi` 0.1.4 drops it silently (it reads only lists). `pose_id` looks like
the cursor of the vacuum's route query (a public pv11cn tool reads route points by `pose_id`),
so the map may hold only the newest points.

No public source names the text's encoding. Since 1.3.0 (#89) the integration decodes the forms
other Xiaomi objects use (JSON points or pairs; base64 of the zlib `<u8 marker, i32 x, i32 y>`
trajectory records) and otherwise logs the text's value-free shape (numbers as `9`, letter runs
as `a`, base64/zlib) and records it in the `map_path` health stage
(`2026-12-12-map-path-health-stage.md`). The reporter confirmed on `v1.3.0-alpha.80.1` that the
path is drawn, so one of those forms matches; which one is not yet recorded. Diagnostics
`health` → `map_path` → `format` from an S40 Pro would name it.

Sources: [#80](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/80), [#81](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/81), [#89](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/89).
