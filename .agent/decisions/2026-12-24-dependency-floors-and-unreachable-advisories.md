# An advisory we can't reach raises a dependency's minimum, but not the minimum Home Assistant version

`manifest.json` asks for `pycryptodome>=3.19.1` and `protobuf>=6.32.0`
([#208](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/208)). Checked on 2026-12-24 in
the GitHub advisory database and OSV:

| Advisory | Affected | Outcome |
| --- | --- | --- |
| GHSA-j225-cvw7-qrx7, OAEP side channel | `pycryptodome` before 3.19.1 | excluded |
| GHSA-8qvm-5x2c-j2w7, recursion denial of service | `protobuf` before 4.25.8, 5.26.0 to 5.29.4, 6.30.0 to 6.31.0 | excluded |
| GHSA-7gcm-g887-7qv7, JSON recursion limit bypass | `protobuf` before 5.29.6, 6.30.0 to 6.33.4 | 6.32.0 to 6.33.4 stay in range, not reachable |

- **Why not `protobuf>=6.33.5`:** Home Assistant pins `protobuf` exactly, 6.32.0 on every 2026.9 release and
  7.36.0 from 2026.10. A higher minimum could not be installed on 2026.9, so the integration would not load.
- **Why not Home Assistant 2026.10:** it would cut off 2026.9 users for a flaw this integration can't reach,
  and Home Assistant pins that `protobuf` there with or without us. The advisory leaves the range when
  the minimum rises for another reason; raise `protobuf` with it.
- **Why GHSA-7gcm-g887-7qv7 isn't reachable:** the flaw is in `google.protobuf.json_format`. Our code, the map parsers and
  `python-miio` use only the binary format (`ParseFromString` for Ijai maps).
- **GHSA-8qvm-5x2c-j2w7 is in that binary format**, so an Ijai map can reach it where `protobuf` runs without
  its compiled part: on 6.31.0 a deeply nested map ends in a `RecursionError`, on 6.32.0 in an error the parser
  handles. Never lower the `protobuf` minimum below that fix.

`tests/test_manifest_requirements.py` fails when a minimum lets one of the excluded versions back in. What
to do with the next unreachable advisory is in [RELEASING.md](../../RELEASING.md) step 2.
