# Xiaomi S40 Pro (xiaomi.vacuum.ov71gl): no live path

The robot icon moves but no path is drawn; the Xiaomi Home app shows one. The trajectory
object the vacuum names in property 10/2 (`<uid>/<did>/1`) is not in the cloud (404). On the
service-10 family (S40, X20+, 7 Max; e.g. ov81gl from upstream #704) the live map object
`.../0` itself carries the current path in `paths.points`, which the parser draws, but the
ov71gl's map draws none: its `paths` is missing or in another shape nobody has published.

PR #89 adds a debug line naming what the map's `paths` holds; it needs the owner's log from a
pre-release. Open as of 2026-12-11.

Sources: [#80](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/80), [#81](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/81), [#89](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/89).
