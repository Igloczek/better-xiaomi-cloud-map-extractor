# Marketplace and AwesomeVersion do not order alphas: testers install the exact version

Home Assistant 2026.11's built-in Marketplace (checked in HA core and the frontend, 2026-12-13):

- ⋮ → **Install another version** lists the last 30 GitHub releases. Pre-releases are included and
  labelled whether or not "show beta" is on. A branch or commit cannot be installed.
- With "show beta" on, the update offered is the most recently **published** pre-release (by
  date), and only when AwesomeVersion reads it as newer than the installed version.

AwesomeVersion (also used by HACS and the update entity), checked with 25.8.0 for our tags:

- `1.1.2 < 1.2.0-alpha.80.1 < 1.2.0`: the next stable is offered over an alpha, and an alpha reads
  newer than the stable it was built after (`tests/test_release_versions.py`).
- Pre-releases of one base version are **not ordered**: `alpha.80.2` vs `alpha.80.1`, and alpha vs
  beta, compare false both ways. So a later alpha never arrives as an update, and a "show beta"
  user on an older base can be offered someone else's alpha (the newest published pre-release).

Home Assistant's loader accepts these versions, so an alpha zip loads. So a tester always installs
by name: "⋮ → Install another version → pick `vX.Y.Z-alpha.<issue>.<n>`. Install later alphas the
same way; they won't show up as updates." ([[support-install-another-version]]). Old pre-releases
are deleted so they don't crowd the list of 30 or reach "show beta" users
([[2026-12-13-marketplace-alphas-and-prerelease-cleanup]]).
