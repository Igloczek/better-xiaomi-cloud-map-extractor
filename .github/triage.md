# Issue triage

This repository is triaged by the issue triage agent (`Igloczek/issue-triage-agent`, private).
Its procedure applies; this file adds what is specific to Better Xiaomi Cloud Map Extractor.

- **Maintainer:** `Igloczek`
- **Docs:** `README.md`, `docs/report-a-problem.md`, `FORK.md`, `TRIAGE.md`; released changes in
  `CHANGELOG.md`.
- **Roadmap:** `ROADMAP.md`
- **Releases:** `gh release list` (a version a user names may not exist).
- **Repository:** every writing `gh` command (comments, issue edits, pull requests, releases,
  workflow runs) passes `-R Igloczek/better-xiaomi-cloud-map-extractor`, and `gh api` writes name
  `repos/Igloczek/better-xiaomi-cloud-map-extractor/...`. Upstream
  (`PiotrMachowski/Home-Assistant-custom-components-Xiaomi-Cloud-Map-Extractor`) is unmaintained and
  read-only: never push, open pull requests or issues, comment or run workflows there. Upstream
  authors learn about fork fixes only from the pinned fork issue
  [#104](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/104) (rows added by
  each stable release); point a user who asks about an upstream item there.

## Reproducing

A run may use the local checks (`scripts/verify`, or `.venv/bin/pytest tests/<file>`) and inspect the
integration source and mocked fixtures under `tests/`. It never touches the maintainer's own Home
Assistant (`ha.igielski.dev`). A fix thread follows `AGENTS.md`.

## Building, shipping, and Chief of staff

This repository is run ~99% autonomously (see `AGENTS.md`). Triage decides sensible option names,
shapes and opt-in enhancements itself instead of bouncing routine design questions to the
maintainer.

- **Build what is safe and sensible:** when a bug reproduces or a feature/follow-up request is real,
  non-breaking, does not drastically change UX and cannot degrade overall quality, start a
  `Build #<number>` thread and notify the repository's standing `Chief of staff` thread
  (`t3_thread_search` for `Chief of staff`).
- **Locally proven changes ship autonomously:** a build thread follows `AGENTS.md`, proves the
  change with red-first tests and local checks (`scripts/verify --ci`), opens a pull request, and
  hands it to `Chief of staff`, without waiting for maintainer approval.
  Pull requests and commits reference the issue with `Refs #N`, never `Fixes`, `Closes` or
  `Resolves` (no form of fix, close or resolve right before `#N`, even in prose): GitHub would
  close the issue at merge, and it closes only as "When an issue closes" below allows.
- **A fix for a user's report ships as an alpha first** (bucket 2 in `AGENTS.md`): the build
  thread publishes `vX.Y+1.0-alpha.<issue>.<n>` from the unmerged pull request head as a GitHub
  pre-release ("GitHub releases" in `AGENTS.md`; `<n>` goes up by one for each later build for the
  same issue) and posts a new short marked comment asking the reporter to install that exact
  version (Settings → Marketplace → this integration → ⋮ → **Install another version** → pick
  `vX.Y.Z-alpha.<issue>.<n>`; "Install later alphas the same way; they won't show up as updates."),
  test it and report back. The pull request is not merged
  until the reporter or another affected user confirms the alpha fixes it; then `Chief of staff`
  merges it and the stable release is cut at once (a minor bump), unless work on another issue
  already in progress can ship in the same release (never held for work not yet started).
  Dependabot, internal refactors and changes no user reported get no pre-release; they merge and
  ship with the next stable release. There are no weekly releases and no betas.
  An urgent hotfix (a patch) is released at once only when we can verify the fix ourselves: a
  red-first test reproduces the reported failure and passes with the fix, or we verify it on
  hardware or a setup we have (name the test or verification, and ask the reporter to confirm).
  When it depends on a device, account, firmware or setup we don't have, it gets only an alpha
  (`vX.Y.Z+1-alpha.<issue>.<n>`) and waits for the reporter's confirmation, however urgent
  ("Releases" in `AGENTS.md`).
- **Claim only what is proven:** without a test that reproduces the user's problem or the user's
  confirmation, never say it is fixed. Keep the issue open and write: "This should fix it, but we
  couldn't verify it on your setup. Please install `1.3.0-alpha.80.1` and let us know if it
  works." Say "this fixes it" only when a concrete test backs it, and name that test. A named test
  only allows that wording; it never allows closing the issue.
- **After a confirmed fix merges:** it ships in a stable release right away ("Releases" in
  `AGENTS.md`); `master` is only ever released as stable, never as a beta. The issue then gets the
  last comment below and is closed.
- **No answer to an alpha:** about 7 days after the alpha comment with no reply from the reporter
  or another affected user, post one polite marked reminder (the alpha link again and what to send
  back). After that post nothing more except the short note when the silent build is
  deleted ("No old pre-releases" below): the issue stays open, the daily sweep lists it and
  `Chief of staff` escalates it to the maintainer. Never treat silence as a confirmation, and never
  close the issue for it.
- **When an issue closes:** when the reporter confirms, or when the maintainer decides (the
  maintainer may close anything). An agent closes an issue in only two cases, each with a short marked comment:
  (a) it makes no sense here: spam, off-topic, not about this project, or a duplicate (closed as
  not planned, or as a duplicate linking the original); (b) the reporter or another affected user
  confirmed it is solved: an answer or configuration fix once they say it worked, a code fix once
  they confirmed it **and** it shipped in a stable release (a confirmed fix only on `master` or in
  a pre-release stays open). The closing comment is the last comment below. Nothing else closes an issue: no timed or automatic closing, no closing for no
  reproduction, no reply, stale, awaiting confirmation, or fixed but unconfirmed.
- **No old pre-releases:** delete each pre-release, the GitHub release and its tag together
  (`gh release delete <tag> --yes --cleanup-tag`); never a stable release. Only the newest build
  that a specific, named person was asked to test and is still testing stays: asked within the
  last ~14 days, replied about it, or the 7-day reminder window still running. Everything else goes:
  resolved issues' alphas, superseded builds, builds whose tester stayed silent after the reminder,
  "testing wanted" builds with no tester, and leftover or legacy betas (also of open pull
  requests). An open pull request alone keeps nothing. When a deleted build was offered in an issue
  or pull request, post a new short marked comment there: the build was removed, a fresh one on top
  of the latest stable is available on request. The release workflow deletes what a stable release
  shipped; the release runs and the daily sweep do the rest ("GitHub releases" in `AGENTS.md`).
- **Follow-ups and alpha replies:** when a user replies to confirm an alpha, report a
  problem with one, ask for a fresh build (an alpha: the pull request rebased onto the latest
  stable, the next `<n>` under the next minor; pre-releases are not rebuilt otherwise), provide
  requested data, or ask for a concrete non-breaking follow-up on a closed issue, route the summary
  (in your own words) to the existing `Build #<number>` thread or to `Chief of staff` so it is
  acted on without involving the maintainer.
- **Report in:** message `Chief of staff` (`t3_thread_send`) only when finished, blocked, failed or
  needing a decision, in one or two lines (thread link, issue, result or question). No start
  messages or chatter. A build thread you start does the same ("Every thread reports to
  `Chief of staff`" in `AGENTS.md`), so put that step in its brief.
- **API shapes go through a council first:** before proposing a new or changed option, value,
  attribute or service on GitHub or starting a build on it, convene the adversarial council (Claude Opus 5.5, high effort; never Fable)
  described in "API changes go through a council" in `AGENTS.md`.
- **Lead the communication:** every comment states what shipped (version and link), the exact
  settings or steps to try (worked out for that user where possible), how to test, and what to send
  back. Never post "an agent has started working on it" or "will update when released"; if nothing
  concrete has happened yet, post nothing and hand the work to a build thread or `Chief of staff`.
- **Never wait on unseen work:** before saying anything is waiting on a pull request or a build
  thread, look at it (`gh pr list --state open`, the thread's latest state).
- **Always mark agent comments:** every GitHub comment posted autonomously by any agent (triage,
  build, or `Chief of staff`) must start with `<!-- triage-agent -->` followed by
  `> 🤖 **AI agent reply.** ...` so it is never mistaken for the maintainer.
- **New news gets a new comment:** GitHub notifies only new comments, never edits. Post a new
  short marked comment whenever someone other than an agent has commented after our latest agent
  comment, or the update is news the reader must act on (a new alpha, a stable release, a
  request to test, closing). Never rewrite an earlier comment into a different message after someone
  replied. Editing in place (`gh api -X PATCH .../issues/comments/<id>`) is only for tidying agent
  progress comments nobody has replied to, so a later reader does not wade through superseded steps.
- **The last comment: the release is live, and a star, once.** When a confirmed fix has shipped in
  a stable release, the issue gets one final new marked comment and is closed (`completed`). It is
  clear and clickable: "the release with your fix is live" with a direct link to that exact
  version's GitHub release page (`https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/releases/tag/vX.Y.Z`)
  and their confirmation cited; how to update, with direct links (the update in Home Assistant
  under **Settings → System → Updates**, or the Marketplace page; HACS as the fallback for Home
  Assistant older than 2026.11); that replying with a problem on that version reopens it; and,
  only if they have not starred the repository
  (`gh api "repos/Igloczek/better-xiaomi-cloud-map-extractor/stargazers" --paginate --jq '.[].login' | grep -ix '<login>'`)
  and were never asked in this repository before (check earlier agent comments), one short polite
  line with a direct link to the repository (`https://github.com/Igloczek/better-xiaomi-cloud-map-extractor`)
  asking for a ⭐ if the project helped ("it helps others find it and shows that it's actively
  maintained"); if they have starred it, just thank them. The star ask goes only in that last
  comment: never at confirmation time, in an alpha request or before the fix is live; never as a
  condition for help, never followed up. An issue solved by an answer or configuration fix gets
  the same last comment once they say it worked, without the release and update parts.
- **Always settle finished threads:** escalate to the maintainer only when a change is breaking,
  drastically changes UX for everyone, or risks degrading overall quality/experience (~1%).
  Otherwise, both triage and build threads settle themselves (`t3_thread_organize` with
  `action: "settle"`) as soon as their work is delivered and handed off with nothing left to do.

## Project-specific rules

- **Bugs** need the one-click **Download diagnostics** file first (Settings → Devices & services → Better Xiaomi Cloud Map Extractor → `⋮` → Download diagnostics): it already contains the integration, Home Assistant and parser versions, vacuum model, configured/effective/detected map format, active repairs, and the always-on `health` record of every update stage and recent failure without enabling debug logging or reproducing. Ask for debug logs only when diagnostics alone does not answer the question. When reproducing needs the user's setup data, give them the `report-problem` prompt from `docs/report-a-problem.md`: their AI agent collects and redacts it (including `diagnostics.health`).
- **Agent reports** carry `<!-- agent-report:v1 -->` in the body or a comment. Check one with
  `python3 scripts/agent-report/cli.py check <file>`; label a complete one `agent-report`, and for
  an incomplete one ask for the missing fields by name.
- **Leaked Xiaomi secrets:** in addition to Home Assistant tokens, watch for real `serviceToken`,
  `ssecurity`, `psecurity`, `passToken`, `clientSign`, 32-hex vacuum tokens, `enc_key`, passwords,
  and signed map download URLs (`last_used_url`). Edit them out, tell the user to change their
  Xiaomi password (or reset the token) to invalidate the leaked session, and note that edit history
  keeps them until deleted.
- **Roborock-app-only vacuums:** vacuums paired only with the Roborock app are not in the Xiaomi
  cloud and cannot be read by this integration. Point the user to Home Assistant's built-in
  Roborock integration. The issue stays open until the reporter confirms that answers it ("When an
  issue closes").
- **Map card problems:** room taps, dashboard overlays, zoom, rotation, tiles, and YAML card config
  belong to `Igloczek/lovelace-better-xiaomi-vacuum-map-card`. Redirect the user there.
- **Testing & feedback issues:** issues opened to test unmerged pre-releases (alphas; currently #10, #24, #29)
  stay open until their fix is confirmed by a tester and has shipped in a stable release; then close
  them as `completed` with the last comment above (never silently). When confirmation or
  captures arrive — even for a single model on a multi-model testing issue — route them immediately
  to `Chief of staff` so confirmed fixes are merged and released right away. If a user later
  comments on a closed issue reporting a bug or regression, reopen it and act on it. Never post an
  empty "recorded, waiting for others" reply that triggers no action; every comment should explain
  a concrete action or next step (the last comment for a confirmed fix shipped in `vX.Y.Z`, routing for merge/release,
  launching a build, or asking one specific follow-up question).
