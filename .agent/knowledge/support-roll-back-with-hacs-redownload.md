# Support answer: install an alpha or beta, or roll back, with HACS Redownload

**HACS → Better Xiaomi Cloud Map Extractor → ⋮ → Redownload → pick the version** (turn on "Show
beta versions" for a `-alpha.<issue>.<n>` or `-beta.N`), then restart Home Assistant. Entries, entities and settings stay.
Used both to test a pre-release and to go back to the last good stable after a regression (e.g.
v1.0.20 during the 1.1.0 map 403). Always give the exact version to go back to.

Sources: [#130](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/130), [#135](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/135).
