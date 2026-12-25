# Issue triage: project facts

How issues are handled, replied to and closed is in the shared playbook
([triage](../.agent/oss/topics/triage.md), [comms](../.agent/oss/topics/comms.md),
[issue ledger](../.agent/oss/topics/issue-ledger.md)). This file adds only what is specific to
Better Xiaomi Cloud Map Extractor.

## Docs

- Users: [README.md](../README.md), [docs/FAQ.md](../docs/FAQ.md) (update, test builds, going back,
  what to attach, and the questions below), [docs/report-a-problem.md](../docs/report-a-problem.md).
- Behaviour and scope: [FORK.md](../FORK.md), [ROADMAP.md](../ROADMAP.md),
  [CHANGELOG.md](../CHANGELOG.md), [TRIAGE.md](../TRIAGE.md) (every open upstream item and its
  status). Releases: `gh release list -R Igloczek/better-xiaomi-cloud-map-extractor` (a version a
  user names may not exist).

## Scope

- **Roborock-app-only vacuums** are not in the Xiaomi cloud and cannot be read: point to Home
  Assistant's built-in Roborock integration ([FAQ](../docs/FAQ.md#roborock-app)).
- **The dashboard card** (room taps, overlays, zoom, rotation, tiles, card YAML) belongs to
  `Igloczek/lovelace-better-xiaomi-vacuum-map-card` ([FAQ](../docs/FAQ.md#map-card)).
- **Upstream items**: a user asking whether an issue of the original project is fixed here gets
  [#104](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/104) and its row in
  `TRIAGE.md`. Upstream is read-only: nothing is ever posted there.
- **#104** is the maintainer's tracker of upstream issues fixed in this fork; release runs add rows
  and mentions ([RELEASING.md](../RELEASING.md)). It is not a bug report.

## What to ask reporters for

- **Bugs:** the `health` part of the one-click **Download diagnostics** file first (Settings →
  Devices & services → Better Xiaomi Cloud Map Extractor → ⋮ → Download diagnostics). It holds the
  integration, Home Assistant and parser versions, vacuum model, configured, effective and detected
  map format, active repairs, and the always-on record of every update stage and recent failure.
  Never ask for the whole file in public: `device_data` in it holds the last map and room names. Ask
  for debug logs only when `health` alone does not answer the question.
- When reproducing needs their setup data, give them the `report-problem` prompt from
  `docs/report-a-problem.md`: their AI agent collects and redacts it.
- **Agent reports** carry `<!-- agent-report:v1 -->` in the body or a comment. Check one with
  `python3 scripts/agent-report/cli.py check <file>`; label a complete one `agent-report`, and ask
  for the missing fields of an incomplete one by name.
- **A new vacuum model:** its model id, the map format it was set up with, and `health`;
  `TRIAGE.md` says what each pending model needs (often a scrubbed map capture).

## Leaked secrets

Besides Home Assistant tokens, watch for real `serviceToken`, `ssecurity`, `psecurity`,
`passToken`, `clientSign`, 32-hex vacuum tokens, `enc_key`, passwords and signed map download URLs
(`last_used_url`). After the edit, tell the user to change their Xiaomi password (or reset the
token) to invalidate the leaked session.

## Reproducing

Use the local checks (`scripts/verify --changed`, or `.venv/bin/pytest tests/<file>`), the
integration source and the fixtures under `tests/` (the strict fake cloud `tests/fake_xiaomi.py`,
captured maps in `tests/fixtures/`). Never touch a user's Home Assistant, including the
maintainer's.

## Labels

`bug`, `enhancement`, `question`, `documentation`, `accessibility`, `agent-report`, `triaged`,
`duplicate`, `invalid`, `wontfix`, `help wanted`, `good first issue`, and `triage-test` for
fixtures the maintainer files to test triage.

## Testing issues

Issues opened to test pre-releases for several models (#10, #24, #29) stay open until their fix is
confirmed by a tester and shipped in a stable release. A confirmation for one model of a
multi-model issue still ships what is confirmed.
