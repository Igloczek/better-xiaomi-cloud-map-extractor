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
- **Only the cloud's listing proves whose map it is.** The vacuum the entry downloads maps of must be
  listed with the original's MAC, or with its token when the original has no MAC. Stored settings can't
  prove it: login can save another address and token, or keep the old ones next to another vacuum's
  device id; Reconfigure takes anything; another vacuum can get the old address; and two vacuums can
  share a made-up token. A Roborock names its map on the LAN, so its configured token must be the
  listed one too.
- **An original with devices or entities left is never advised away.** They stay with it when the vacuum
  was added here next to it instead of imported, and deleting the entry would delete them.
- **A vacuum added by hand at the original's address and token still gets the advice after a restart.**
  Nothing stored tells it from an import. That is acceptable: Xiaomi Cloud lists the same vacuum, its
  map shows here, and an original without a MAC never loaded, so it has no device or entities to lose.
  Only its map options were not copied, and `original_left` says so.
- **Uncertain means no advice.** The first map then withdraws "keep it" (a map does show) and nothing
  says to delete the original. This includes a vacuum whose token changed since the YAML was written.
- **Only the entry that replaced the original counts.** The issue names it (`data`, in memory only):
  another entry for the same vacuum doesn't bring the advice, and removing the named one withdraws it.
  After a restart it is found again by MAC, or by address and token for an original without a MAC.
  A token alone is not enough: the same vacuum at another address may have been added here by hand,
  and the original then holds the only copy of its settings. So an imported vacuum without a MAC in
  the original gets no message after a restart once its address or token changed.
  When several entries match, nothing is said, because nothing tells which one has the settings.
- **Giving and withdrawing the advice ask different questions.** Giving it needs a map surely of the
  original's vacuum. Withdrawing it needs only that the cloud lists another vacuum for that entry, for
  example after Reconfigure, whatever comes of the map update. An outage, or a listing without a MAC or
  token, leaves it as it is. An update that ends after the entry changed says nothing: it is about the
  vacuum before.
- **"Keep it" stays until a map shows**, even when the cloud lists another vacuum: keeping is safe, and a
  new token for the same vacuum looks the same.
- **Pointed back at the original's vacuum**, nothing is said until the next restart, which waits for a map
  as usual.
- **The leftover YAML repair does not wait.** The original's entry holds its own copy of the settings,
  so deleting the YAML block costs nothing when going back.
- Going back means deleting the imported entry first, then enabling the original's: enabling it next to
  the imported one creates `_2` entities. Names and entity ids the user changed are not restored.
