# 2026-12-24: entities follow a vacuum's new device id at setup

A vacuum paired again in Xiaomi Home keeps its MAC and can get a new device id, which entity unique
ids start with, so Home Assistant registered a second set of entities
([#199](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/199)). Found in review
with a mocked cloud; no report from a real vacuum yet.

`migration.async_follow_device_id` renames the unique ids in the entity registry at every setup. The
public format `<device_id>_<entity domain>_<key>` stays. Rejected:

- **Renaming where the device id is stored** (login, repairs): Home Assistant saves the entry and the
  registry at different times, so a crash in between would leave them apart for good.
- **A fixed prefix kept in the entry, or unique ids from the MAC**: changes the public format, breaks the
  match with the original integration, and a downgrade would create the second set.
- **Merging or deleting a second set users already have**: nothing tells which one their dashboards use.

Guards: nothing moves once an entity has the current device id; only entities of a device with the
entry's MAC move (the original could write another vacuum's settings into an entry); of several older
sets only the newest moves; an original's entity isn't taken when its key already exists here, and a
device with entities left on the original stays there (Home Assistant deletes entities left behind).

Known limit, as in 1.4.0: with two sets from before, a vacuum that gets its first device id back brings
the first set back to life, and the second goes unavailable. Paired again after that, the second set
moves, as the newest: nothing records which set was in use. The device keeps its old identifiers, which
is harmless: Home Assistant finds it by its MAC.
