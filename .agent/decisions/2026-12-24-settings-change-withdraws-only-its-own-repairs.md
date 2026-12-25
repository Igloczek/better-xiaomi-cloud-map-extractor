# 2026-12-24: a settings change withdraws only the repairs that depend on it

When a vacuum's settings change (Reconfigure, a repair or a login), `FAILURE_SETTINGS` (`issues.py`)
says which repairs are about a changed setting. Those are withdrawn and their count restarts; the
others stay open ([#202](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/202), [#216](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/216)). Before, every repair for the old
settings stayed until a map loaded. Found in our own review; no user report.

Rejected:

- **Withdrawing every repair on any change** (the first version). A new IP address doesn't end a Xiaomi
  Cloud outage, so an ongoing problem disappeared from Repairs until it was counted again. It also
  dropped repairs the user had ignored, which then came back as new.
- **Leaving them until a map loads**: a repair then keeps giving advice about a setting the user has
  just corrected.

The same change ties updates to their settings: an update counts towards a repair, and may ask for a
login, only while the entry is set up with the settings it ran with. A "Force map update" can outlive a
reload.

A new repair raised from map updates needs its row in `FAILURE_SETTINGS`; one that lacks it is never
withdrawn by a settings change.

**Every path checks it.** Reconfigure, the repairs, a login and the user flow taking over an entry call
`async_check_settings` when they save, because a disabled entry has no setup that would
([#221](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/221)). The last two do it in
`_update_and_reload` (`flow/base.py`), which also sets the entry up once.

**Known limits, accepted on 2026-12-25.** All three were there before #221. No user has reported them.

1. **Map format repairs of a disabled entry that is taken over.** A disabled entry without a unique id has
   `map_format_upgrade`, `unsupported_model` or `unknown_map_format` open, and the user adds another vacuum
   at its IP address. The entry becomes the new vacuum's, but the repair about the old one stays in Repairs.
   Confirming an outdated `map_format_upgrade` before the entry is enabled stores the old vacuum's map format
   for the new one. `FAILURE_SETTINGS` doesn't cover these three; Reconfigure deletes them itself.
   Known fix: withdraw them in `_update_and_reload` when the model or map format changes.
2. **An entry taken over while it unloads is set up three times**: by the reload already running, by the update
   listener and by the flow. The user sees nothing but a slower start; the entry ends up right. Untested idea:
   check `entry.update_listeners` instead of the entry's state.
3. **A login request nobody needs.** A setup retry still running when a login ends that changed no setting has
   the old session. When Xiaomi refuses it, a new login request opens and stays, although the reload that
   follows loads the vacuum. No fix is known.

Pick them up when `_update_and_reload` or the map format repairs change for another reason, or when a user
reports one.
