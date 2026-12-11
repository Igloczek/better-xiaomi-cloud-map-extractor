# 2026-11-27: Xiaomi room keys (council-agreed)

Room ids are API (the card cleans rooms by them). Council outcome for #58:
- `xiaomi.vacuum.ov21gl` (`GRID_ID_ROOM_MODELS`) always keys rooms by grid id, also on one-room
  maps, because every room carries `room_id` 0 (from upstream PR #748 and a synthetic fixture).
- Other models key by grid id only when 2+ rooms all share one `room_id`; a partial repeat keeps
  the ids the vacuum sends, as in 1.0.0, so existing room ids in dashboards do not change.
- A live path with more than half its points outside the map is dropped for that update.

Still unconfirmed on hardware (ROADMAP "Later": ov21gl, ov21cn).
Source: [#58](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/58).
