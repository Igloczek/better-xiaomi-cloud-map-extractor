# "Server reverts to cn" means the vacuum is listed in two regions

Xiaomi can list one vacuum in several regions, typically a stale `cn` copy next to the region it
is bound to (seen on a `de` setup). Picking by region list order made every map download fail
and the stored region flip to `cn`, also after re-adding with `de`. Fixed in 1.0.14 by
`pick_listing` (online listing first, then the configured region, else the user picks).

If a user still reports a region flip, ask for diagnostics: `device_lookup.detail.server`.

Sources: [#75](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/75), [#76](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/76); behaviour in FORK.md "Vacuum listed in several regions".
