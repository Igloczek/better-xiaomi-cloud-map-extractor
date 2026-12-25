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
