# Roborock "retry" from get_map_v1 while docked means no new upload

A docked Roborock (seen on rockrobo.vacuum.v1, roborock.vacuum.a51/S8) answers `get_map_v1` with
`retry` when it has nothing new to upload. The map already shown is still current; the Xiaomi
Home app may show "map loading" until it is asked to refresh.

It is not a failure: since 1.1.2 (#137) an idle vacuum with a map keeps it (health
`map_name` degraded `idle_map_not_uploaded`) and is checked again at the hourly check. Before
that it raised "map download failing" and started the failure backoff. Since 1.2.0 it counts as `not_uploaded_idle` in `health.map_name_requests` and never feeds
the `map_not_uploaded` repair. Since #117 Roborock is
asked once per update (no sleep loop inside an update); the policy's backoff retries.

Sources: [#75](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/75), [#135](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/135), [#117](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/117), [#137](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/137).
