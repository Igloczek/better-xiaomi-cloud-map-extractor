# Xiaomi HTTP 426 on gethome is a refused session, not an outage

Seen on a `cn` account whose session was imported from the original integration: Mi Home
answered the encrypted `gethome` call with HTTP 426. Up to 1.1.1 any status other than
200/401/403 counted as an outage, so setup retried forever with "Xiaomi Cloud could not be
reached" and never renewed or logged in.

A reauthentication (fresh password login) fixed it for the reporter. Since #131 any 4xx except
401/403/408/429 is treated as a refused session (see decision
`2026-12-11-cloud-4xx-is-a-refused-session.md`).

Sources: [#130](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/130), [#131](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/131).
