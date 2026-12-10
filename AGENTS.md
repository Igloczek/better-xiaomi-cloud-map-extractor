# Agent guide

## North star and autonomy

A Home Assistant user's vacuum map just keeps working, and when it can't, Home Assistant tells them exactly what to do, in one click. Nobody ever has to read logs.

This is a Home Assistant custom integration, not a nuclear plant: in the worst case someone checks their vacuum in the Xiaomi Home app or rolls back a version. The maintainer does not know every vacuum model, does not own every device or region, and does not want to study every routine user request.

**Default to 99% automation.** Agents own decisions, implementation, pull request review, merging and releases, steered by the **Chief of staff**, on their own — without asking the maintainer — as long as a change:

1. **is not breaking** (existing config entries, entity IDs, dashboards, migrations and workflows keep working unchanged),
2. **does not drastically change UX** for existing users (opt-in options or clear, non-disruptive refinements), and
3. **cannot make the overall experience or quality worse** (proven by red-first tests and full local checks; no brittle hacks, leaked secrets or bloat).

Priorities, in order:

1. **Reliability** of the cloud session and the map download.
2. **Every failure actionable in the UI:** re-authentication and repairs, clear messages, never "Unknown error".
3. **Drop-in from the original:** the new domain installs side by side, and the import keeps entity ids and dashboards.
4. **Clear the upstream backlog.**
5. **Test-first, CI green.**

When two pieces of work compete, the one higher on this list goes first. [`ROADMAP.md`](ROADMAP.md) is ranked by it.

- **Answer as soon as the data allows, with no fixed waits.** Return results (such as `Force map update`, config-flow checks, and status updates) as soon as the cloud or map state is known — never pad with artificial delays or unnecessary work when the answer is already known.
- **Don't rush user-facing craft.** Every config-flow screen, repair message, error text, and release note gets real care: clear, plain language, actionable, and never generic or sloppy.

## Chief of staff

A standing pinned thread titled `Chief of staff` owns day-to-day delivery for this repository, backed by a daily scheduled sweep (`Chief of staff (daily sweep)`). It makes sure the job gets done; it does not do the job itself. It watches `master` CI after every push and release (never treating a red check as harmless) and delegates each fix, reviews and merges open pull requests, decides on feature and follow-up proposals, launches and steers `Build #N` threads (without waiting idly on silent reporters when a problem can already be investigated or proven locally), gets confirmed fixes merged and their pre-releases out immediately instead of stalling for every other model, has pre-release beta feedback followed up, revives any failed triage runs, has a hotfix released when one is needed and checks the result of the weekly release run, has `ROADMAP.md` kept current and fixed issues closed with clear explanations by delegated threads, and settles completed threads.

- **`Chief of staff` delegates every hands-on task.** It writes no code or docs (not even edits to `AGENTS.md`), does no release work (changelog, tag, release notes, asset check), posts no GitHub comments, fixes no CI, and runs no investigation or council itself. Each such task, including weekly runs, reviews, builds and workers, runs in its own top-level thread (`thread_launch` with a worktree, or a scheduled task), never as a `delegate_task` child of `Chief of staff`: stopping that thread kills its children. Every brief includes the report-in step below.
- **What `Chief of staff` keeps:** reading threads, pull requests, CI and issues; deciding; briefing and steering threads; reviewing hand-offs and each pull request's design and diff; merging a reviewed pull request whose checks pass; settling threads; talking to the maintainer and to the sister project's `Chief of staff`.

- Triage and build threads hand ready pull requests, reporter beta confirmations and design calls to `Chief of staff` (`t3_thread_search` for `Chief of staff`), not to the maintainer.
- `Chief of staff` only escalates to the maintainer for the ~1% calls under "Who decides what ships". Routine merges, opt-in options and releases do not ask for approval.
- **Every thread reports to `Chief of staff` only when it matters; it monitors them.** Each `Triage #N`, `Build #N`, worker and sweep thread messages `Chief of staff` (`t3_thread_send`) only when it is finished, blocked, failed or needs a decision, in one or two lines (thread link, issue or PR, result or question; the council record for an API change). No start messages, acknowledgements or chatter; keep token use low. `Chief of staff` keeps `t3_thread_wait` on the threads it is following so their end wakes it (no polling), and acts on what it sees: it steers drift from these rules (including an API change without a council), stops duplicated work, merges what is ready, revives a failed thread and settles a finished one. Before launching any work (a council, a build, a fix), it reads the current threads. Every brief that creates a thread includes this report-in step.
- **Check in on long builds.** `Chief of staff` reads any build thread still running after about 30–35 minutes and steers it or stops wasted work, instead of waiting for it to finish.
- **Sync every maintainer instruction with the sister project.** The `Chief of staff` of the Better Xiaomi Vacuum Map Card (`Igloczek/lovelace-better-xiaomi-vacuum-map-card`) runs that project under the same rules. **Never reuse a hardcoded, cached, or remembered thread ID for the sister `Chief of staff`** (threads can be migrated across fleet machines or replaced): always locate the live, unsettled (`settled: false`) `Chief of staff` thread for `Igloczek/lovelace-better-xiaomi-vacuum-map-card` across both the local environment and every reachable linked environment (`t3_environment_links` → `t3_project_list` + `t3_thread_list` with `settled: false` and `titleContains: "Chief of staff"`), and pass its `environmentId` and `threadId` to `t3_thread_send`. Never send to a settled thread. Whenever the maintainer gives either Chief of staff a new rule, correction or way of working, that Chief of staff sends it to the other in the same turn, unprompted (`t3_thread_send`): the instruction in his words, what changed (commit SHAs, scheduled-task changes) and what the other must do. The other adopts it and replies with its own commits. The maintainer never has to say "send this to the other one" or check that it arrived. Only project-specific instructions stay local.
- **Never wait on a PR you haven't looked at.** Before ending any turn, and before saying you are waiting for something, run `gh pr list --state open` and read the latest state of every thread and issue you depend on. A ready pull request is reviewed and merged in that turn, then ships as a pre-release and in the next Friday release. Don't rely on hand-off messages arriving: a build thread that settles on hand-off drops out of the open-thread view. An open pull request's pre-release is not rebased or republished after a new stable release: its beta stays as is, so testers are not chased with rebuilds nobody asked for. A fresh beta (the pull request rebased onto the latest stable, numbered as the next minor's `-beta.N` above it) is built only when a tester or the maintainer asks for one.
- **Lead the communication.** Every message to a reporter, a build thread or the maintainer states the concrete result and the next step: what shipped (version and link); the exact settings or steps to try, with values worked out for that user where possible instead of making them guess; how to test; and what to send back (screenshots, values, logs). "An agent has started working on it" or "will update when released" is not a comment: if nothing concrete has happened yet, post nothing and ship first. Never merge or ship an external contributor's pull request silently: always post a marked (`<!-- triage-agent -->` + `> 🤖 **AI agent reply.**`) comment thanking the contributor and stating what happened (merged, with the pre-release link and the Friday it ships as stable, or shipped in `vX.Y.Z` with the release link).

## Fork relationship

- This repository is Igloczek's hard fork of `PiotrMachowski/Home-Assistant-custom-components-Xiaomi-Cloud-Map-Extractor`, published as **Better Xiaomi Cloud Map Extractor**. Upstream is abandoned; its v3 line (`dev_extracted_libraries` at `688fe3e`, released as v3.0.0-alpha-24) is the baseline, and the legacy v2 line is frozen on the `v2` branch.
- [`FORK.md`](FORK.md) holds the compatibility promise, the differences from upstream and the import rules. Read it before changing fork-specific behaviour or importing upstream code. Every row under **Active differences** is a preservation criterion.
- Add every intentional fork-only feature or fix to `FORK.md` with what it changes and why, and add it to the [sync checklist](.agents/skills/sync-upstream/fork-differences.md).
- [`ROADMAP.md`](ROADMAP.md) holds planned work and postponed items, [`TRIAGE.md`](TRIAGE.md) the classification of every open upstream issue and pull request; [`CHANGELOG.md`](CHANGELOG.md) holds released changes. Do not keep a record of completed work in a standing document.
- Standing documents (`FORK.md`, the sync checklist, `ROADMAP.md`, `CHANGELOG.md`, `TRIAGE.md`, `README.md`, `docs/`) record what changed and why, never how it was decided: no reviewer models, council runs, round counts or agent process. That record belongs in the pull request hand-off to `Chief of staff`.
- To import an upstream commit or open upstream pull request, follow [`.agents/skills/sync-upstream/SKILL.md`](.agents/skills/sync-upstream/SKILL.md).
- **Upstream is unmaintained and read-only for us.** Never push a branch or tag to it, open or edit a pull request or issue, comment, react, or run or re-run any workflow on `PiotrMachowski/Home-Assistant-custom-components-Xiaomi-Cloud-Map-Extractor`: each one notifies the maintainer. We only fetch from it. The shared git config sets `remote.upstream.pushurl` to `DISABLED-upstream-is-unmaintained`; never change it.
- **Telling upstream authors about a fix happens only in our pinned issue [Upstream issues fixed in this fork](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/104).** It has one table row per upstream issue or pull request a **stable** fork release fixes: the full upstream URL (which leaves a backlink upstream), the problem in a few words, the fork release link and the upstream `@author`. It is the only channel for this; nothing is ever posted upstream. GitHub notifies only mentions that are posted, not edited in, so new authors are @-mentioned in a new comment on that issue, never by editing the body.
- **Every `gh` command that writes passes `-R Igloczek/better-xiaomi-cloud-map-extractor`** (`gh pr create`, `gh pr merge`, `gh pr comment`, `gh issue comment`/`edit`/`close`, `gh release create`/`delete`, `gh workflow run`, `gh run rerun`), and every `gh api` write names `repos/Igloczek/better-xiaomi-cloud-map-extractor/...`. Never rely on `gh repo set-default` or the remote `gh` guesses: with an `upstream` remote it can pick upstream. After creating a pull request, check its URL is on the fork.
- The issue tracker is triaged by the issue triage agent (`Igloczek/issue-triage-agent`, private): a T3 webhook task on agents-workhorse-02 runs its procedure for each new issue or comment, one thread per issue. What it needs to know about this project is in [`.github/triage.md`](.github/triage.md), and this project's end-to-end cases are in `.github/triage-e2e/`. No workflow comments on or edits issues; `.github/workflows/triage-e2e-file.yml` only files `triage-test` issues for that project's end-to-end test.

## Compatibility

The fork's domain is `better_xiaomi_cloud_map_extractor`, so it installs next to the original `xiaomi_cloud_map_extractor`. Users switch with the import in `migration.py` (FORK.md "Compatibility"), which keeps their entity ids. Keep upstream's config entry keys and entity unique ids (`<device_id>_<entity domain>_<key>`): the import relies on them. A change that needs a new key adds a config entry migration (`VERSION`/`MINOR_VERSION` and `async_migrate_entry`) with a test that loads an entry written by v3.0.0-alpha-24 (`688fe3e`). Never delete the original integration's entries or files, and never change their data or options. The one exception: the import may disable (`disabled_by=user`, reversible) the original's entry for the vacuum being imported, only after the user confirms the step that says so, and then move that entry's device and entities. Never take anything from an original entry that can still load it (enabled, with the original installed).

## Project map

- Home Assistant custom integration in `custom_components/better_xiaomi_cloud_map_extractor/`.
- Setup and config: `__init__.py` (entry → `XiaomiCloudMapExtractorConnectorConfiguration`), `options_flow.py`.
- Config flow: `config_flow.py` registers the one handler, composed of the step modules in `flow/`: `login.py` (menu, credentials, captcha, two-factor, QR), `reauth.py`, `original.py` (import from the original integration and from YAML), `vacuum.py` (device list, vacuum selection, `confirm_data`, entry creation), `errors.py` (form error for a failure), `base.py` (state the steps share). Moved code keeps logging under the `config_flow` logger.
- v2 YAML: `legacy_schema.py` (keys and schema), `legacy.py` (deprecation issue and conversion into an entry).
- Repairs: `issues.py` counts update outcomes and raises or clears issues (logs under `repairs`); `repairs.py` holds their fix flows. The original's leftover v2 YAML: `original_yaml.py` (instruction-only issue; never edits user YAML files).
- Map update: `connector/__init__.py` (`XiaomiCloudMapExtractorConnector`: the download and map status), `connector/update_policy.py` (`MapUpdatePolicy`: when to download, a pure policy on a monotonic clock), `connector/cloud_session.py` (keeps the cloud session working: passToken renewal, throttled password login, storing new sessions; `CloudSession.call` runs a cloud call and recovers a rejected session once, for the map update and, with `StoredSessionOnly`, the Repairs vacuum lookup), `connector/platforms.py` (map format → vendor class).
- Runtime: `coordinator.py` maps connector exceptions to `ConfigEntryAuthFailed` (reauth) or `UpdateFailed` (retry); entities in `image.py`, `camera.py`, `sensor.py`, `binary_sensor.py`, `button.py`, `switch.py`.
- Cloud access: `connector/xiaomi_cloud/connector.py` (`XiaomiCloudConnector`, the one object callers use, `to_config`/`from_config`) a facade over parts that share one `XiaomiCloudSession` from `session.py` (session data, stored config, `login_attempt`, and `request`/`request_json`, the one path every request to Xiaomi takes: network error or outage versus answer, Xiaomi's JSON object versus anything else): `login_credentials.py` (password login, captcha), `login_two_factor.py` (identity verification), `login_qr.py`, `renewal.py` (passToken), `devices.py` (homes and devices per region), `api.py` (RC4 encrypted calls and file downloads, returning `ApiReply`/`FileDownload`) and `network.py` (outage versus refusal). `utils.passport_json` is the one parser of account answers. All log under the `connector.xiaomi_cloud.connector` logger. The session is persisted per MAC by `store.py`.
- Vendors: `connector/vacuums/vacuum_*.py` download the map; parsing and drawing live in the external `vacuum-map-parser-*` packages pinned in `manifest.json`.
- Agent problem reporting: [`.agents/skills/report-problem/SKILL.md`](.agents/skills/report-problem/SKILL.md) (procedure for users' AI agents), `scripts/agent-report/` (zero-dependency Python 3 collector, redactor, renderer and validator, tested by `tests/test_agent_report.py`), [`docs/report-a-problem.md`](docs/report-a-problem.md) and `.github/ISSUE_TEMPLATE/agent_report.yml`.

## Fixes are for every user

- Fix problems in the integration, for every supported vacuum and region. A report from one user's vacuum is a sample of a general bug: find the general cause and check the other vendors and flows for it.
- Never create or change scripts, automations, helpers or Home Assistant configuration in a user's Home Assistant (including the maintainer's `ha.igielski.dev`) to work around an integration bug.
- When a vacuum or cloud protocol cannot do what a feature needs, say so and surface it clearly in the UI or document the limitation; do not ship a per-installation workaround as the fix.

## Local checks

```sh
uv python install 3.14 && uv venv -p 3.14 --managed-python .venv && uv pip install -p .venv -r requirements_test.txt   # once
scripts/verify --changed   # ruff + the tests related to changes vs origin/master
scripts/verify             # before pushing (same as --full): ruff + the whole suite, exactly what CI runs
```

- `scripts/verify` is the one entrypoint, locally and in CI (`.github/workflows/tests.yml` runs `scripts/verify --full`). It uses `.venv/bin` tools when present, runs pytest on xdist workers (`-n auto`; `VERIFY_WORKERS=0` for serial, `VERIFY_BASE=<ref>` for a stacked branch, extra pytest args after `--`) and puts pytest's temporary files in a private `/dev/shm` directory it removes afterwards, also on SIGINT/SIGTERM/SIGHUP (`VERIFY_SHM=0` keeps your `TMPDIR`).
- `--changed` diffs committed, staged, unstaged and untracked files against `origin/master`. A changed `tests/test_*.py` runs itself; scripts and docs run the tests that name them (`scripts/agent-report/`, `CHANGELOG.md`, `.agents/skills/report-problem/SKILL.md`); other docs run lint only. Anything under `custom_components/`, test helpers and fixtures, `pyproject.toml`, `requirements_test.txt`, `.python-version`, `tests.yml` and `scripts/verify` run the full suite: most tests reach an integration module only through Home Assistant setup and config flows, never by name, so no file mapping can pick them safely. Its mapping is tested in `tests/test_verify_script.py`.
- CI runs the suite twice: on the latest Home Assistant (`requirements_test.txt`) and on the oldest supported one, `hacs.json` `homeassistant` (`requirements_test_min.txt`, which also says why that version), and prints a coverage summary. Code may only use Home Assistant APIs that minimum has; raising it is a deliberate change of `hacs.json`, `requirements_test_min.txt` and the README together (`tests/test_minimum_homeassistant.py`).
- While iterating on integration code, run the affected test files or a `-k` selection directly (`.venv/bin/pytest tests/test_x.py`), then `scripts/verify` before pushing.
- The suite (~1000 tests) is bound by Home Assistant's per-test fixture setup, not by single slow tests: xdist roughly halves wall time; each worker costs several seconds to boot, so small `--changed` selections run serially.

- Tests use `pytest-homeassistant-custom-component`; the Xiaomi cloud and the vacuum are always mocked (`tests/conftest.py`). Never put a real account, token, IP or map in a fixture; scrub captured data first.
- Keep `requirements_test.txt` in step with `manifest.json` requirements; bump the pinned harness to follow Home Assistant releases.
- Set up the venv once and reuse it. Use uv's managed Python as above: this host's system Python lacks the headers `netifaces` needs. Don't spend time fighting the environment.
- Squash or rebase first, then do one final full run (`scripts/verify`) on the exact head you push.
- Don't re-run after a later squash, rebase or amend that leaves the tested code unchanged: `git diff --stat <tested-sha>..HEAD -- custom_components tests requirements_test.txt pyproject.toml scripts/verify` is empty (this covers `manifest.json`). Keep the earlier results and cite the tested SHA in the hand-off.
- **Markdown-only edits go straight to `master`.** Changes that touch only markdown/docs files (`*.md`, such as `AGENTS.md`, `ROADMAP.md`, `FORK.md`, `README.md`, `.github/triage.md`) are pushed directly to `master` — do not open a pull request and do not run tests for markdown-only edits.
- A known flaky test that is already being fixed on its own: re-run it once and name it in the hand-off. Don't loop the full suite.
- CI (`.github/workflows/tests.yml`, `hacs.yaml`, `hassfest.yaml`) runs on every push and pull request to `master`. `pyproject.toml` enforces Home Assistant Core's correctness, async, logging, deprecation and Bandit security Ruff rules (`S102`..`S609`, `ASYNC`, `G`, `LOG`, `RUF012`, `TRY400`, etc.). For deeper Home Assistant architecture audits, consult `home-assistant/core`'s official skills (`ha-integration-knowledge`, `ha-review`, `ha-quality-scale-verify`) and `pylint-home-assistant`.
- When a GitHub UI action is blocked by API permissions (such as re-requesting a review on an external repository), use the built-in browser (`preview_*`, already logged into GitHub) directly instead of asking the maintainer to click it.

## Every bug improves the test suite

A bug that reached a user is also a bug in the test suite: the suite let it through. Fix both, so the suite grows with every bug and the same class of problem cannot come back.

- **Red first.** Before fixing, write a test that reproduces the bug and fails on the current code. Run it against the unfixed code and see it fail, then fix and see it pass. A test that was never red proves nothing.
- **Find the gap, not only the case.** Ask why the suite missed it and close that gap for the whole class: a mock that answers more politely than the real Xiaomi cloud, a flow step never driven to the end, a config entry shape only older versions write, a vendor map never fed through the parser. Extend the fixtures and helpers so every later test gets the coverage too.
- **Test where the bug lives.** Flow and setup behaviour through Home Assistant (`hass.config_entries.flow`, `async_setup`); cloud protocol handling at the connector with recorded, scrubbed responses; map parsing with a captured map file. A bug that crossed levels gets a test at each.
- **Keep fixtures real.** When a user's report shows a response, model, or map the fixtures lack, add a scrubbed copy under `tests/fixtures/` so it stays covered.
- **Report what testing turns up.** Fix extra problems when they are in scope; otherwise name them to the maintainer instead of fixing them silently or leaving them unmentioned.
- **Never weaken the suite to pass.** Do not delete, loosen or skip a test to make a change pass. A flaky test is a bug of its own.
- **Record every failure path in the health record.** No failure or silent fallback path in the cloud session, connector, or vendor classes may be dropped without recording a machine-readable reason (and redacted primitive detail, never secrets, identifiers, URLs, or raw exception strings) in `HealthRecorder` (`connector/health.py`), so one-click Download diagnostics explains what happened without enabling debug logging.
- In the hand-off or report, name the test that was red before the fix and the gap in the suite it closes.

## API changes go through a council

The integration's API is everything users, dashboards and the map card write or depend on: config entry keys and options (config flow, options flow, v2 YAML), their accepted values (such as the `used_map_api` map formats) and defaults; entities, their unique ids, states and attributes and the shapes of those attributes (`rooms`, room ids, `calibration_points`, paths, zones, `map_name`, diagnostics and the attributes the card reads); services and their schemas; events; and the rendered image the card draws over. An API lives for years and cannot be taken back without breaking someone, so no API shape ships on one agent's judgement. No cheap, dirty, lazy or sloppy additions: an option bolted on beside a similar one, a magic value, one more top-level key where an existing structure should grow, an attribute whose meaning changes for some models only, or a shape that only fits the one issue that asked for it.

- **Any agent that adds or changes the API convenes a council before building it**, whether it is triage proposing a shape, a build thread or the sweep. `Chief of staff` does not run a council itself: it delegates the design and its council to a new thread. It spawns Claude Opus 5.5 at high effort as an **adversarial reviewer**: `delegate_task` with `target: {providerInstanceId: "claudeAgent", model: "claude-opus-5-5", options: {effort: "high"}}` and `role: "review"`. Never use Fable for councils. Brief it with the problem, the user's request, the code and the existing options and attributes around it (and what the map card does with them). Don't send your conclusion: the reviewer forms its own view first.
- **Debate it thoroughly.** The reviewer attacks the proposal: consistency with the existing options, upstream and the card; how it composes with neighbouring options; edge cases; naming; discoverability; a future second or third request in the same area; migration and what a user would get wrong. Answer each objection or change the design, and send the revised design back to the same reviewer for another round. Stop only when the reviewer has no remaining objection that holds. When the two of you cannot agree, the question goes to the maintainer as a bucket 3 decision.
- **Nothing reaches users before the council.** Don't post an API shape on GitHub, start a build on it, publish a pre-release of it or merge it before the council has agreed. A pull request that adds or changes API names its council run (who reviewed it and the objections that changed the design) in the hand-off to `Chief of staff`. `Chief of staff` does not merge an API change without one, and reviews the shape itself, not only the tests. Existing keys, values and attributes that users have really adopted keep working whatever the council changes.
- **A sloppy shape that was only briefly live is replaced outright.** When the council finds a bad API shape that shipped only in a pre-release or was live in a stable release for a very short time, replace it: no compatibility alias, no deprecation warning, no docs about the old form. A beta-only shape can simply change. When it is unclear whether something counts as briefly live, ask the maintainer.

## Who decides what ships

Agents drive this project end to end: they investigate, reproduce, decide option names and shapes, build, test, review, merge and release without waiting to be asked. Sort every change into one of these three buckets:

1. **Agents decide, merge and ship (~99% of work).** Bug fixes, additive opt-in options, vendor/protocol fixes proven locally, Repairs improvements, documentation, and non-disruptive UX refinements. Pick the cleanest design yourself, prove it with red-first tests and the checks in "Local checks" on the exact head, and merge — directly for a clear bug, or via `Chief of staff` review for new options and refinements — without asking the maintainer, as long as the change is **not breaking**, does **not drastically change UX**, and **cannot make overall experience or quality worse**. It ships in the next Friday release, or at once as a hotfix if urgent ("Releases").
2. **Needs real-hardware confirmation first: pre-release.** Use this only when a change genuinely depends on a vacuum model, region or account state we cannot reproduce locally. Keep the pull request open, publish a `vX.Y+1.0-beta.N` pre-release from its head ("GitHub releases"), and ask the reporter's AI agent to test it. Once they confirm it works, `Chief of staff` merges it without asking the maintainer, and it ships in the next Friday release, or at once as a hotfix if urgent.
3. **Escalate to the maintainer (~1% of work).** Build or propose it, then stop and ask the maintainer in chat (never on GitHub) **only** when a change:
   - is **breaking** (removes or renames config keys/entities, breaks compatibility or migrations, or changes defaults in a way that breaks existing setups),
   - **drastically changes UX** (a major config-flow/visual overhaul or changing how the integration works for everyone), or
   - **risks degrading overall experience or quality** (high maintenance burden, risky parser dependency upgrades with breaking signatures, or changing the fork's compatibility promise or scope).

**GitHub comment disclosure.** Any comment posted autonomously on GitHub by any agent (triage, build, `Chief of staff`, pre-release instructions, or release notices — anything posted via the maintainer's account) must always start with:

```markdown
<!-- triage-agent -->
> 🤖 **AI agent reply.** This is automated delivery, not the maintainer. They may check this issue later.
```

(Triage runs may say `automated triage` instead of `automated delivery`.) Never post an unmarked GitHub comment as an agent: both users and future triage runs must always be able to tell an agent message apart from the maintainer.

**What an escalation hand-off contains.** Keep it in the chat with the maintainer, never on GitHub: do not post hand-offs, screenshots or summaries as pull request or issue comments, and keep pull request descriptions short. GitHub comments are only for external contributors (external contributor pull requests and the pre-release flow). Present it with the chat's visualization tools: the problem and the change in a short paragraph written for a user; what it looks like (config flow screens, rendered map) before and after when visual; the risk or trade-off that triggered escalation, alternatives and recommendation; what is proven and what is not. End with one question the maintainer can answer yes or no, or by picking an option.

**Releases.** This integration is for home use: installing an update means restarting Home Assistant, so users get at most one stable release a week.

- **Stable releases ship once a week, on Friday**, from the weekly release run (the scheduled `Weekly release (Friday)` task).
- **Outside Friday, a stable release goes out only as a hotfix:** something absolutely urgent, breaking or critical for users (setup fails, configuration lost, credentials leaked, a regression the last release introduced). It ships as soon as possible as a patch containing only that fix.
- **Every other merged change goes out as a pre-release** `vX.Y+1.0-beta.N` from `master`, published right after the merge. The issue's one agent status comment is edited to give that beta (link, HACS install steps) and the date of the Friday on which it ships as stable.
- **Hardware-confirmation betas from an open pull request's head** (bucket 2) work as before. Once confirmed, the pull request merges and ships on the next Friday, unless it is a hotfix.
- Only changes escalated under bucket 3 wait for maintainer approval before merging and releasing.
- Once a fix is released in a stable version, close its tracking issue as `completed` instead of keeping it open — always by editing the issue's one agent status comment ("Fixed in vX.Y.Z" with the release link, what was verified, and that replying with a problem on that version will reopen it) rather than posting a new close comment. Never close an issue silently without explaining why. Likewise, never merge or ship an external contributor's pull request silently: always post a marked (`<!-- triage-agent -->` + `> 🤖 **AI agent reply.**`) comment thanking the contributor and stating what happened (merged, with the pre-release link and the Friday it ships as stable, or shipped in `vX.Y.Z` with the release link).

**Weekly release.** Every Friday a release thread takes everything merged since the last stable tag (`git log <last tag>..origin/master`) and, in order:

1. Refactors and cleans up the code merged that week and nearby debt: non-breaking, test-first, no API change without a council.
2. Updates dependencies: the parser pins in `manifest.json` and the test harness following Home Assistant. A parser bump with breaking signatures still escalates (bucket 3).
3. Checks security: Ruff's Bandit rules, advisories for the dependencies, and no secrets in logs or diagnostics.
4. Runs the full test suite.
5. Picks the version per "Version numbers" (minor by default) and releases.
6. Closes the shipped issues by editing their status comments.
7. Adds a row to the pinned [Upstream issues fixed in this fork](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/104) issue for each upstream issue or pull request the release fixes (and moves those rows to *fixed* in `TRIAGE.md`), then posts one marked comment there that @-mentions the authors not already mentioned in that issue. Nothing is written upstream.
8. Deletes every pre-release that no longer makes sense: those included in the release, superseded betas and betas of closed pull requests. Betas of open pull requests still waiting on testers stay.

`Chief of staff` checks the run's result. When nothing was merged that week, there is no release.

**Settling finished threads.** Any agent thread (`Triage #N`, `Build #N`, worker, or sweep) that has delivered its work and has nothing left to do — merged, released, answered, or handed off to `Chief of staff` / waiting on external pre-release feedback with no open maintainer decision — must settle itself at the end of its turn (`t3_thread_organize` with `action: "settle"`), so the thread list stays clean. `Chief of staff` also settles completed worker/triage/build threads and delegates removing their clean worktrees.

## GitHub releases

- `.github/workflows/release.yaml` tests the tagged commit, sets the manifest `version` and attaches `better_xiaomi_cloud_map_extractor.zip` when a GitHub release is published. Check it when changing packaging, and check `hacs.json` (`zip_release`, `filename`) with it.
- Releases use the fork's own `vX.Y.Z` tags in sequence from the last release (`gh release list --limit 1`). Check the tag is free (`git ls-remote --tags origin vX.Y.Z`) before `gh release create`.
- **Version numbers:**
  - **Every stable release bumps the minor version (`vX.Y+1.0`)**, whatever the batch contains: fixes, dependency updates or features. Users see one steady release line, and a batch of fixes is never shipped as a patch. The next stable release is `v1.1.0`.
  - **Patch (`vX.Y.Z+1`)** is only for a hotfix ("Releases"). It contains only that fix.
  - **Major (`vX+1.0.0`)** is for breaking changes only, and is the maintainer's call (bucket 3).
  - **Open pre-releases never influence the stable version.** A beta built after stable `vX.Y.0` is numbered `vX.Y+1.0-beta.N`. A stable release may overtake an open beta; that beta stays as is, and a fresh beta built later takes the next minor's `-beta.N` above the latest stable.
- **Release notes:** write in plain user language (no internal protocol jargon) and use proper headings (`### Added` for new features and models, `### Fixed` for bug fixes).
- The fork carries only its own `vX.Y.Z` tags, starting at `v0.1.0`; the inherited upstream tags were deleted and must never come back. In every checkout run `git config remote.upstream.tagOpt --no-tags` and `git config remote.origin.tagOpt --no-tags`, fetch upstream with `--no-tags`, never `git push --tags` (push one tag by name: `git push origin vX.Y.Z`), and refer to upstream versions by commit SHA (v3.0.0-alpha-24 is `688fe3e`).
- Every release adds its `CHANGELOG.md` section in the same push, crediting imported upstream pull requests and their authors. The same release commit sets `manifest.json` `version` to that release (without the `v`); `tests/test_manifest_version.py` fails otherwise.
- A change we cannot verify ourselves goes out as a pre-release first: keep the pull request open, push a `vX.Y+1.0-beta.N` tag on its head, publish it with `--prerelease` so the stable release stays latest, and check the uploaded zip carries the change. Ask the reporter on the fork's issue to have their AI agent install it (HACS → Redownload → pick the beta version), test it and report back, with a short prompt that only links that comment, plus the manual install and revert steps and exactly what to report. Merge after they confirm; it ships in the next Friday release.
- Each issue or pull request has at most one agent status comment. Later updates (a new beta, a stable release, closing) edit it in place (`gh api -X PATCH repos/Igloczek/better-xiaomi-cloud-map-extractor/issues/comments/<id>`) so it always shows the current state, instead of a trail of superseded builds notifying everyone. Post a new comment only to answer a user's new question.
- **Stale pre-releases are deleted with their tags** (`gh release delete <tag> --yes --cleanup-tag`) in the weekly release run: those the release includes, superseded betas and betas of closed pull requests. GitHub Releases then shows only stable releases and betas still waiting on testers. An open pull request's beta is never deleted or rebuilt by an unrelated release.
- Run `gh` in the authorized local environment. `gh repo set-default` points at the fork (`Igloczek/better-xiaomi-cloud-map-extractor`), but every writing `gh` command still passes `-R Igloczek/better-xiaomi-cloud-map-extractor` ("Fork relationship"). Pull requests were opened on upstream by mistake before: after creating any pull request, check its URL is on the fork. A pull request tool that cannot target the fork is not used; use `gh pr create -R Igloczek/better-xiaomi-cloud-map-extractor` instead.

## Privacy

Debug logs, diagnostics and issue attachments of this integration can contain Xiaomi account tokens, `ssecurity`, `serviceToken`, `passToken`, device tokens, IPs and map images. Never paste them into commits, tests or GitHub; scrub them first. Code that logs or exports session data must redact it.
