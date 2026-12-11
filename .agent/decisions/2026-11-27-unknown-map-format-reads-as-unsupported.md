# 2026-11-27: unknown stored map formats read as UNSUPPORTED; upgrades are offered (council-agreed)

Council outcome for #57 and #59 (`used_map_api` is API):
- A stored `used_map_api` this version doesn't know (`XTL` from the Jonr P20 fork, or after a
  downgrade) reads as `UNSUPPORTED` without rewriting the entry; setup logs one warning. The entry
  works again unchanged once a version that knows the value is installed.
- An entry stored as `UNSUPPORTED` whose model now has a format gets the fixable
  `map_format_upgrade` repair; one confirm stores the format and reloads. Never changed silently.
- The import from the original neither offers nor disables an original entry in a format this
  version doesn't know (round 3 objection): disabling it would leave the user with no map.

Sources: [#57](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/57), [#59](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/59).
