# 2026-12-13: only a build someone is still testing is kept

Maintainer decision, tightening [[2026-12-13-marketplace-alphas-and-prerelease-cleanup]]. Why:
leftover pre-releases stayed because the docs let an open pull request keep its current alpha,
even with nobody testing it. They crowd the Marketplace's list of 30 and can reach "show beta" users.

- Every temporary version (release and tag) is deleted unless it is the newest build that a
  specific, named person was asked to test and is still testing: asked within the last ~14 days,
  replied about it, or the 7-day reminder window is still running.
- An open pull request alone keeps nothing. Legacy betas of open pull requests, "testing wanted"
  builds with no tester, builds whose tester stayed silent after the reminder and superseded
  builds all go.
- A fresh alpha on top of the latest stable is built when someone asks to test.
- When a deleted build was offered in an issue or pull request, a new short marked comment there
  says it was removed and a fresh one is available on request.
- Each release run and the daily sweep check every alpha/beta tag (an issue search for the tag
  name, then the latest comments) and report the builds they kept, with issue and tester.
- `scripts/delete_shipped_prereleases.py` is unchanged: it handles only shipped builds; the rest
  is done by hand.

Rule text (since 2026-12-13): the shared playbook, `.agent/oss/topics/pruning.md`; this repository's steps are in `RELEASING.md`.
