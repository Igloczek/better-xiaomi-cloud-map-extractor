# 2026-12-11: ask a helped reporter for a star, once

Maintainer rule. When we solved a user's problem (a fix, an answered question, a working
workaround) and they confirm it works, check whether they already starred the repository
(`gh api repos/Igloczek/better-xiaomi-cloud-map-extractor/stargazers --paginate`). If not, the
marked thank-you reply asks, in one short polite line, for a star if the project helped. If they
already starred it, just thank them.

Why: the project is completely free, and stars are the most visible public signal of its quality
and that it is actively maintained; they also help others find it.

Guardrails:
- At most once per user in this repository; check earlier agent comments first.
- Only after the user confirms success: never in a fix pull request, a beta announcement or
  before confirmation.
- Help is never conditional on a star; no follow-ups or reminders about it.
- A stable release's "Fixed in vX.Y.Z" closing comment may carry the ask when the reporter
  already confirmed the fix, still only once per user.

The rule lives in `AGENTS.md` ("Releases") and `.github/triage.md`.
