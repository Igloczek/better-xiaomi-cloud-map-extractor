# HACS does not order alphas: testers install the exact version

HACS (`version_left_higher_then_right`) and Home Assistant's update entity compare versions with
AwesomeVersion. Checked with AwesomeVersion 25.8.0 on 2026-12-13 for our alpha tags
`X.Y.0-alpha.<issue>.<n>`:

- `1.1.2 < 1.2.0-alpha.80.1 < 1.2.0`: the next stable release is offered over an alpha, and an
  alpha reads newer than the stable it was built after (`tests/test_release_versions.py`).
- Alphas of one issue are **not ordered** (`alpha.80.1` vs `alpha.80.2`: neither is greater), so
  HACS never offers `.2` as an update to someone on `.1`.
- An alpha ranks **above** a beta of the same minor (`1.2.0-alpha.80.1 > 1.2.0-beta.8`), unlike
  semver. Someone on a beta with "Show beta versions" on may be offered a newer alpha. Pre-release
  betas from pull request heads had the same exposure before alphas existed.

Home Assistant's loader accepts these versions (SEMVER strategy), so an alpha zip loads. So a
tester always installs the alpha by name: HACS → Redownload → turn on "Show beta versions" → pick
the version ([[support-roll-back-with-hacs-redownload]]). Never rely on HACS offering it.
