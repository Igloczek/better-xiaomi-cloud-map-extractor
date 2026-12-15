# 2026-12-15: XTL map format for the Jonr P20 (council-agreed)

Council outcome for [#28](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/28)
(`used_map_api` values, device info, `rooms`, `calibration_points` and diagnostics are API):

- `used_map_api` value `XTL`: the same value Maedrawd's Jonr P20 fork stores, named after the cloud
  vendor prefix (`xtl.vacuum.`) like `IJAI` and `ROIDMI`. Detected for `xtl.vacuum.xm2216` only;
  other `xtl.vacuum.*` models stay unsupported until one is seen (owners can pick it by hand).
- Text and value are split: `VacuumApi.label` ("XTL (Jonr)") in the selector, repairs and their log
  lines; `VacuumApi.manufacturer` ("Jonr") in the device registry. Every other format keeps
  `.title()` for both. Stored values, repair `data` and the health record keep the raw `XTL`.
- XTL room ids are the grid value, which equals `fields[3]` `room_id` (the `room_colors` option is
  keyed by it already). A future `rooms` attribute uses exactly these ids. Until a real `fields[3]`
  is understood, `rooms` is `{}` (deferred, not invented).
- XTL positions, path and `calibration_points` are device cells in the position frame
  (`MapData(0, 1)`), not mm. Rescaling them or changing the frame needs a council: card setups
  depend on them.
- Diagnostics: `parser_package` is `in-tree:map_parser_xtl` and `parser_version` the integration's.
- Supersedes the XTL example in
  [2026-11-27-unknown-map-format-reads-as-unsupported](2026-11-27-unknown-map-format-reads-as-unsupported.md):
  XTL is now a known format, so an entry from that fork imports and loads; the rule for unknown
  values is unchanged.
