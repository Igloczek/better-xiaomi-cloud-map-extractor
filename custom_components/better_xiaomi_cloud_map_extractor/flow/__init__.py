"""The config flow's steps, one module per stage; `config_flow.py` puts them together.

- `base`: the state the steps share
- `login`: choosing how to log in, password (captcha, two-factor) and QR code login
- `reauth`: what the user is told when the stored session stopped working; then only logs in again
- `reconfigure`: the vacuum's own settings (IP address, token, map format), without a cloud login
- `original`: importing from the original integration and from YAML
- `vacuum`: device list, choosing the vacuum, confirming its settings and creating the entry
- `match`: finding a configured vacuum among what Xiaomi Cloud lists
- `errors`: which form error a failure shows
"""
import logging

# Every step logs under the config flow's name, as before the split, so logger settings keep applying.
_LOGGER = logging.getLogger(f"{__package__.rpartition('.')[0]}.config_flow")
