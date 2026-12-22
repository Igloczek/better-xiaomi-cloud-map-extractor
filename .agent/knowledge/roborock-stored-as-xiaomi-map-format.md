# A Roborock stored with the Xiaomi map format never gets a map

A Roborock entry whose map format (`used_map_api`) is **Xiaomi** is read as a Xiaomi vacuum: it never
asks the vacuum for its map name (`get_map_v1`). The log shows map name `0` from `vacuum_base` and a
`get_interim_file_url_pro` call that returns no map. The update fails at the download, not at parsing.

Up to 1.3.1 that raised only `map_download_failing`, which says the settings are fine. Support answer
there: **Reconfigure** the entry, set the map format to **Roborock**, then press **Force map update**.
Releases with the [#182](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/182)
fix offer the switch in Settings → Repairs (`wrong_map_format`) after three failed downloads in a row.

A failed download alone doesn't prove a wrong format (a file missing from storage gives the same
status), so the repair is offered only when, since Home Assistant started, the map has not worked in the
Xiaomi format nor been unreadable in the vendor's, and the user confirms it. Storage that is down (a
5xx, a timeout) doesn't count. After a restart nothing remembers that it worked: the
repair text tells those users to wait instead of switching.

Source: [#180](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/180)
(the reporter confirmed the switch in issuecomment-7874877791).
