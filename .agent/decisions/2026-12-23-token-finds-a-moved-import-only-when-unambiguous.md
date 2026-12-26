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
  offered again. An original that was disabled (by hand, or by an import that Home Assistant stopped before
  the new entry existed), never imported, and shares a made-up token with a vacuum here is hidden when no
  other original has that token; enabling it brings the offer back.
- **Texts say what holds the whole time they are shown.** The delete advice stays through later failures and
  the leftover-YAML repair does not wait for a map, so neither says that the vacuum runs or shows its map now.
- **The leftover YAML block follows the same principle** (`original_yaml_block`): showing none is better than
  advice to delete another vacuum's. A block with both the address and the token wins. Otherwise blocks that
  fit another vacuum's entry are dropped, and the only one left is shown. The address counts only when no
  block has the token: a vacuum can now have another's old address. Several left means none is shown.
  - The original's entry of the same vacuum (same MAC; without one, disabled and with the same address, or
    recognised as above) is not another vacuum.
  - An address match with another token is shown when nothing else claims the block: a new token for the
    same vacuum is the likely reason.
  - A moved vacuum whose old address another vacuum now has, with that one's own block gone, gets no block:
    it looks the same as two vacuums sharing a made-up token.
  - Another vacuum's block can still be named: a vacuum at another's old address with the same made-up token
    has the same data as one that never moved. A stricter rule would drop the right block in likelier cases,
    so the texts say the block appears to be this vacuum's and ask to check it before deleting.
  - Without a certain block, `original_left` still says to delete any leftover block before the uninstall.
