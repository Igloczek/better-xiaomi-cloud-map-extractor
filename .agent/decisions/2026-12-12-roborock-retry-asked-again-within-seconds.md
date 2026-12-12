# 2026-12-12: a needed map's "retry" is asked again within seconds, never backed off while moving

Replaces the 30 s wait for a moving `retry` that 1.2.0-beta.3 shipped. On that beta a healthy S8
answered `retry` for a whole clean and got a false `map_not_uploaded` repair. No API change: options,
attributes, services and the health shape stay.

- **In the update.** When a map is needed (moving, no map shown, Force), `get_map` asks again after
  0.5, 1 and 2 s (`NOT_UPLOADED_REASK`). It stops as soon as the map is named. A docked vacuum keeping
  its map is asked once.
- **Between updates.** A moving `retry` is no failure: no failure backoff, the next update asks. A
  vacuum without a map shown is not asked whether it moves; once the backoff asks and it moves, the
  count ends.
- **Stuck.** After 10 minutes of moving `retry` in a row it is asked every 30 s. That means fewer
  requests while the repair explains it, and a recovered upload is still seen within 30 s.
- **Counting.** Every `get_map_v1` request counts in `map_name_requests`, re-asks too. The repair
  counts one answer per update, so its trigger (5 within 35 min, oldest 30 min) is unchanged.

Why not keep fewer requests: the reporter's recovery tests showed our requests neither keep a stuck
upload stuck nor end it. Spacing asks while moving was the only thing that broke the healthy vacuum.

Source: [#135](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/135).
