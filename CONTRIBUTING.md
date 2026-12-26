# Contributing

Thank you for your contribution! To submit changes, fork this repository and open a pull request
against `master`.

## Development setup

Install [uv](https://docs.astral.sh/uv/), then run `scripts/verify`. It builds `.venv` with Python
3.14 (matching `.python-version`) the way CI installs the test requirements, and rebuilds it whenever
they change:

```sh
uv python install 3.14
scripts/verify
```

The install runs twice: once to bring in Home Assistant, then within that Home Assistant's
`package_constraints.txt`. That file pins the libraries its integrations use (habluetooth, bleak and
the like). Without it they float to releases the test harness does not know, and every test errors
at setup. `scripts/verify --ci` builds `.venv-ha-min`, for the minimum Home Assistant, the same way.

Keep `requirements_test.txt` in step with `custom_components/better_xiaomi_cloud_map_extractor/manifest.json`.

## Local checks

Run this before every push (it needs [uv](https://docs.astral.sh/uv/) and Docker):

```sh
scripts/verify --ci   # everything CI checks: ruff, mypy and the tests on the latest and the
                      # oldest supported Home Assistant, hassfest and the HACS checks
```

The tests run on Home Assistant's own test plugin, `pytest-homeassistant`, pinned in
`requirements_test.txt` to the newest stable Home Assistant: `scripts/verify --ci` fails the latest
leg once a newer monthly release is out and warns on a newer patch, and Dependabot opens the bump
daily. When the pin is flagged, merge the bump first (Dependabot's pull request or your own, with any
fixes the new Home Assistant needs), then rebase your work on it. The minimum leg runs the version in
`hacs.json`, which predates that plugin, on `pytest-homeassistant-custom-component`
(`requirements_test_min.txt`). Import test helpers such as `MockConfigEntry` from
`tests/harness.py`, which works on both.

The integration may use only public Home Assistant API: `tests/test_private_homeassistant_api.py`
fails on private names and `restore_state` internals, and its allowlist takes a name only with the
documentation that makes it public.

Every bug fix starts with a failing test (red first) that reproduces the bug and closes the gap in
the test suite. See [`docs/architecture.md`](docs/architecture.md) for the project map, [`AGENTS.md`](AGENTS.md)
for the compatibility rules and checks, and [`RELEASING.md`](RELEASING.md) for releases.

## Privacy in fixtures and tests

Never commit real Xiaomi account credentials, `serviceToken`, `ssecurity`, `passToken`, device
tokens, IP addresses, MAC addresses, or personal map images. Scrub captured payloads first and store
reusable fixtures under `tests/fixtures/`.

## Adding or fixing a vacuum format

1. Read [`FORK.md`](FORK.md) and [`TRIAGE.md`](TRIAGE.md) to check existing differences and open
   model requests.
2. Add a scrubbed capture or synthetic fixture under `tests/fixtures/` and a failing `pytest` test
   in `tests/test_vacuum_<vendor>.py`.
3. Keep all LAN / `python-miio` calls and map parsing off Home Assistant's event loop (the test
   suite enforces blocking-call detection).
4. Record any intentional fork-only behaviour in [`FORK.md`](FORK.md) and
   [`.agents/skills/sync-upstream/fork-differences.md`](.agents/skills/sync-upstream/fork-differences.md).

## Reporting bugs with an AI agent

For bug reports, prefer the [`report-problem` skill](.agents/skills/report-problem/SKILL.md) and
[`docs/report-a-problem.md`](docs/report-a-problem.md) so diagnostics and logs arrive redacted and
ready to turn into a regression test.
