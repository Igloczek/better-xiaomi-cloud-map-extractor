# 2026-12-10: failing map downloads back off 1 min, then 5 min

From #112, refined by #117 and #121:
- After 3 failures in a row the next attempt waits 1 minute, then 5 minutes; a working download or
  **Force map update** ends the wait. Diagnostics count `skipped_failure_backoff`.
- During the wait the last failure is raised again without a cloud call, with
  `UpdateFailed(retry_after=…)`; only the first failure and the recovery log above DEBUG.
- LAN-unreachable failures are not counted (the LAN repair counts updates); cloud outages back off
  but keep the last map and never count towards `map_download_failing`.
- The policy is pure and runs on a monotonic clock (`connector/update_policy.py`), so the autumn
  clock change no longer stretches throttles by an hour.

Why: every vendor without a map retried every 10 s with an ERROR each time, and hammering a
vacuum that cannot upload does not help. Chosen over a user-set interval (see
`2026-12-11-no-per-device-map-update-interval.md`).

Sources: [#112](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/112), [#117](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/117), [#121](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/121).
