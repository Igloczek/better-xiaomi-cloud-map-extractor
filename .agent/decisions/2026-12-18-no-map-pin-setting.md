# 2026-12-18: no setting to keep (pin) the last map across Home Assistant restarts

Request (#172): skip the map download at startup, so a map corrected in Xiaomi Home and refreshed
once stays in Home Assistant. The reporter's rooms drop out of the map in the Xiaomi device/cloud
map itself, and a restart downloads that map again even with **Update map** off.

Declined by a council, overriding the 2026-12-17 design review that had conditionally accepted a
per-vacuum opt-in. PR #173 was closed unmerged, its test build v1.4.0-alpha.172.1 withdrawn, and no
reworked build is coming. Reasons:
- The integration can't tell a good map from a broken one.
- Every **Force map update**, which the card's refresh button also runs, would replace the kept copy.
- A pin means storing floor plans on disk, plus startup code to restore them; that code in the test
  build broke setup on current Home Assistant (`RestoreStateData.last_states` is gone there).

Supported instead: a static image in the map card
([FAQ](../../docs/FAQ.md#static-map)), which survives restarts. Trade-offs: the picture never
updates, the refresh button and the robot's live position go away, and the steps are redone after
re-mapping. The integration still downloads the cloud map at startup.

Still unknown (2026-12-22):
- The reporter was asked on 2026-12-18 whether the static map meets their need and has not answered.
- Whether cleaning works for rooms missing from the vacuum's own map is untested.
- Why the rooms drop out of the Xiaomi map.

Source: [#172](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/172), [#173](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/173).
