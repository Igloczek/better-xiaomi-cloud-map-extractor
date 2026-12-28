# 2026-12-26: Roidmi floor in no room is drawn in the Scan colour

In the Roidmi map format, cells with the raw value 255 (floor that belongs to no room) are drawn in
`color_scan` while `color_unknown` is not stored or is opaque black, and in `color_unknown` otherwise.
No new option, no migration, no change of a default. Values the parser does not recognise keep
`color_unknown`.

- **Scan, not Map inside.** Map inside is what Dreame and Roborock use for it, but with default colours its
  contrast is 1.50 against outside and 1.07 against Roidmi's grey wall, so the floor would look like outside.
  Scan has 5.59 and 3.99, and Viomi, Ijai and Xiaomi maps use it for scanned floor. The Roidmi parser uses
  neither colour, so nothing else in the format changes. The path is fainter on it, but visible.
- **A changed Unknown colour wins**, transparent black included: changing it was the only way to recolour this
  floor. Entries store the whole palette, so a deliberate opaque black can't be told from the default; setting
  Scan to black brings it back.
- **Compared with literal opaque black**, not the parser's current default: entries store the literal, and a
  later default would make them all look changed.
- **Every model in the format.** 255 as floor is confirmed only on a Viomi S9 (`viomi.vacuum.v18`), by a user.
  For the other models (`roidmi.vacuum.*`, `zhimi.vacuum.*`, `chuangmi.vacuum.*`, viomi v23 and v38) it is
  assumed from the shared format. Reopen this if a capture shows otherwise.

Known and left alone: a trim that removes a listed room completely makes the parser raise `KeyError`, so the
map is unreadable.

Source: [#223](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/223).
