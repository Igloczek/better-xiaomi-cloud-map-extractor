# 2026-12-13: alphas are installed from the Marketplace, and old pre-releases are deleted

**Superseded in part by [[2026-12-13-release-on-confirmation]]:** no weekly release and no betas from `master`; a confirmed fix ships in a stable release at once.

**Cleanup rule tightened by [[2026-12-13-keep-only-builds-under-test]]:** an open pull request no longer keeps its alpha; only the newest build a named person is still testing stays.

Maintainer decision. Why: HACS is dead for testers; Home Assistant 2026.11's built-in Marketplace
installs only published GitHub releases, lists just the last 30, and cannot order pre-releases of
one base version ([[marketplace-awesomeversion-alpha-ordering]]). Stale pre-releases crowd that list
and can be offered to "show beta" users who never asked for them.

- Alphas stay GitHub pre-releases (`vX.Y.Z-alpha.<issue>.<n>`). Every alpha request tells the
  reporter exactly: "⋮ → Install another version → pick `vX.Y.Z-alpha.<issue>.<n>`. Install later
  alphas the same way; they won't show up as updates." This replaces every HACS → Redownload
  instruction ([[support-install-another-version]]). HACS stays only as an "or" for older Home
  Assistant (minimum is 2026.9), and its CI validation stays.
- No clutter: old temporary versions are deleted, release and tag (`gh release delete <tag> --yes
  --cleanup-tag`). Stable releases never.
  - Alphas: all of an issue's alphas once it is resolved (merged and released, or abandoned). A
    superseded alpha (`.1` once `.2` is out) too, unless the reporter is still on it mid-test.
  - Leftover betas (none are built any more): once a stable containing them ships.
  - Older betas built from open pull request heads count as alphas.
- `release.yaml` does the shipped part automatically after a stable release: a pre-release goes
  when its tagged commit is an ancestor of the release, or when it was built from a pull request
  whose merge commit is (squash merges never make the branch commit an ancestor). Everything
  else (including builds of open pull requests) is deleted by hand by the release runs and the
  daily sweep, per [[2026-12-13-keep-only-builds-under-test]]. The step never fails the release.

Rule text (since 2026-12-13): the shared playbook, `.agent/oss/channels/ha.md` and `.agent/oss/topics/pruning.md`; this repository's steps are in `RELEASING.md`.
