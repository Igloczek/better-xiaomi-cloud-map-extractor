# 2026-12-13: a user's report gets an alpha, merged only after the user confirms it

Maintainer rule. Why: issues kept getting "all fixed now", and then the reporter came back again
and again saying it still did not work. A fix for a user's report is not done until that user's
setup says so.

- Work tied to a specific user-reported issue or pull request ships first as an **alpha** built
  from the unmerged fix branch: `vX.Y+1.0-alpha.<issue>.<n>` (for example `v1.3.0-alpha.80.1`, then
  `.80.2`), a GitHub pre-release so it is never offered as stable. Dots, so semver sorts `.10`
  after `.2`; `<n>` keeps counting when a new stable moves the alpha to the next minor.
- The pull request is **not merged** until the reporter or another affected user confirms the
  alpha fixes it. Then it merges and goes the normal way (beta from `master`, Friday stable), and
  the star request applies ([[2026-12-11-ask-helped-reporters-for-a-star]]).
- **Beta** is only for what is merged on `master` and known to work. Stable is unchanged.
- **Claims:** without a reproducing test or the user's confirmation, never say "fixed": "This
  should fix it, but we couldn't verify it on your setup. Please install `1.3.0-alpha.80.1` and
  let us know if it works." A hard claim needs a concrete test, named in the comment, and the
  issue still waits for the user's confirmation: a test never allows closing
  ([[2026-12-13-close-issues-only-on-confirmation]]).
- **No answer:** one polite reminder after about 7 days. Then nothing more on GitHub: the issue
  stays open, the daily sweep lists it, `Chief of staff` escalates to the maintainer. Never merge
  or close on the assumption that silence means it works. Only the maintainer can waive a confirmation.
- **Hotfixes:** see "Hotfixes (decided)" below; it replaces the interim rule.
- Not affected: Dependabot, internal refactors and anything no user reported (merge → beta →
  Friday as before).

The open betas built before this rule (1.2.0-beta.5 to beta.8) stay as they are; the next build
for #80 is an alpha.

## Hotfixes (decided)

Maintainer decision, 2026-12-13. Hotfixes keep the fast path, but no release of one (stable or
beta) goes out until we are sure it fixed the problem. Why: an urgent fix that does not work costs
every user a restart and the reporter another round, so urgency is no reason to skip proof.

- **We can verify it** (a red-first test reproduces the reported failure and passes with the fix,
  or we verify it on hardware or a setup we actually have): release the hotfix patch at once, name
  the test or verification in the reply, and ask the reporter to confirm.
- **It depends on a device, account, firmware or setup we don't have:** publish only an alpha of
  the patch (`vX.Y.Z+1-alpha.<issue>.<n>`) from the unmerged branch and wait for the reporter's
  feedback, however urgent. No merge until they confirm; "should fix it, please test" language.

Rule text: `AGENTS.md` ("Who decides what ships" bucket 2, "Releases", "GitHub releases",
"Version numbers") and `.github/triage.md`. Version handling: [[marketplace-awesomeversion-alpha-ordering]].
