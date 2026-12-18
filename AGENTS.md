# Agent guide

**The shared playbook in [`.agent/oss/`](.agent/oss/README.md) wins on everything it covers**:
autonomy and councils, `Chief of staff`, triage, comms, the issue ledger, alphas, releases,
closing, pruning, security, memory. It is vendored byte for byte: never edit it here. This
project's values are in `.agent/oss.json`; this file holds only what is specific to it.

## North star

A Home Assistant user's vacuum map just keeps working, and when it can't, Home Assistant tells them
exactly what to do, in one click. Nobody ever has to read logs. Priorities, in order
([ROADMAP.md](ROADMAP.md) is ranked by them):

1. Reliability of the cloud session and the map download.
2. Every failure actionable in the UI: reauth and Repairs, clear messages, never "Unknown error".
3. Drop-in from the original: installs side by side; the import keeps entity ids and dashboards.
4. Clear the upstream backlog ([TRIAGE.md](TRIAGE.md)).
5. Test-first, CI green.

Answer as soon as the cloud or map state is known (`Force map update`, config-flow checks): no
fixed waits. Config-flow screens, repair texts and errors get real care: plain and actionable.

## Fork and compatibility

- Hard fork of the unmaintained `PiotrMachowski/Home-Assistant-custom-components-Xiaomi-Cloud-Map-Extractor`
  (baseline v3.0.0-alpha-24, `688fe3e`; v2 frozen on `v2`). [FORK.md](FORK.md) holds the
  compatibility promise and differences; every **Active differences** row is a preservation
  criterion. Record each fork-only change there and in the
  [sync checklist](.agents/skills/sync-upstream/fork-differences.md); import upstream code with
  [`sync-upstream`](.agents/skills/sync-upstream/SKILL.md).
- Upstream is read-only: never push, comment, react or run workflows there
  ([note](.agent/knowledge/upstream-remote-is-push-disabled.md)). Its authors hear about fixes only
  in [#104](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/104)
  ([RELEASING.md](RELEASING.md)).
- Domain `better_xiaomi_cloud_map_extractor` installs next to `xiaomi_cloud_map_extractor`; the
  import (`migration.py`) keeps entity ids. Keep upstream's config entry keys and unique ids
  (`<device_id>_<entity domain>_<key>`). A new key adds a config entry migration
  (`VERSION`/`MINOR_VERSION`, `async_migrate_entry`) tested on an entry alpha-24 wrote.
- Never delete the original's entries or files, or change their data or options. Only exception:
  the import may disable (`disabled_by=user`) the original's entry for that vacuum after the user
  confirms the step that says so, then move its device and entities. Never take from an original
  entry that can still load.
- Out of scope: the dashboard card (`Igloczek/lovelace-better-xiaomi-vacuum-map-card`, the sister
  project) and Roborock-app-only vacuums (not in the Xiaomi cloud).

## Public API (council first: [autonomy](.agent/oss/topics/autonomy.md))

Config entry keys and options (config flow, options flow, v2 YAML), their values (such as
`used_map_api` map formats) and defaults; entities, unique ids, states and attributes and their
shapes (`rooms`, room ids, `calibration_points`, paths, zones, `map_name`, everything the card
reads); the diagnostics shape; services, events, and the rendered image the card draws over.

## Privacy

Logs, diagnostics and attachments can carry Xiaomi `serviceToken`, `ssecurity`, `passToken`,
device tokens, `enc_key`, signed map URLs, IPs, MACs and map images. Never put them in commits,
fixtures, notes or GitHub; scrub captures first. Code that logs or exports session data redacts it.
Every failure or silent fallback in the cloud session, connector or vendors records a
machine-readable reason (redacted primitives only) in `HealthRecorder` (`connector/health.py`), so
**Download diagnostics** explains it without debug logging.

## Checks

```sh
uv python install 3.14 && uv venv -p 3.14 --managed-python .venv && uv pip install -p .venv -r requirements_test.txt   # once
scripts/verify --changed     # ruff + mypy + tests related to changes vs origin/master
scripts/verify --ci          # before EVERY push: both Home Assistant legs, hassfest, HACS
scripts/guard <base>         # before every alpha (origin/master) and release (last stable tag)
```

- Only `verify: --ci passed` is green; `INCOMPLETE` (a skipped leg, or PyPI unreadable for the latest
  leg's freshness check) is not.
- Legs: latest runs the newest stable Home Assistant on its own `pytest-homeassistant`
  (`requirements_test.txt`); `--ci` fails it a monthly release behind and warns on a patch, and
  Dependabot opens the bump daily. When `--ci` flags the pin, bump it first (merge Dependabot's or
  your own pull request, with any fixes the new Home Assistant needs), then rebase the work on it. Minimum runs `hacs.json`'s version on `pytest-homeassistant-custom-component`
  (`requirements_test_min.txt`). Tests import the harness from `tests/harness.py`.
- Only public Home Assistant API: `tests/test_private_homeassistant_api.py` fails on private names and
  `restore_state` internals; its allowlist takes a name only with the documentation that makes it public.
- Fix type errors with narrowing or annotations, not ignores. Code may only use Home Assistant APIs
  of the minimum in `hacs.json`; raising it changes `hacs.json`, `requirements_test_min.txt` and the
  README together. Keep `requirements_test.txt` in step with `manifest.json`.
- Tests mock the Xiaomi cloud and the vacuum; never a real account, token, IP or map.
- Markdown-only edits go straight to `master` without a pull request; `README.md` runs
  `scripts/verify --ci` first (HACS reads it).
- Host: never `docker system df` (the rootless daemon); big scratch files go to `$TMPDIR`, not
  `/tmp`.

## Map

- Code: [docs/architecture.md](docs/architecture.md). Releases: [RELEASING.md](RELEASING.md).
- [FORK.md](FORK.md), [ROADMAP.md](ROADMAP.md), [TRIAGE.md](TRIAGE.md) (upstream backlog),
  [CHANGELOG.md](CHANGELOG.md), [CONTRIBUTING.md](CONTRIBUTING.md).
- Triage facts: [.github/triage.md](.github/triage.md); reporter answers: [docs/FAQ.md](docs/FAQ.md)
  (generated from `.agent/oss.json`).
- Memory: `.agent/knowledge/`, `.agent/decisions/` ([memory](.agent/oss/topics/memory.md)). The
  repository is public: no secrets, device ids or private data in notes.
