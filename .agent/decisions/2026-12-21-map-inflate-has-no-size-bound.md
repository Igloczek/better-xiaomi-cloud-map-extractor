# 2026-12-21: map inflate has no output-size bound, in any vendor

`ViomiCloudVacuum.decode_and_parse` inflates the cloud map (zlib or gzip) with no limit on the
output size. The same is true of the parser's `unpack_map` it replaced and of every other
vendor's `zlib.decompress` (iJai, MIoT, Xiaomi). The 2026-12-21 refactor round left it that way. The
map comes from the Xiaomi cloud's signed storage over HTTPS, and a limit for one vendor alone
would be a new failure mode with no report behind it.

If a limit is added, it goes into all vendors at once, with a size taken from real map sizes and
its own `HealthRecorder` reason.

Source: [#190](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/190).
