# Xiaomi HTTP 426 on gethome is a refused session, not an outage

Seen on a `cn` account whose session was imported from the original integration: Mi Home
answered the encrypted `gethome` call with HTTP 426. Up to 1.1.1 any status other than
200/401/403 counted as an outage, so setup retried forever with "Xiaomi Cloud could not be
reached" and never renewed or logged in.

A reauthentication (fresh password login) fixed it for the reporter. Since #131 any 4xx except
401/403/408/429 is treated as a refused session (see decision
`2026-12-11-cloud-4xx-is-a-refused-session.md`).

The body in #130 was not logged. Upstream PR #809 (2026-12-25) reports it for the same call, for a
service token that had not reached its stored expiry: plain JSON
`{"code":0,"message":"SERVICETOKEN_EXPIRED"}`, the same text Xiaomi also sends with HTTP 200
(upstream #802). `session.request()` reads the response body, but the API classifies HTTP 426
as a refused session based on the status alone.

Sources: [#130](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/130), [#131](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/131),
upstream [#809](https://github.com/PiotrMachowski/Home-Assistant-custom-components-Xiaomi-Cloud-Map-Extractor/pull/809).
