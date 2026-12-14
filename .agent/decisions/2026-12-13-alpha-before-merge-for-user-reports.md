# 2026-12-13: a user's report gets an alpha, merged only after the user confirms it

**Superseded in part by [[2026-12-13-release-on-confirmation]]:** no weekly release and no betas from `master`; a confirmed fix ships in a stable release at once.

Maintainer rule. Why: issues kept getting "all fixed now", and then the reporter came back again
and again saying it still did not work. A fix for a user's report is not done until that user's
setup says so.

- Work tied to a specific user-reported issue or pull request ships first as an **alpha** built
  from the unmerged fix branch: `vX.Y+1.0-alpha.<issue>.<n>` (for example `v1.3.0-alpha.80.1`, then
  `.80.2`), a GitHub pre-release so it is never offered as stable. Dots, so semver sorts `.10`
  after `.2`; `<n>` keeps counting when a new stable moves the alpha to the next minor.
- The pull request is **not merged** until the reporter or another affected user confirms the
  alpha fixes it. Then it merges and ships in a stable release at once, and
  the last comment carries the star request ([[2026-12-11-ask-helped-reporters-for-a-star]]).
- No betas: `master` is only released as stable ([[2026-12-13-release-on-confirmation]]).
- **Claims:** without a reproducing test or the user's confirmation, never say "fixed": "This
  should fix it, but we couldn't verify it on your setup. Please install `1.3.0-alpha.80.1` and
  let us know if it works." A hard claim needs a concrete test, named in the comment, and the
  issue still waits for the user's confirmation: a test never allows closing
  ([[2026-12-13-close-issues-only-on-confirmation]]).
- **No answer:** one polite reminder after about 7 days. Then nothing more on GitHub: the issue
  stays open, the daily sweep lists it, `Chief of staff` escalates to the maintainer. Never merge
  or close on the assumption that silence means it works. Only the maintainer can waive a confirmation.
- **Hotfixes:** see "Hotfixes (decided)" below; it replaces the interim rule.
- Not affected: Dependabot, internal refactors and anything no user reported (merge, then ship
  with the next stable release).

The betas built before this rule (1.2.0-beta.5 to beta.8) were later deleted
([[2026-12-13-keep-only-builds-under-test]]); #80's next build was `v1.3.0-alpha.80.1`.

## Hotfixes (decided)

Maintainer decision, 2026-12-13. Hotfixes keep the fast path, but no release of one (stable or
alpha) goes out until we are sure it fixed the problem. Why: an urgent fix that does not work costs
every user a restart and the reporter another round, so urgency is no reason to skip proof.

- **We can verify it** (a red-first test reproduces the reported failure and passes with the fix,
  or we verify it on hardware or a setup we actually have): release the hotfix patch at once, name
  the test or verification in the reply, and ask the reporter to confirm.
- **It depends on a device, account, firmware or setup we don't have:** publish only an alpha of
  the patch (`vX.Y.Z+1-alpha.<issue>.<n>`) from the unmerged branch and wait for the reporter's
  feedback, however urgent. No merge until they confirm; "should fix it, please test" language.

Rule text (since 2026-12-13): the shared playbook, `.agent/oss/topics/standing-rules.md` (2),
`.agent/oss/topics/alphas.md`, `.agent/oss/topics/reported-fixes.md` and `.agent/oss/channels/ha.md`. Version handling: [[marketplace-awesomeversion-alpha-ordering]].
