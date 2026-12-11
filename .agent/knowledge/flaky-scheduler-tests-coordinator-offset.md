# Flaky scheduler tests: the coordinator's random sub-second offset

`DataUpdateCoordinator` schedules on `int(loop.time())` plus a random 0.05–0.5 s, and
`async_fire_time_changed` fires timers due within 0.5 s. When the frozen test clock starts at a
sub-second fraction above that offset plus 0.5 s, every 10 s interval becomes 9 s and backoff
assertions land on the wrong poll (about 1 in 7 runs). Also `async_block_till_done()` does not
wait for the coordinator's scheduled background update.

Fix used in `test_cloud_outage_backs_off_in_home_assistant_scheduler`: start the clock on a whole
second and wait for background tasks; then exact gaps can be asserted. Reproduce by starting the
clock at `.99` s.

Source: [#124](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/124).
