# 2026-12-13: issues close only when the reporter confirms, or the maintainer decides

**Superseded in part by [[2026-12-13-release-on-confirmation]]:** no weekly release and no betas from `master`; a confirmed fix ships in a stable release at once.

Maintainer rule, for this repository, the map card and the issue triage agent: "do NOT close any
issue except ones that make no sense (spam, off-topic, not about this project, duplicates).
There's no timed or auto closing for 'no repro', 'no reply', 'awaiting confirmation' or 'fixed
but unconfirmed'. An issue closes when the reporter confirms, or when Bartek decides."

Why: closing a report the reporter never confirmed tells them it is done while their setup may
still be broken; it is the same "all fixed now" pattern [[2026-12-13-alpha-before-merge-for-user-reports]]
exists to stop.

- Agents close an issue only when (a) it makes no sense here: spam, off-topic, not about this
  project, or a duplicate (not planned or duplicate, short marked comment); or (b) the reporter or
  another affected user confirmed it is solved: an answer once they say it worked, a code fix once
  they confirmed it and it shipped in a stable release. A confirmed fix only on `master` or in a
  pre-release stays open.
- A named or red-first test no longer allows closing; it only allows the firmer "this fixes it"
  wording.
- No reply: one reminder after about 7 days, then the issue stays open and the daily sweep lists
  it. Never close for no repro, no reply, stale, awaiting confirmation or fixed but unconfirmed.
- A stable release closes only shipped issues with a confirmation; the closing comment is the last
  comment ([[2026-12-13-release-on-confirmation]]): the release link, how to update, the
  confirmation, that a reply with a problem reopens it, and the star ask if due. Shipped but
  unconfirmed issues stay open with a comment asking to confirm.
- A Roborock-app-only question is answered and stays open until the reporter confirms (the
  triage end-to-end case now expects it open).
- No workflow closes or marks issues stale.

Rule text (since 2026-12-13): the shared playbook, `.agent/oss/topics/standing-rules.md` (7) and `.agent/oss/topics/closing.md`.
