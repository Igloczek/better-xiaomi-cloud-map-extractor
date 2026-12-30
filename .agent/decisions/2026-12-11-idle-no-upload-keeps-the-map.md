# 2026-12-11: an idle vacuum with nothing new to upload keeps its map

Design of #137 (no API change):
- Idle + a map shown + no map name (Roborock `retry`, Dreame empty map key) keeps the map and its
  status, records `map_name` degraded `idle_map_not_uploaded`, counts towards neither
  `map_download_failing` nor the failure backoff, and is retried at the hourly check.
- A clean ends a backoff that began while idle: during the wait the vacuum is still asked whether
  it moves (status read, no download); idle→moving restarts the count and downloads at once.
- Failures *while moving* still back off (protects a stuck upload such as the S6 MaxV's); a vacuum
  that cannot report its state is asked once and then left alone.

Why: the docked S8 got a false "map download failing" repair, and a clean starting during a
5-minute wait showed no live map until it ended.

Source: [#135](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/135), [#137](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/137).

[PR #229](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/229): A skipped update cannot settle a prior failure.
A completed retry that finds no new upload restores the current image. Waiting for new map bytes
kept a docked Roborock unavailable even after a successful login, potentially until the next clean.
The vacuum’s reply alone does not establish that the cloud accepts map downloads.

A skipped download can still include a fresh LAN status poll. After one refusal, a docked Roborock
off the LAN cannot name a map, so every later update may repeat the refusal. Passing only the error
to Repairs hid hours of missed checks. Preserve that poll on skips. A new download failure still
leaves the LAN count alone, as before #229.
