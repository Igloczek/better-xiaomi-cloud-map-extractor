# A Roborock stored with the Xiaomi map format never gets a map

A Roborock entry whose map format (`used_map_api`) is **Xiaomi** is read as a Xiaomi vacuum: it never
asks the vacuum for its map name (`get_map_v1`). The log shows map name `0` from `vacuum_base` and a
`get_interim_file_url_pro` call that returns no map, and the `map_download_failing` repair says the
settings are fine, so nothing in the UI points at the format.

Support answer: **Reconfigure** the entry, set the map format to **Roborock**, then press
**Force map update**. The missing UI hint for a mismatched format is tracked in
[#182](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/182).

Source: [#180](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/180)
(the reporter confirmed the fix in issuecomment-7874877791).
