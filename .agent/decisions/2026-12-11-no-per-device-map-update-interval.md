# 2026-12-11: no per-device "map update interval while cleaning" option

Request (#135): an option per entry for how often the map downloads while cleaning, because a
Roborock S6 MaxV seemed to break its map upload at the 10 s update rate while an S8 was fine.

Declined. Reasons:
- Every other owner of a slow model would first have to work out why the map breaks, then find
  the setting; the integration should slow down by itself instead (failure backoff, 1.1.0).
- On 1.1.1 the S6 MaxV kept up with 10 s for a full 30-minute clean (206 downloads, transient
  `map_not_uploaded` cleared within 20 s), so an interval would not have been the fix.
- An option is API (config entry options) and needs a council; no evidence justified one.

Revisit only with diagnostics showing a model whose upload fails *because* of the rate and
recovers when slower. See `knowledge/roborock-s6-maxv-upload-stalls.md`.

Source: [#135](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/135).
