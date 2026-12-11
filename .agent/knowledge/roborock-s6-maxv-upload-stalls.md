# Roborock S6 MaxV (roborock.vacuum.a10) can stop uploading its map

One report (two Roborocks on one account): the S6 MaxV's map upload broke after a while, the
Xiaomi Home app showed no map either, and turning **Update map** off brought it back; the S8 on the
same setup never had it. While cleaning every 10 s update asks a Roborock to upload (`get_map_v1`).

On 1.1.1 one 30-minute clean went fine (206 downloads, `map_not_uploaded` cleared within 20 s),
but a second clean 22 minutes later never got a map name (`map_not_uploaded` 9 times, app had no
map, did not recover by itself). Slowing down to the failure backoff alone did not bring it back.
Unproven whether the integration's requests keep it stuck or the vacuum needs time; the
reporter was asked to test with Update map off. Open as of 2026-12-11.

Related decision: `2026-12-11-no-per-device-map-update-interval.md`.
Source: [#135](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/135).
