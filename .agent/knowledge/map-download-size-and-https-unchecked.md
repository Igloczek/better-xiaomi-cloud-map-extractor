# Pending: map downloads have no size limit and no HTTPS check

Pending, decided in [#196](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/196).
This describes the code as of 2026-12-21; it is not a decision against limits.

- **Size:** `ViomiCloudVacuum.decode_and_parse` inflates the cloud map (zlib or gzip) with no limit
  on the output size, like the parser's `unpack_map` it replaced and the other vendors'
  `zlib.decompress` (iJai, MIoT, Xiaomi). The 2026-12-21 refactor round
  ([#190](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/190)) left that
  behaviour as it was.
- **HTTPS:** the Xiaomi cloud is expected to return HTTPS storage URLs, but `download_file`
  (`connector/xiaomi_cloud/api.py`) requests whatever URL it gets and does not check the scheme.

The playbook's [security checklist](../oss/topics/security.md) asks for size caps and HTTPS checks.
If a limit is added, it goes into all vendors at once, with a size taken from real map sizes and
its own `HealthRecorder` reason: a limit for one vendor alone would be a new failure mode only there.
