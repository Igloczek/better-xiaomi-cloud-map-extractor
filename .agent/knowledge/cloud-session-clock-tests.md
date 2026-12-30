# Testing clock changes during cloud session recovery

Freezegun advances both wall time and monotonic time. Advancing both by the retry interval
lets a wall-clock implementation pass. In [#233](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/233),
moving wall time back one hour turned a 900-second password retry into 4500 seconds.
Moving it forward allowed an immediate retry.

In `tests/test_cloud_session_recovery.py`, give `cloud_session` its own monotonic clock
so a wall-clock jump leaves elapsed time unchanged and the event loop keeps its clock.
Check actual calls on both sides of each deadline. Only proactive renewal waits an hour.
Recovery after Xiaomi rejects the active session can renew immediately.
