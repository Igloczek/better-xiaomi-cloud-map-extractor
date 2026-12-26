# Adopt the shared OSS autopilot playbook

On 2026-12-13 the maintainer moved this project onto the shared playbook
([Igloczek/oss-autopilot](https://github.com/Igloczek/oss-autopilot) v1.0.0), vendored byte for byte as
`.agent/oss/` with this project's values in `.agent/oss.json`. One copy of the rules for issues,
alphas, releases, comms, closing, pruning and security now serves all of the maintainer's projects,
instead of each repository keeping its own drifting copy.

What changed here:

- `AGENTS.md` keeps only what is specific to this project (north star, compatibility, API surface,
  privacy, checks, map); the playbook wins on everything it covers.
- Issue and pull request replies come only from the `oss-issue` workflow through the issue ledger
  gate (`.agent/oss/bin/oss_issue.ts`), not from the old issue triage agent or build threads.
- New maintainer rules that apply to every project go upstream as a pull request to oss-autopilot,
  replacing the old practice of copying each instruction to the map card's `Chief of staff`.
- `verify` is `scripts/verify --ci`, not `--full`: the hassfest, HACS and minimum Home Assistant
  legs caught red CI that `--full` alone missed.
- `scripts/guard` is the regression guard before every alpha and release: the real-path tests plus
  a check that every changed integration line is covered.
- Release steps live in `RELEASING.md`, the project map in `docs/architecture.md`, the reporter
  answers in `docs/FAQ.md` (generated from `.agent/oss.json`).
- Markdown-only edits still go straight to `master` (the playbook leaves that to the project).
