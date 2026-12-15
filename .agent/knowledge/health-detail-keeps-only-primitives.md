# HealthRecorder detail keeps only primitives

`HealthRecorder.record` (`connector/health.py`) keeps only `None`, `bool`, `int`, `float` and
`str` (truncated) in a stage's `detail`. A list or dict value is dropped without a word, so a key a
vendor's `_parse_health_detail` or `_map_url_health_detail` returns as a list never reaches
**Download diagnostics**. Send several names as one comma-joined string, as the XTL vendor does for
`off_map` ([#28](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/28)).
