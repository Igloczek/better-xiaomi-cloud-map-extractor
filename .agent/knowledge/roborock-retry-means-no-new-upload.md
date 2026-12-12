# Roborock "retry" from get_map_v1: upload under way, ask again within seconds

`get_map_v1` answers `retry` when the vacuum has no finished upload to name. Seen on
rockrobo.vacuum.v1, roborock.vacuum.a51 (S8) and roborock.vacuum.a10 (S6 MaxV).

**Docked, with a map shown:** it has uploaded nothing since that map. The shown map is still current
(the Xiaomi Home app may show "map loading"). Since 1.1.2 (#137) this keeps the map (health `map_name`
degraded `idle_map_not_uploaded`), is checked again at the hourly check, counts as `not_uploaded_idle`
and never feeds the `map_not_uploaded` repair. It is asked once, without re-asks.

**Moving, or a map needed (no map shown, Force):** the ask starts an upload and `retry` means "ask
again shortly". A healthy vacuum names its map a second or two later. Its map keeps changing while it
moves, so an ask 30 s or minutes later starts a new upload and gets `retry` again.

The timing lesson (#135):
- Upstream re-asked up to 10 times inside one update, from 0.2 s with a growing backoff.
- #117 asked once per update. At a 10 s cadence the S8 named its map at the next update and the
  S6 MaxV's `retry` cleared within 10-20 s.
- 1.2.0-beta.3 waited 30 s, then fed moving `retry` into the 1/5-minute failure backoff. The healthy
  S8 answered `retry` 18 times in a row for a whole night clean and got a false `map_not_uploaded`
  repair. Force (an immediate ask) named the map at once.
- Since 1.2.0: a needed map's `retry` is asked again within the update after 0.5, 1 and
  2 s, and while moving at every update with no backoff. Only after 10 minutes of moving `retry`
  is it asked every 30 s (stuck).

Never space asks of a moving Roborock by tens of seconds to save requests: that alone causes
endless `retry`.

Sources: [#75](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/75), [#135](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/135), [#117](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/117), [#137](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/137).
