# The private-API scanner accepts `HassKey` only when it is imported by name

`tests/test_private_homeassistant_api.py` accepts a `hass.data` key made with `HassKey` only when the file
imports `HassKey` by name directly from Home Assistant (an `as` alias works). It rejects three valid forms:

- `from .const import HassKey`, where `const.py` imports it from Home Assistant;
- `from . import const`, then `const.HassKey(...)`;
- `from homeassistant.util import hass_dict`, then `hass_dict.HassKey(...)`.

When it fails on one of these with "not the integration's key", write
`from homeassistant.util.hass_dict import HassKey` in that file.

Accepted on 2026-12-25 (#184, #212): the integration uses none of the three, and no private use is missed.
The only cost is a failed test on valid code.
