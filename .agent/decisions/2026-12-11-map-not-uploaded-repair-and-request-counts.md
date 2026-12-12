# 2026-12-11: `map_not_uploaded` repair and map-name request counts (council round 2)

Asked for in #135, after the S6 MaxV's upload broke for good. The reporter's per-device interval
option stays declined (`2026-12-11-no-per-device-map-update-interval.md`). The council agreed on the
following.

**Explicit answers only.** Only a vacuum's explicit "not uploaded" answer counts: a value in
`missing_map_names`, i.e. a Roborock's `retry`. A missing answer does not:
- A Roborock off the LAN now gives no name (not `retry`) and keeps its `lan_unreachable` record.
- A Dreame `None` answer does not count.

**Health record.** New top-level `health.map_name_requests`:
- per-minute buckets for the last 1 h and 24 h, by answer: `named`, `not_uploaded` (a map was
  needed), `not_uploaded_idle` (shown map kept), `no_answer`;
- `last_named_at`, `not_uploaded_since` and `not_uploaded_in_a_row`. Only `not_uploaded` extends
  the run, so a healthy docked S8 (hourly `retry`) never looks stuck. `named` ends the run.
- Additive, so the schema version stays 1. The counts cover only this entry, since it started.

**Repair trigger.** `map_not_uploaded` (non-fixable, WARNING) is raised when 5 needed answers fall
within 35 min and the oldest is at least 30 min old.
- A needed answer is an explicit answer while moving, with no map shown, or on a Force press.
- The window instead of a fixed anchor: a stale answer from yesterday plus a few Force presses
  must not raise it.
- Explicit answers never count towards `map_download_failing`. Three retries at a clean's start
  used to raise that within 30 s.
- The vacuum naming its map, or an OK status, clears the repair.

**Force message.** "Force map update" keeps the mild `map_not_uploaded` message, because a healthy
docked S8 answers `retry` there too. `map_not_uploaded_ongoing` is used only while the repair is
active.

**Wording.** The repair says the restart helps "some vacuums, not all" (it did not help the
reporter), then to contact the maker's support after a day.

**Not API, same PR:**
- With Update map off, a vacuum without a map gets one try per setup.
- A moving `retry` was asked again after 30 s. That was reverted before release: it kept a healthy
  S8 in `retry` for a whole clean (see `2026-12-12-roborock-retry-asked-again-within-seconds.md`).

Source: [#135](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/135).
