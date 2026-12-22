# The original's entry is kept until the imported vacuum shows a map

After an import, Repairs says to keep the original's disabled entry (`original_kept`), and to delete it
(`original_left`) only once the imported vacuum shows a map with an area
([#194](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/194)). Before, the advice to
delete it came up inside the import flow. A user whose first map then failed had nothing to go back to.

- **Nothing is stored.** Every start waits for a map again, usually for seconds. A stored "map seen"
  flag would need a new config entry key and a migration, and could not know about vacuums imported by
  1.3.1 and earlier. During an outage after a restart, "keep it" is also the safe advice.
- **Two issue ids.** Home Assistant keeps "ignored" per issue id: with one id, ignoring "keep it" would
  hide the cleanup steps later.
- **The issue names the entry that replaced the original** (`data`, noted at that entry's first setup).
  An original without a MAC has only a host and a token: logging in can save a new address, and another
  vacuum can get the old one. After a restart it needs the same host and token. Not either one: two
  vacuums can share a dummy token, and a false match would advise deleting the wrong entry. A missed
  match only says nothing.
- **The leftover YAML repair does not wait.** The original's entry holds its own copy of the settings,
  so deleting the YAML block costs nothing when going back.
- Going back means deleting the imported entry first, then enabling the original's: enabling it next to
  the imported one creates `_2` entities. Names and entity ids the user changed are not restored.
