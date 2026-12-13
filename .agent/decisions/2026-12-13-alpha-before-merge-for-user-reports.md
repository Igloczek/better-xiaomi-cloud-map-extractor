# 2026-12-13: a user's report gets an alpha, merged only after the user confirms it

Maintainer rule. Why: issues kept getting "all fixed now", and then the reporter came back again
and again saying it still did not work. A fix for a user's report is not done until that user's
setup says so.

- Work tied to a specific user-reported issue or pull request ships first as an **alpha** built
  from the unmerged fix branch: `vX.Y+1.0-alpha.<issue>.<n>` (for example `v1.3.0-alpha.80.1`, then
  `.80.2`), a GitHub pre-release so HACS never offers it as stable. Dots, so semver sorts `.10`
  after `.2`; `<n>` keeps counting when a new stable moves the alpha to the next minor.
- The pull request is **not merged** until the reporter or another affected user confirms the
  alpha fixes it. Then it merges and goes the normal way (beta from `master`, Friday stable), and
  the star request applies ([[2026-12-11-ask-helped-reporters-for-a-star]]).
- **Beta** is only for what is merged on `master` and known to work. Stable is unchanged.
- **Claims:** without a reproducing test or the user's confirmation, never say "fixed": "This
  should fix it, but we couldn't verify it on your setup. Please install `1.3.0-alpha.80.1` and
  let us know if it works." A hard claim needs a concrete test, named in the comment, and the
  issue still waits for the user's confirmation.
- **No answer:** one polite reminder after about 7 days. Then nothing more on GitHub: the issue
  stays open, the daily sweep lists it, `Chief of staff` escalates to the maintainer. Never merge
  on the assumption that silence means it works. Only the maintainer can waive a confirmation.
- **Hotfixes, until the maintainer decides:** an urgent hotfix ships at once when a red-first
  test reproduces the failure (named in the hand-off and the issue comment); otherwise it gets an
  alpha first.
- Not affected: Dependabot, internal refactors and anything no user reported (merge → beta →
  Friday as before).

The open betas built before this rule (1.2.0-beta.5 to beta.8) stay as they are; the next build
for #80 is an alpha.

Rule text: `AGENTS.md` ("Who decides what ships" bucket 2, "Releases", "GitHub releases",
"Version numbers") and `.github/triage.md`. Version handling: [[hacs-awesomeversion-alpha-ordering]].
