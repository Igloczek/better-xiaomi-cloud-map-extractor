# Use a bundled font for non-ASCII room names

In [#234](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/234), the Viomi S9
room name decoded correctly, but Pillow drew é and ő exactly like a missing character. All six
vendors share that renderer. Use one font per label, preserving the existing ASCII pixels and
the Ijai zoom factor. Normalize only the displayed text to NFC so decomposed accents work too.
System fonts vary by host. A subset keeps Latin, Greek and Cyrillic glyphs in 160 KB, avoiding
the full 760 KB font declined for [Ijai fitting](2026-11-25-ijai-fit-to-explored-is-opt-in.md).
No setting or runtime dependency is needed.

Source: [DejaVu Sans 2.37](https://github.com/dejavu-fonts/dejavu-fonts/releases/tag/version_2_37),
from fonts-dejavu-core 2.37-8build1, DejaVuSans.ttf SHA-256
`b4c632e3cdf9acc7f28758fb5a323c8524d7fc6660d46904d9b6cbe2809c419c`.
Ship the [licence](https://github.com/dejavu-fonts/dejavu-fonts/blob/version_2_37/LICENSE)
beside the subset. To reproduce it in the component's `connector/vacuums/fonts` directory:

```sh
uvx --from fonttools==4.69.1 pyftsubset DejaVuSans.ttf --unicodes=U+0020-024F,U+0300-052F,U+1E00-1FFF,U+2000-206F,U+20AC,U+2116,U+2122 --output-file=better_xiaomi_room_names.ttf
```
