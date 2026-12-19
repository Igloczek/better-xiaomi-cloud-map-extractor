# Releasing

When a release ships, how it is numbered and what follows it is in the shared playbook
([releases](.agent/oss/topics/releases.md), [alphas](.agent/oss/topics/alphas.md), the
[`ha` channel](.agent/oss/channels/ha.md), [pruning](.agent/oss/topics/pruning.md)). These are the
steps specific to this repository.

## Stable release `vX.Y.Z`

1. Take everything merged since the last stable tag (`gh release list -R
   Igloczek/better-xiaomi-cloud-map-extractor --limit 1`, then `git log <tag>..origin/master`).
2. Security: Ruff's Bandit rules pass (part of `scripts/verify`), the dependencies in `manifest.json`
   have no open advisories, and no secret reaches logs or diagnostics.
3. The release commit adds the `CHANGELOG.md` section (`## X.Y.Z - YYYY-MM-DD`, `### Added` /
   `### Changed` / `### Fixed` in user language, crediting reporters, contributors and imported
   upstream pull requests with their authors) and sets `manifest.json` `version` to `X.Y.Z`
   (`tests/test_manifest_version.py` fails otherwise).
4. On that exact commit, with a clean tree: `scripts/verify --ci` ends with `verify: --ci passed`,
   and `scripts/guard <last stable tag>` passes. Then push it to `master`. When `--ci` fails the
   latest leg because a newer monthly Home Assistant is out, merge the `pytest-homeassistant` bump
   (Dependabot's pull request, or your own) first and release on top of it: a release must have run
   on the Home Assistant its users get. That freshness is checked by this `--ci` run, not again by
   the release workflow: if a new monthly Home Assistant ships before step 5, run `--ci` again first.
5. Check the tag is free (`git ls-remote --tags origin vX.Y.Z`), push it by name
   (`git push origin vX.Y.Z`) and publish:
   `gh release create vX.Y.Z -R Igloczek/better-xiaomi-cloud-map-extractor --verify-tag --title vX.Y.Z --notes-file <notes>`.
6. `.github/workflows/release.yaml` tests the tagged commit, sets the manifest `version`, attaches
   `better_xiaomi_cloud_map_extractor.zip` (what `hacs.json` `zip_release`/`filename` install) and
   deletes the pre-releases the release shipped (`scripts/delete_shipped_prereleases.py`). Check the
   run, the attached zip, that the release is Latest, and that `master` CI is green afterwards.
7. The pre-releases the workflow did not delete are pruned by hand: list them with
   `python3 scripts/delete_shipped_prereleases.py vX.Y.Z --dry-run` and `gh release list`.
8. **Upstream authors.** For each upstream issue or pull request the release fixes, add a row to
   the pinned [Upstream issues fixed in this fork](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/104)
   issue (full upstream URL, the problem in a few words, the release link, the upstream `@author`)
   and move it to *fixed* in [`TRIAGE.md`](TRIAGE.md). Then one new comment there @-mentions the
   authors not mentioned in that issue before (GitHub notifies mentions in new comments, never in
   edits). Nothing is ever written upstream.

## Alpha `vX.Y.Z-alpha.<issue>.<n>`

On the unmerged pull request head, with a clean tree: `scripts/verify --ci` and
`scripts/guard origin/master` pass (a newer monthly Home Assistant: merge the
`pytest-homeassistant` bump first and rebase the pull request on it). Check the tag is free, push it by name, then
`gh release create <tag> -R Igloczek/better-xiaomi-cloud-map-extractor --prerelease --latest=false --verify-tag`.
The release workflow attaches the zip with the alpha's version in `manifest.json`: download it and
check it carries the change. Home Assistant loads such versions and offers the next stable over
them (`tests/test_release_versions.py`).

## Tags

The fork carries only its own `vX.Y.Z` tags, starting at `v0.1.0`; the inherited upstream tags were
deleted and never come back. Every checkout sets `git config remote.upstream.tagOpt --no-tags` and
`git config remote.origin.tagOpt --no-tags`; never `git push --tags`. Upstream versions are named by
commit (v3.0.0-alpha-24 is `688fe3e`).
