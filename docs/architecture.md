# Architecture

Where things live in `custom_components/better_xiaomi_cloud_map_extractor/`.

## Setup and configuration

- `__init__.py`: config entry → `XiaomiCloudMapExtractorConnectorConfiguration`; `options_flow.py`.
- Config flow: `config_flow.py` registers the one handler, composed of the step modules in `flow/`:
  - `login.py`: menu, credentials, captcha, two-factor, QR;
  - `reauth.py`: only logs in again;
  - `reconfigure.py`: IP address, token, map format, without a login;
  - `match.py`: finding a configured vacuum in the cloud listing;
  - `original.py`: import from the original integration and from YAML;
  - `vacuum.py`: device list, vacuum selection, `confirm_data`, entry creation;
  - `errors.py`: the form error for a failure;
  - `base.py`: state the steps share, the map format selector.

  Every step logs through `flow._LOGGER`, under the `config_flow` logger.
- Import from the original integration: `migration.py` ([FORK.md](../FORK.md#compatibility)).
- v2 YAML: `legacy_schema.py` (keys and schema), `legacy.py` (deprecation issue and conversion into
  an entry). The original's leftover v2 YAML: `original_yaml.py` (an instruction-only issue; never
  edits user YAML files).
- Repairs: `issues.py` counts update outcomes and raises or clears issues (logs under `repairs`);
  `repairs.py` holds their fix flows.

## Map update

- `connector/__init__.py`: `XiaomiCloudMapExtractorConnector`, the download and the map status. In
  code, "connector" means only this (`coordinator.connector`).
- `connector/update_policy.py`: `MapUpdatePolicy`, when to download; a pure policy on a monotonic
  clock.
- `connector/cloud_session.py`: keeps the cloud session working (passToken renewal, throttled
  password login, storing new sessions). `CloudSession.call` runs a cloud call and recovers a
  rejected session once, for the map update and, with `StoredSessionOnly`, the Repairs vacuum
  lookup.
- `connector/platforms.py`: map format → vendor class.
- `connector/health.py`: `HealthRecorder`, the always-on, redacted record of every update stage and
  failure that one-click **Download diagnostics** carries.
- `coordinator.py` maps connector exceptions to `ConfigEntryAuthFailed` (reauth) or `UpdateFailed`
  (retry). Entities: `image.py`, `camera.py`, `sensor.py`, `binary_sensor.py`, `button.py`,
  `switch.py`.

## Cloud access

`connector/xiaomi_cloud/client.py`: `XiaomiCloudClient`, the one object callers use (held as
`client`/`_client`; `to_config`/`from_config`, stored as `XiaomiCloudClientConfig`). It is a facade
over parts that share one `XiaomiCloudSession` from `session.py`: session data, stored config,
`login_attempt`, and `request`/`request_json`, the one path every request to Xiaomi takes (network
error or outage versus answer; Xiaomi's JSON object versus anything else).

- `login_credentials.py` (password login, captcha), `login_two_factor.py` (identity verification),
  `login_qr.py`, `renewal.py` (passToken);
- `devices.py`: homes and devices per region;
- `api.py`: RC4-encrypted calls and file downloads, returning `ApiReply`/`FileDownload`;
- `network.py`: outage versus refusal;
- `utils.passport_json`: the one parser of account answers.

All of them log under the `connector.xiaomi_cloud.connector` logger, the client module's old name,
kept so users' logger settings keep working. The session is persisted per MAC by `store.py` (in the integration root).

## Vendors

`connector/vacuums/vacuum_*.py` download the map. Every vendor but Roborock asks for its map URL
through `base/interim_file.py` (`BaseInterimFileVacuum`); the map connector holds the vendor
instance as `_vacuum`. Parsing and drawing live in the external `vacuum-map-parser-*` packages
pinned in `manifest.json`, except the XTL format (Jonr P20): `vacuum_xtl.py` downloads it and the
in-tree `connector/vacuums/map_parser_xtl.py` parses it.

Vendors that ask the vacuum on the local network (Roborock, Ijai, Xiaomi) reach python-miio only
through `connector/vacuums/base/lan.py` (`call_lan`: a refused token is
`InvalidDeviceTokenException`, no answer `VacuumUnreachableException`) and the base class's `_lan`,
`_lan_status` and idle debounce. Nothing past the vendor classes imports python-miio.

## Problem reports from users' AI agents

[`.agents/skills/report-problem/SKILL.md`](../.agents/skills/report-problem/SKILL.md) (the procedure
for users' agents), `scripts/agent-report/` (a zero-dependency Python 3 collector, redactor, renderer
and validator, tested by `tests/test_agent_report.py`), [`report-a-problem.md`](report-a-problem.md)
and `.github/ISSUE_TEMPLATE/agent_report.yml`.

## Tests

Home Assistant's own `pytest-homeassistant` on the newest stable release (`scripts/verify --ci` fails
while a newer monthly release is out; a newer patch release only warns) and `pytest-homeassistant-custom-component` on the minimum one; tests import
the harness through `tests/harness.py`. `tests/test_private_homeassistant_api.py` fails on any
private or internal Home Assistant API in the integration. The Xiaomi cloud and the vacuum are always
mocked (`tests/conftest.py`). `tests/fake_xiaomi.py` is a fake cloud as strict as the real servers (a real
cookie jar, Xiaomi's answer shapes, signed map URLs that refuse extra headers); the vendor tests run
the real map parsers on captured, scrubbed maps in `tests/fixtures/`. Test a bug where it lives:
flow and setup behaviour through Home Assistant (`hass.config_entries.flow`, `async_setup`), the
cloud protocol at the connector with recorded, scrubbed responses, map parsing with a captured map
file. `scripts/guard` lists the real-path tests.
