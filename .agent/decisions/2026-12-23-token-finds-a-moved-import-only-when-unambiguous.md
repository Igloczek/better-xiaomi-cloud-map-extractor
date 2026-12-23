# A moved import is recognised by its token only when nothing else could explain it

An original entry without a MAC is matched to its imported entry by address. When the login after the
import saves a new address, that match is lost and the vacuum was offered again
([#200](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/200)). `importable_original_entries`
therefore also matches by token (`_imported_and_moved` in `migration.py`).

- **Offering again beats hiding.** v2 YAML needs a token even where none is used, so users repeat a
  made-up one. The token counts only when the original is disabled, as the import leaves it, and no other
  original has the same token.
- **Not in `_same_vacuum`.** `_imported_as` uses that too, and there a token without the address must not
  bring advice about the original
  ([decision](2026-12-22-original-kept-until-the-first-map.md)).
- **Nothing is stored**, so two gaps stay. A login that changes both address and token gets the vacuum
  offered again. An original that was disabled by hand, never imported, and shares a made-up token with a
  vacuum here is hidden when no other original has that token; enabling it brings the offer back.
- **Texts say what holds the whole time they are shown.** The delete advice stays through later failures and
  the leftover-YAML repair does not wait for a map, so neither says that the vacuum runs or shows its map now.
