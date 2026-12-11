# hassfest rules that bit the manifest requirements

- A package Home Assistant core itself pins (python-miio, vacuum-map-parser-roborock) must be a
  minimum (`>=`), not `==`, or must match core's pin. `python-miio==0.5.12` (#125) and a
  conflicting roborock parser pin both went red; core installs its version anyway.
- Packages Home Assistant ships (Pillow) must not be listed at all.
- A fixable Repairs issue needs its text in the fix flow translations (`cloud_refused`, #131).

`scripts/verify --ci` runs hassfest in its Docker image, so these show up locally now.
`tests/test_manifest_requirements.py::test_shared_requirements_are_bounded_and_fit_home_assistant`
compares the bounds with the installed Home Assistant's pins.

Sources: commits 0f4914b, 2e6b204, 3546ada; [#125](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/125), [#131](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/131), [#134](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/134).
