# Roborock S6 MaxV (roborock.vacuum.a10) can stop uploading its map

One report (two Roborocks on one account): the S6 MaxV's map upload broke after a while. The
Xiaomi Home app showed no map either, and the S8 on the same setup never had the problem. While
cleaning, every 10 s update asks a Roborock to upload (`get_map_v1`).

- On 1.1.1 one 30-minute clean went fine (206 downloads; `map_not_uploaded` cleared within 20 s).
  A second clean 22 minutes later never got a map name.
- Recovery test on 1.1.2: once broken, the upload stayed broken with no requests from Home
  Assistant. Update map was off, then the entry was disabled for over 2 h, the vacuum was
  restarted, and two cleans ran: the app still had no map. So our requests do not keep it stuck.
- Second recovery, on 1.2.0-beta.3 with Update map off: broken from about 14:36Z on Dec 11, still
  missing at 01:52Z, back by 06:00Z on Dec 12, with zero requests from Home Assistant. The Dec 5
  incident also recovered the next day. So a stall ends by itself within about a day.
- On Dec 12 the docked S6 MaxV, with the map shown in the app, answered `retry` to a single Force
  press; three minutes later, cleaning, Force named the map. A docked `retry` is not a stall.
- Still open: whether frequent requests *start* it (a per-device upload limit on Xiaomi's side)
  or it is a firmware fault. Both incidents followed stretches of 10 s downloads. The reporter's
  automation (one download every 30 s, only while cleaning) ran fine.
- Since 1.2.0, diagnostics `health.map_name_requests` shows how many map-name requests went to the
  vacuum in the last hour and day, and since when it says "not uploaded". Ask for it the next time
  this happens. A recovery at a daily boundary, or a second device, would point to a limit.
- Third incident (Dec 14, 1.3.0, [#169](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/169)):
  after a restart with no cached map, docked for 4 h: 1132 `retry` answers in a day; then 596 in the
  hour of a clean. The app lost the map around then too. Up to 1.3.1 a vacuum without a map shown was
  never asked whether it moves, so every try asked 4 times (`NOT_UPLOADED_REASK`) and a cleaning one
  never reached the 10-minute "looks stuck" throttle. That was our flood (fixed for #169: a docked try
  asks once, a cleaning one is asked like one with a map); whether it started the stall is still open.
- What users get since 1.2.0: the `map_not_uploaded` repair after 30 minutes of `retry` while a map
  is needed. A moving `retry` is asked again within seconds and at every update. After 10 minutes it
  is asked every 30 s, not every 10 s (see `roborock-retry-means-no-new-upload.md`).

Related decisions: `2026-12-11-no-per-device-map-update-interval.md`,
`2026-12-11-map-not-uploaded-repair-and-request-counts.md`.
Source: [#135](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/135).
