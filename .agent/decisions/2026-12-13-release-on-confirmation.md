# 2026-12-13: release as soon as a fix is confirmed; no weekly release, no betas

Maintainer rule, for this repository, the map card and the issue triage agent. It replaces the
weekly (Friday) release and betas from `master`.

Why: a confirmed fix sitting on `master` for days helps nobody, and a beta from `master` asked
users to test what was already known to work. The reporter should get the fix in a stable release
as soon as it is proven, and hear about it in one clear last comment.

- **A stable release ships right after a fix is confirmed.** Confirmed: the reporter (or another
  affected user) confirmed it on the alpha ([[2026-12-13-alpha-before-merge-for-user-reports]]);
  or, where alphas don't apply (a hotfix we can verify), our own red-first test reproduces the
  failure and passes. Merge, then cut the release at once: a minor bump, a patch for a hotfix.
- **Hold only for work already in progress** that can ship in the same release; never for work
  that has not started.
- **No weekly release.** The scheduled weekly/Friday release task is deleted; there is no fallback.
  Merged work no user is waiting on (Dependabot, refactors, unreported fixes and options) ships
  with the next stable release.
- **No betas.** `master` is only released as stable. Leftover betas are deleted once a stable
  containing them is out (`release.yaml` does it). Alphas from unmerged branches are unchanged.
- **The star ask moves to the last comment** ([[2026-12-11-ask-helped-reporters-for-a-star]]): sent
  with "the release with your fix is live", never at confirmation time. That comment links the
  exact GitHub release page, says how to update with direct links (Settings → System → Updates or
  the Marketplace; HACS for Home Assistant older than 2026.11) and, only if the user has not
  starred the repository and was never asked, links the repository for a ⭐. Then the issue closes
  ([[2026-12-13-close-issues-only-on-confirmation]]).

Supersedes the weekly-cadence and beta-from-`master` parts of
[[2026-12-13-alpha-before-merge-for-user-reports]],
[[2026-12-13-close-issues-only-on-confirmation]] and
[[2026-12-13-marketplace-alphas-and-prerelease-cleanup]], and the timing in
[[2026-12-11-ask-helped-reporters-for-a-star]].

Rule text (since 2026-12-13): the shared playbook, `.agent/oss/topics/releases.md` and
`.agent/oss/topics/standing-rules.md` (5); this repository's steps are in `RELEASING.md`.
