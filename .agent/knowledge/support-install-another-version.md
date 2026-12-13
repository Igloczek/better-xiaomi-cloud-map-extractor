# Support answer: install an alpha, or roll back, with "Install another version"

**Settings → Marketplace → Better Xiaomi Cloud Map Extractor → ⋮ → Install another version → pick
the version**, then restart Home Assistant. Pre-releases (`-alpha.<issue>.<n>`; no betas are built any more) are in
the list, labelled, without turning on "show beta". Entries, entities and settings stay. Later
alphas don't arrive as updates: install each the same way ([[marketplace-awesomeversion-alpha-ordering]]).

Used both to test a pre-release and to go back to the last good stable after a regression (e.g.
v1.0.20 during the 1.1.0 map 403). Always give the exact version to go back to. Only the last 30
releases are listed. On Home Assistant older than 2026.11, the same is HACS → ⋮ → Redownload.

Sources: [#130](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/130), [#135](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/135).
