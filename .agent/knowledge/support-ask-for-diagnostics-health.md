# Support answer: ask for Download diagnostics, read its health section

For any "map stopped updating" or repair report, ask for **Settings → Devices & services → Better
Xiaomi Cloud Map Extractor → ⋮ on the entry → Download diagnostics**. Tokens, passwords, IPs and
the device id are redacted, but it still holds map data, so offer the agent report
(`docs/report-a-problem.md`) as the alternative.

The `health` section names the failing stage without debug logging: `cloud_session`,
`device_lookup` (`server`), `map_name` (`map_not_uploaded` = the vacuum named no upload),
`map_url`, `map_download` (`http_403` etc.), and `updates` counters such as
`skipped_failure_backoff`. Also ask for the region and whether the Xiaomi Home app shows the map.

Sources: [#130](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/130), [#135](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/135).
