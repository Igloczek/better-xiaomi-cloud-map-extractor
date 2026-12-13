# 2026-12-12: `map_path` health stage for a Xiaomi map's own path (council, 5 rounds)

Raised by #80: the S40 Pro sends its path as text in `paths.points`, and the parser silently
drops it. Its encoding isn't public, so diagnostics must say what the map held. A new stage
records that. It is additive, so the schema version stays 1.

**Stage `map_path`.** It is recorded at every parse of a Xiaomi map that has a `paths` key, and
never when there is no `paths`.
- `ok` / `ok` with `{format, points_count}`.
- `failed` / `outside_map_bounds` with `{format, points_count, live_path_drawn}`.
- `failed` / `unknown_format` with value-free facts plus `live_path_drawn`:
  - text: `value_type`, `length`, `json`, `base64_bytes`, `zlib_bytes`, and `shape` (left out
    only for base64 that inflates as zlib);
  - a list: `length`, `item_types` and the first object's `keys`;
  - a dict without `points`: its `keys`.

**Formats.** `format` is an open set: `list`, `pairs`, `empty`, `json_objects`, `json_pairs`,
`base64_zlib_records`. A later model's format adds a value, never a reason.
- A reason must not name a format; reasons also reuse `live_trajectory`'s names.
- An undrawn path is `failed`, not `degraded`, so its facts stay in `last_failure_detail` after a
  later success.

**Empty is not a failure.** These all count as an empty path: null, blank text, JSON `[]`, `{}`
and `null`, an empty list, and a dict holding nothing but `pose_id`. `failed` means there was data
we could not read.

**Lists stay the parser's.** A list with at least one object that has numeric `x` and `y` goes
to the parser unchanged, as before #89. The parser skips items that are not objects and reads a
missing coordinate as 0. A list with no such object is `unknown_format`, whether it is native or
JSON text.

**An undrawable path doesn't hide the live trajectory.** A `paths` value that is unknown, mostly
off the map, or empty is removed. A live trajectory that lies on the map is then drawn instead.
This applies to every Xiaomi model.

**Skeleton.** Each number becomes `9`, each run of ASCII letters `a`, and any other run of
characters `?`. Punctuation and spaces stay. At most 60 characters. Non-ASCII text such as a room
name never appears.

**Event buffer.** On an S40 Pro, `live_trajectory` and `map_path` fail at every update.
- An outcome merges into its stage's latest event while only events of other stages follow it,
  within the last 3. Otherwise these two alternating failures would flush the 40 slots in minutes.
- `live_trajectory` is recorded once per update: a readable trajectory is held until the map's
  bounds check.

Sources: [#80](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/80), [#89](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/89).
