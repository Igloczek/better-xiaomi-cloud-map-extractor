# Roborock S5: the config flow's LAN check can get no reply for minutes

Upstream #806 (roborock.vacuum.s5, firmware 3.5.8_002034, two units): `confirm_data` failed with
`invalid_vacuum` because `RoborockVacuum.status()` got no reply after the hello, with the right host
and token. Intermittent: one unit failed every submit for about 5 minutes, then passed the next day.
The reporter's own one-hello client answered every time; their guess (unverified) is python-miio's
three back-to-back hellos.

- python-miio already retries: `MiIOProtocol.send` makes 4 attempts (`retry_count=3`, a new
  handshake each, 5 s receive timeout), and `status()` without a model first sends `miIO.info`.
  Checked on 2026-12-14 with a fake UDP socket under the real protocol: 1 to 3 dropped replies still
  pass the check; only 4 in a row fail it (after about 20 s). So one dropped reply never failed
  setup, and an outer retry would only make a failing check slower.
- What the S5 report needs is the ROADMAP P2 item "New setup is not blocked by the Roborock LAN
  check" (save anyway, like `reconfigure_unreachable`) and a plainer `invalid_vacuum` text. Users
  who instead pick another map format get "Incorrect AES key length" (upstream #731), which the
  map format repair has fixed since 0.1.1.
- `tests/fake_miio.py` replaces `MiIOProtocol.send` whole, so it skips python-miio's retries: a
  drop modelled there fails at once, unlike a real vacuum. Model drops below `send` (the socket).

Source: [upstream #806](https://github.com/PiotrMachowski/Home-Assistant-custom-components-Xiaomi-Cloud-Map-Extractor/issues/806).
