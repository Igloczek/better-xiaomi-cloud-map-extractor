# 2026-11-25: Ijai "Fit to the explored area" is opt-in, without a bundled font

Upstream PR #794 cropped and zoomed Ijai maps for everyone and bundled DejaVu Sans (~760 KB) with a
transparent background. The fork took the crop/zoom only, as an Ijai-only image option
`fit_to_explored` (off by default), so existing entries render exactly as before and the card's
calibration does not shift for anyone who did not ask. Turning it on by default for *new* Ijai
setups is left to the maintainer (ROADMAP "Later"). Non-ASCII room names are a separate font
problem (ROADMAP).

Source: [#31](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/31).
