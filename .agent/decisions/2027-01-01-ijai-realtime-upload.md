# Which Ijai models ask for a real-time map, and what health records

Decided 2027-01-01 (upstream issue 807).

- `ijai.vacuum.v19` asks with `upload-by-maptype` like `xiaomi.vacuum.b106eu`. Every Ijai spec has
  the action, but a model is listed only once an owner saw it work on that model.
- It is sent before every map download, so `MapUpdatePolicy` sets the rate. No limit of its own:
  b106eu follows a clean at that rate (upstream PR #789).
- Health `map_url` keeps the `realtime_upload` key (`ok`, `refused`, `failed`) and adds
  `realtime_upload_code` or `realtime_upload_error_type`. The prefix keeps them apart from the URL
  lookup's own fields; a separate stage would duplicate a published key.
- An action's `result.code` 1 counts as accepted, as in `XiaoMi/ha_xiaomi_home`.
- Known, not seen: a docked vacuum with no LAN status whose uploads differ byte for byte would never
  reach the unchanged-map throttle. If reported, send the request at most once a minute while the
  run state is unknown.
