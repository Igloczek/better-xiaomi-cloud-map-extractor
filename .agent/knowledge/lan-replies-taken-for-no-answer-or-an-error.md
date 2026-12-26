# Two rare LAN replies that don't get the repair that fits

`call_lan` (`connector/vacuums/base/lan.py`) tells a refused token, a refused command and no answer apart
by python-miio's error. Two cases are left as they are in v1.5.0 (#201, #214; accepted 2026-12-25).

**Errors -9999 ("user ack timeout") and -30001 count as no answer.** python-miio retries them itself and
then raises the same `DeviceException` as for silence, so a vacuum that keeps answering with them is
reported as not answering. Intended.

**About 0.4% of the replies to a wrong token are not recognised as a refused token.** python-miio 0.5.12
decrypts a reply before it checks the checksum. When the wrong token happens to give valid padding, it
fails there: usually with `UnboundLocalError` (shown as `unexpected_error`), rarely with
`PayloadDecodeException` (taken for a refused command).

- While running, the token repair comes up to three updates later, and the rarer variant can withdraw an
  open repair for a while.
- At first setup it can repeat on every retry, because each new client starts at request id 1, so the
  token repair can stay missing.

Seen only with simulated vacuums; whether real ones do this is not known.

Reopen the second case when a user's diagnostics show it, or when `call_lan` is changed anyway. The known
fix: `call_lan` asks once more after such a failure. In the probe, the second request was recognised as a
refused token.
