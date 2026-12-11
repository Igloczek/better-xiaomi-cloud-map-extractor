# 2026-12-01: a docked vacuum downloads on a map-change signal, not every minute

1.0.8 (#63) checked an idle vacuum's map once a minute so edits made in Xiaomi Home while docked
show up. #64 replaced that download with a cheap signal read once a minute: Xiaomi MIoT
current-map, room and no-go/wall properties (over the LAN, checked against miot-spec.org), Roborock
`map_status`. A download follows a signal change (up to three tries until the edited map arrives),
the hourly check, or Force map update. A signal that keeps changing without a new map is ignored
until restart. Dreame, Viomi, Roidmi and Ijai have no signal yet: their app edits show at the hourly
check or on Force map update.

Why: a download a minute per docked vacuum is wasted cloud traffic (and on Roborock an upload
request); the signal gives the same freshness.

Sources: [#63](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/63), [#64](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/64).
