# 2026-12-11: ask a helped reporter for a star, once

**Timing changed by [[2026-12-13-release-on-confirmation]]:** the ask is sent only in the last comment, with the live release, not at confirmation.

Maintainer rule. When we solved a user's problem (a fix, an answered question, a working
workaround), they confirmed it works and the fix is live in a stable release, check whether they already starred the repository
(`gh api repos/Igloczek/better-xiaomi-cloud-map-extractor/stargazers --paginate`). If not, the
last marked comment asks, in one short polite line, for a star if the project helped. If they
already starred it, just thank them.

Why: the project is completely free, and stars are the most visible public signal of its quality
and that it is actively maintained; they also help others find it.

Guardrails:
- At most once per user in this repository; check earlier agent comments first.
- Only in the last comment of the issue, together with "the release with your fix is live":
  never at confirmation time, in a fix pull request, an alpha request or before the fix is live.
- Help is never conditional on a star; no follow-ups or reminders about it.
- That comment links the exact release page, says how to update with direct links, and links the
  repository for the star; then the issue closes.

The rule lives in the shared playbook (since 2026-12-13): `.agent/oss/topics/standing-rules.md` (1) and `.agent/oss/topics/final-comment.md`.
