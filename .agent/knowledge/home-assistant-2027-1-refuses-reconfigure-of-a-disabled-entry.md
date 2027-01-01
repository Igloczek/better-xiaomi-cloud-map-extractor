# Home Assistant 2027.1 refuses to reconfigure a disabled entry

From 2027.1.0b0, `ConfigEntriesFlowManager.async_init` aborts a reconfigure flow (also options and
subentry flows) before the integration's flow starts, with "The entry is disabled. Enable it and try
again." (`entry_disabled`). Reauth and repair flows still run, so a disabled entry's settings still
change through a login, an adoption or a repair, with no setup to follow (`async_check_settings`).

Only starting the flow is refused: a form opened before the entry was disabled is still saved, so our
reconfigure step must keep handling a disabled entry (`tests/test_settings_change.py`).

The same check refuses an entry that is not migrated (`entry_not_migrated`): one whose version differs
from the flow handler's `VERSION`/`MINOR_VERSION` and that was never set up. This matters once a config
entry migration is added.

No text of ours needs a change for it: enabling the entry is all Home Assistant asks, and Reconfigure
then works. Source: `_async_check_flow_update` in `homeassistant/config_entries.py` of
`home-assistant/core` 2027.1.0b0.

To run the suite on a beta: a scratch venv with `requirements_test.txt`, the beta's
`pytest-homeassistant` and an extra `homeassistant==<beta>` line. Without `--prerelease=allow`, which
pulls in a dev `httpx` and fails about 180 unrelated tests.
