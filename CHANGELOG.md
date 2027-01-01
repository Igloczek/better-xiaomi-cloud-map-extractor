# Changelog

## 1.7.4 - 2027-01-01

### Changed

- **`ijai.vacuum.v19` is now asked to upload a real-time map.** Its map could stay old or missing while it
  cleaned. The integration now asks the vacuum for a current map before each download, as the Xiaomi Home app
  does. This follows an owner's report in upstream issue 807 that the request helped while cleaning; it has
  not yet been confirmed on a v19 running this integration
  ([#240](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/240)).

### Fixed

- **A refused real-time map request is no longer recorded as successful** in the diagnostics file of
  `xiaomi.vacuum.b106eu` and `ijai.vacuum.v19`
  ([#240](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/240)).

## 1.7.3 - 2027-01-01

### Fixed

- **An unexpected map error is logged once per failed attempt.** Since 1.7.2, Home Assistant's log repeated
  the full error details at every skipped update, about every 10 seconds for a docked vacuum, until the
  next retry. The failure stays visible as before
  ([#236](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/236)).

## 1.7.2 - 2026-12-30

### Fixed

- **A failed map update for a docked vacuum stays visible until it is retried.** When Xiaomi refused the map
  update, a login retry was waiting, or an unexpected error occurred, the next poll used to show the cached
  map as OK until the hourly check. The failure now stays visible, retries with the usual back-off while
  respecting the remaining login wait, restores the map once a retry succeeds, and keeps counting fresh local
  checks toward the connectivity repair. Thanks @IoannisArmamentos
  ([#229](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/229)).
- **Clock changes no longer stretch or skip login retry waits.** The 15-minute wait after a failed password
  login and the 1-hour wait between proactive session renewals now measure elapsed time, so moving the system
  clock back or forward leaves both waits unchanged. Thanks @IoannisArmamentos
  ([#233](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/233)).
- **A first login that needs your attention is remembered across restarts.** When a vacuum has no saved
  session yet and a background login hits a captcha, identity check, or wrong password, Home Assistant now
  remembers that it needs you and opens re-authentication instead of repeating the refused login on every
  restart or reload. Thanks @IoannisArmamentos
  ([#227](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/227)).
- **Cloud repairs stay open when a Roborock is only off your network.** If a Roborock stopped answering on
  the LAN, an earlier cloud outage or cloud refusal repair could be cleared even though Xiaomi had not
  answered a map request. Cloud repairs now clear only after Xiaomi actually replies. Thanks
  @IoannisArmamentos
  ([#231](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/231)).
- **Importing a v2 YAML camera reuses the session it just logged in with.** The first map download after a
  YAML import no longer logs in to Xiaomi a second time. Thanks @IoannisArmamentos
  ([#230](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/230)).
- **The setup form keeps what you typed after an error and trims spaces around the IP address.** Leading or
  trailing spaces in the vacuum host no longer fail setup, and fixing one field no longer wipes the others.
  Thanks @IoannisArmamentos
  ([#232](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/232)).

## 1.7.1 - 2026-12-29

### Fixed

- **Removing a vacuum no longer leaves its Xiaomi login stored behind.** A map update still running when you
  removed the vacuum could renew its cloud session and write it back to Home Assistant storage. Session reads,
  saves and removals for a vacuum now wait for each other, and interrupted imports from the original
  integration or failed first logins clean up without overwriting another entry's session. Thanks
  @IoannisArmamentos for the report, fix and test
  ([#228](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/228)).

## 1.7.0 - 2026-12-26

### Fixed

- **Viomi room names show spaces instead of `+`.** On vacuums read in the Roidmi map format, such as the S9,
  `Living+room` is now `Living room` on the map, in the rooms data and in the current room name. Update
  automations or templates that match the old text. Thanks @denymen for the report and testing
  ([#222](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/222)).
- **Roidmi map format: floor that belongs to no room is no longer black.** It is drawn in the **Scan** colour,
  light grey by default. If you changed the **Unknown** colour, this floor keeps your colour; if you want it
  black, set **Scan** to black in the colour options. Thanks @denymen
  ([#223](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/223)).

## 1.6.0 - 2026-12-26

### Fixed

- **After a new login for a disabled vacuum, repairs about its old settings close.** When the login changed
  the region, the account, the IP address or the token, repairs about the old values stayed open until you
  enabled the vacuum or restarted Home Assistant. Repairs the login doesn't touch stay open. Adding a
  vacuum that takes over a disabled entry at the same IP address closes failure repairs about the old one too
  ([#202](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/202)).
- **A new login reloads the vacuum once, not twice.** The second reload asked Xiaomi for everything again
  right after the login. Home Assistant's log also no longer asks you to report that this integration "has an
  update listener and should use it for scheduling a reload"
  ([#202](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/202)).

## 1.5.0 - 2026-12-25

### Changed

- **Newer `pycryptodome` and `protobuf` are required, past published security advisories.** The minimums are
  now `pycryptodome` 3.19.1 ([GHSA-j225-cvw7-qrx7](https://github.com/advisories/GHSA-j225-cvw7-qrx7)) and
  `protobuf` 6.32.0 ([GHSA-8qvm-5x2c-j2w7](https://github.com/advisories/GHSA-8qvm-5x2c-j2w7)), the version
  Home Assistant 2026.9 comes with. That one still has
  [GHSA-7gcm-g887-7qv7](https://github.com/advisories/GHSA-7gcm-g887-7qv7), in a JSON function this
  integration doesn't use; Home Assistant 2026.10 and newer have it fixed
  ([#208](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/208)).

### Fixed

- **A vacuum that answers with an error, or refuses its token, gets the repair that fits.** With the Xiaomi
  map format it was reported as not answering on your network, where a new IP address can't help, and a
  refused token got no repair before the first map. A Roborock that refuses to say what it is doing or which
  map to download no longer keeps an old map without a word
  ([#201](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/201)).
- **After you change a vacuum's settings, only the current ones ask for a login or keep a repair open.** A
  map update still running with the old settings could ask for a login or raise a repair, and repairs for
  the old settings stayed until a map loaded. Repairs the change doesn't touch stay open. Reconfigure of a
  vacuum imported from YAML that was never looked up now asks for a login; before, it could end in an error
  ([#202](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/202)).
- **A vacuum imported from YAML without a region gets its map when the Xiaomi login is for another region.**
  It was found in its own region, but its map and commands were still asked for in the region of the login
  ([#206](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/206)).
- **A vacuum paired again in Xiaomi Home keeps its entities.** Xiaomi Cloud can list it with a new device
  id. After the login or the repair that finds it again, its entities now keep their ids, names and
  history. Before, a second set was created and dashboards kept pointing at the first, unavailable one.
  If you already have two sets, nothing changes: the one in use stays, and you can delete the other
  ([#199](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/199)).
- **Maps that keep being unreadable show up in Repairs, for every vacuum brand.** Before, the last map stayed,
  or none was shown, and nothing said why. After three unreadable maps over at least five minutes, a repair
  says what to check and how to report it, or offers the vacuum's own map format when another one is set. The
  next readable map clears it
  ([#209](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/209)).
- **Diagnostics say why a docked Xiaomi vacuum's map edits aren't noticed at once.** When the vacuum refused
  that check, refused its token or didn't answer, `map_signal` always said `empty`; now it gives the reason
  ([#201](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/201)).

## 1.4.0 - 2026-12-23

### Fixed

- **After you change the vacuum's Xiaomi region with the repair, every request goes to the new region.** Some still
  went to the old one: a vacuum that Home Assistant asks through Xiaomi Cloud, such as some Dreame, Ijai and Xiaomi
  models, could stay without a map until you logged in again. Restarting Home Assistant did not help
  ([#205](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/205)).
- **After an import from Xiaomi Cloud Map Extractor, you are asked to delete the original only once the
  vacuum's map shows here.** The repair saying the original's entry is no longer needed came up
  right after the import, before the first map. Until that map, a repair now says to keep the disabled
  entry, what to check when no map shows and how to go back
  ([#194](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/194)).
- **A vacuum imported from Xiaomi Cloud Map Extractor is no longer offered again under Discovered after
  its address changes.** It happened when the original never got the vacuum running and logging in here
  saved its new address; importing it again created a second entry that could not be set up. It can still
  be offered when the login changed its token too, or when another vacuum in the original has the same
  token. Importing it from the menu now also takes it off Discovered right away
  ([#200](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/200)).
- **The import steps and its repairs no longer promise more than is true.** The import says that only a
  vacuum that has entities in the original keeps their ids. The leftover-YAML repair no longer says the
  vacuum already runs here. It and the advice to delete the original's entry pick the YAML block more
  carefully when vacuums share a token or changed addresses, and ask you to check that the block is this
  vacuum's before you delete it. That advice no longer says the map shows right now
  ([#200](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/200)).

## 1.3.1 - 2026-12-14

### Fixed

- **Viomi maps that Xiaomi Cloud sends gzip-compressed are read again**, such as the Viomi S9's
  (`viomi.vacuum.v18`). They failed with "incorrect header check". Newer Viomi firmware also uploads
  a map layout this version can't read yet: it shows "The downloaded map could not be read", and
  **Download diagnostics** names it (`unsupported_layout`). Thanks to @lamsds for reporting it
  upstream and @nerdinary for finding the cause
  ([upstream #746](https://github.com/PiotrMachowski/Home-Assistant-custom-components-Xiaomi-Cloud-Map-Extractor/issues/746),
  [#164](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/164)).

## 1.3.0 - 2026-12-13

### Fixed

- **Xiaomi vacuums that send their cleaning path as text draw it on the map again**, such as the
  S40 Pro. The path of the current clean was dropped without a word; now it is drawn. Thanks to
  @deluxestyle for reporting and testing it ([#80](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/80)).

### Added

- **Diagnostics say why a Xiaomi map path could not be drawn.** A new `map_path` stage in
  **Download diagnostics** names what the vacuum sent (its shape only, never coordinates), and the
  live trajectory is drawn instead of a path that can't be read
  ([#80](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/80)).

## 1.2.0 - 2026-12-13

### Added

- **A clear repair when a vacuum stops uploading its map.** If the vacuum keeps saying for over
  30 minutes that it has no map uploaded to Xiaomi Cloud, Settings → Repairs explains what that
  means and what to try. Before, you only got the generic "map download failing" ([#135](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/135)).
- **Diagnostics show how often the vacuum was asked for its map** in the last hour and day, and
  since when it has said it has none ([#135](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/135)).

### Fixed

- **A cleaning Roborock shows its live map again.** When it answers that its map upload is still
  in progress, it is asked again within a few seconds and at every update, instead of waiting
  30 seconds or longer. A healthy vacuum no longer misses its live map for a whole clean or gets a
  false "stopped uploading" repair. It is asked only every 30 seconds after 10 minutes without a
  map ([#135](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/135)).
- **"Update map" off stops all map requests.** After a restart with no map, the vacuum was still
  asked every few minutes. Now it is asked once at start, then only when you press
  **Force map update** ([#135](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/135)).
- **A docked vacuum that keeps its map no longer counts as a failure** ([#135](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/135)).
- **Xiaomi refusing requests (such as HTTP 426) is no longer reported as "Xiaomi Cloud could not
  be reached"** ([#130](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/130)).
  Home Assistant first renews the Xiaomi login on its own, then logs in again once with the saved
  password. Entries set up by QR code ask you to re-authenticate instead. If Xiaomi still refuses,
  a Repairs issue names the status, says what to check in the Xiaomi Home app, and offers a
  one-click re-login.
- **Clearer help for a vacuum whose map this version can't read.** When a vacuum is stored with a
  map format this version doesn't know, Repairs now also points to **Reconfigure**, which already
  selects a format this version reads. Saving Reconfigure also clears that repair, and the "not
  supported" repair, right away, even for a disabled entry. The message on **Force map update** no
  longer says "yet" when an update or Reconfigure can already fix it, and drawing the placeholder
  image no longer briefly blocks Home Assistant
  ([#122](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/122)).

## 1.1.2 - 2026-12-11

### Fixed

- **No false "map download failing" repair for a docked vacuum.** When a docked vacuum has
  uploaded nothing new since the map you see (a Roborock answering "retry"), the map now stays as
  it is and is checked again an hour later. Before, this raised the repair and made the
  integration wait before retrying, though the map shown was still correct.
- **The live map starts as soon as cleaning starts.** If map downloads were paused after failing
  while the vacuum was docked, they now resume at once when it starts cleaning, instead of up to
  5 minutes later. A vacuum whose map keeps failing while it cleans is still retried less often, as
  before ([#135](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/135)).

## 1.1.1 - 2026-12-11

### Fixed

- **The map downloads again.** Since 1.1.0 Xiaomi's map storage refused every map download
  (HTTP 403), so the map stopped updating for every vacuum. The map is downloaded the way 1.0.20
  did it again ([#135](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/135)).

## 1.1.0 - 2026-12-11

### Added

- **Reconfigure** (the integration's ⋮ menu → Reconfigure) changes a vacuum's IP address, token and
  map format without logging in to Xiaomi Cloud again. A Roborock that doesn't answer on the local
  network can be saved anyway, and saving clears the repairs about the old settings.
- A new repair, **"Xiaomi Cloud isn't answering"**, appears when Xiaomi Cloud hasn't answered for
  30 minutes, and clears itself as soon as it answers again.
- A vacuum set up as an unsupported model gets its own repair, with links to report the model,
  instead of a "map download failing" repair whose fixes can't help.

### Fixed

- **Your map stays on screen when Xiaomi Cloud has a hiccup.** A timeout, a network error or a
  Xiaomi server error during an update no longer makes every map entity unavailable; the last map
  stays, with the status `cloud_unavailable`, and the integration tries again shortly.
- **Re-authentication only logs you in again.** It no longer ends in the setup form, so a Roborock
  that Home Assistant can't reach on the local network no longer blocks logging in. If Xiaomi
  lists a different IP address or token for your vacuum, you are asked before anything changes.
- The **Update map** switch stays off after a restart or reload when you turned it off.
- A map download that keeps failing is retried after 1 minute, then 5 minutes, instead of every
  10 seconds with an error in the log each time. **Force map update** still tries at once.
- A login that needs you (captcha, verification code, wrong password) is remembered, so after a
  restart Home Assistant asks you to re-authenticate straight away instead of trying Xiaomi again
  in the background. A session key Xiaomi refused is not sent again, and background logins never
  make Xiaomi send you a verification code.
- An unsupported vacuum shows its placeholder image without asking Xiaomi Cloud for a map.
- A token pasted with spaces is accepted, and a token that isn't 32 hexadecimal characters is
  flagged on the form instead of failing every update. A saved session that can't be read, or a
  map colour option this version doesn't know, no longer stops the vacuum from loading.
- **Download diagnostics** no longer fails when setup failed, and its health record now says why
  an update failed (for example the cloud didn't answer, or a captcha is needed).
- Map update times carry a timezone: the image entity's state is in UTC, and
  `last_update_timestamp` and `last_successful_update_timestamp` are shown in Home Assistant's time
  zone. Templates that compare them with a time without a timezone need `now()` instead.
- Update throttling no longer stretches by an hour when the clocks go back in autumn, and a
  Roborock without a map yet no longer waits up to a minute and a half inside one update.

### Changed

- Home Assistant 2026.9 or newer is required. Older versions could not complete the import from
  the original integration.
- The old v2 camera-service blueprints, which pointed at the original integration, are removed.

### Privacy

- The vacuum's local IP address, the Xiaomi device id and secrets no longer reach the log, error
  messages or "Failed to update" texts; diagnostics and the AI agent problem report hide the
  device id too.
- Home Assistant's history no longer records the map entities' access token or update times.
- The saved Xiaomi session is stored privately and deleted when you remove the vacuum.

## 1.0.20 - 2026-12-10

### Fixed

- Ijai vacuums (`ijai.vacuum.*`, `xiaomi.vacuum.b106eu`, `c103`, `d106gl`): carpets, patched floor
  and obstacles are drawn in their own map colours instead of black, and the log no longer warns
  about "unknown pixel types" on every map update. This comes from the Ijai map parser
  `vacuum-map-parser-ijai` 0.1.2 by maksp86, which also checks incomplete maps more strictly and
  keeps two Ijai vacuums from sharing parser state (#90).

## 1.0.19 - 2026-12-07

### Fixed

- A docked vacuum no longer gets a false **"map download failing"** repair (severity Error) after a
  single failed download. One short Xiaomi Cloud hiccup was enough: every update after it, which
  downloaded nothing while the vacuum sat idle, counted the same failure again, so the repair
  appeared within 30 seconds on a setup that worked. Now only real download attempts count, and a
  failed download of an idle vacuum is retried after a minute instead of an hour, so the map and
  its status come back right away and a repair from a real failure clears itself.
- Repairs name the vacuum instead of "Xiaomi Cloud Map Extractor" for vacuums first set up from
  v2 YAML.
- The repair no longer offers to "update" the vacuum's settings when Xiaomi Cloud lists the same
  token in lower case as one written in capitals in v2 YAML, or the same IP address without the
  spaces around it.

## 1.0.18 - 2026-12-07

### Improved

- **Download diagnostics** now explains what went wrong. The file includes a short health record
  for each vacuum: the last result of each update step (cloud login, device lookup, map download,
  map parsing) and why it failed, the most recent failures, the integration and parser versions,
  and the map format in use. Attaching the diagnostics file to an issue is usually enough for us
  to find the cause, without turning on debug logging first (#80).
- The problem report your AI agent prepares (`docs/report-a-problem.md`) includes the same health
  record.

### Privacy

- Diagnostics now also hide the device id and the two-factor verification link, next to the
  tokens, passwords and IPs they already redacted.

## 1.0.17 - 2026-12-07

### Fixed

- When a Xiaomi vacuum is cleaning but no cleaning path shows on the map (seen on the S40 Pro,
  `xiaomi.vacuum.ov71gl`), debug logging now says why: the vacuum reports no path or an unexpected value, the path file
  isn't in Xiaomi Cloud, or it has no points. Each reason is logged once per vacuum, with account
  and device ids replaced by placeholders, so the cause can be fixed in a following release (#80).

## 1.0.16 - 2026-12-07

### Fixed

- **Force map update** now tells you why there is no map when your vacuum hasn't uploaded one to
  Xiaomi Cloud, with what to do: open the vacuum in the Xiaomi Home app; if it shows offline,
  restart it and check its internet connection; if it's online, open its map there or finish a
  cleaning so it uploads one (#75).
- When the vacuum is off the local network, Force map update says the vacuum is unreachable
  instead of a generic failure.
- A new repair step tells you when Xiaomi Cloud lists your vacuum as offline.
- A Dreame `dreame.vacuum.md1808` without a saved cloud map gets the same clear message.

## 1.0.15 - 2026-12-06

### Fixed

- A vacuum that doesn't answer on the local network from the very first update now gets the
  "vacuum unreachable on the local network" repair, with steps to fix it, instead of a generic
  map-download failure. The repair shows after about 5 minutes of failed updates.
- While a vacuum has no map name yet (for example a Roborock reporting the "retry" placeholder),
  the integration no longer asks the Xiaomi cloud for a map file on every failed update.

## 1.0.14 - 2026-12-06

### Fixed

- A vacuum that Xiaomi lists in more than one region (for example a leftover `cn` copy next to the
  `de` region it really uses) now keeps its region. Before, fixing a repair could move it to the
  wrong region, and every map download failed afterwards (#75).
- When the "Update <vacuum>" repair or the setup screen can't tell from the cloud which region is
  right, it now asks you to pick the region instead of guessing.
- A Roborock that doesn't answer on the local network no longer holds up Home Assistant's start-up
  for minutes.

### Other

- Developer tooling only: one local and CI check script, and an installs chart fix.

## 1.0.13 - 2026-12-03

### Fixed

- Unchanged map updates (including **Force map update**) now skip re-parsing and re-rendering the
  map image when the downloaded map has not changed — and skip the cloud download altogether on
  Dreame `dreame.vacuum.md1808` when cloud history reports the same map upload — making manual
  refreshes faster while still verifying the map is current and reporting any failure.
- Added per-step timing lines (`name`, `url`, `download`, `parse`, `render`, `total`) to debug logs
  to help diagnose slow map refreshes without logging any tokens, URLs, or keys.

## 1.0.12 - 2026-12-03

### Fixed

- Force map update now waits for the map download and reports when it fails.

## 1.0.11 - 2026-12-03

Testing the Roborock-without-the-local-network or Jonr P20 / Roidmi sdj60 pre-releases? Take
`v1.1.0-beta.2` or `v1.1.0-beta.3` instead of the `v1.0.11` betas: they contain everything in this release.

### Fixed

- The Force map update button is now enabled automatically, so the map card's refresh button works
  without extra setup. Existing installations where it was disabled by default are re-enabled
  automatically; if you disabled it yourself, it stays off.

## 1.0.10 - 2026-12-02

Testing the Roborock-without-the-local-network or Jonr P20 / Roidmi sdj60 pre-releases? Take
`v1.0.11-beta.1` or `v1.0.11-beta.2` instead of the `v1.0.10` betas: they contain everything in this release.

### Fixed

- Dreame `dreame.vacuum.md1808` (Xiaomi Robot Vacuum-Mop 2C) now decrypts and displays its saved map
  from cloud history instead of failing with an unsupported encrypted map error (PR #66 by
  `@GabrielGGuerreiro`; fixes upstream #450, #757 and #772). Only the saved map is supported on this
  model — the live map while cleaning is not available because the vacuum only uploads P-frames to the
  live slot.

## 1.0.9 - 2026-12-01

Testing the Roborock-without-the-local-network or Jonr P20 / Roidmi sdj60 pre-releases? Take
`v1.0.10-beta.1` or `v1.0.10-beta.2` instead of the `v1.0.9` betas: they contain everything in this release.

### Fixed

- A docked or idle vacuum's map is no longer downloaded every minute. 1.0.8 did, 1440 times a day,
  and Roborock and Dreame vacuums uploaded their map to the cloud for each download. Now the
  integration downloads it only when the vacuum signals a map change, which it checks cheaply once a
  minute without a download:
  - Xiaomi vacuums that report their current map (the S20+ and newer, such as the S40, X20, H40 and
    H50): another map selected, rooms renamed, split or merged, and new no-go zones or walls show up
    within about a minute.
  - Roborock: another map selected shows up within about a minute.
  - Every other edit, and every other vacuum, shows up at the next clean, within an hour, or at once
    with the "Force map update" button (enable it on the device page first; it's disabled by default).
  - A Roborock that doesn't answer on the local network is still not checked; its repair explains
    what to do.

## 1.0.8 - 2026-12-01

Testing the Roborock-without-the-local-network or Jonr P20 / Roidmi sdj60 pre-releases? Take
`v1.0.9-beta.1` or `v1.0.9-beta.2` instead of the `v1.0.8` betas: they contain everything in this release.

### Fixed

- Map edits made in the Xiaomi Home app while the vacuum sits on its dock (rooms renamed, split or
  merged, no-go zones, another map selected) show up in Home Assistant within about a minute. Before,
  a docked or idle vacuum's map was only downloaded again once the vacuum moved or the "Force map
  update" button was pressed. An unchanged map writes no new state. A Roborock that doesn't answer on
  the local network is still not checked; its repair explains what to do.

## 1.0.7 - 2026-11-27

Testing the Roborock-without-the-local-network or Jonr P20 / Roidmi sdj60 pre-releases? Take
`v1.0.8-beta.1` or `v1.0.8-beta.2` instead of the `v1.0.7` betas: they contain everything in this release.

### Fixed

- A vacuum added while its model wasn't supported yet gets a repair as soon as a release can read its
  map: Settings → Repairs → "its map can now be shown" → Submit switches it to the new map format.
  Entities, options and login stay as they are. Before, it stayed unsupported until it was deleted and
  added again.
- An entry set to a map format this version doesn't know (for example `XTL`, stored by another fork of
  the original, or a format from a newer release after a downgrade) sets up and shows the vacuum as
  unsupported instead of failing with `ValueError`. The stored value is kept.
- A vacuum set up in Xiaomi Cloud Map Extractor (or another fork of it) in a map format this version
  can't read, such as `XTL` from the Jonr P20 fork, is no longer offered for import, and importing it
  from the menu stops with a message instead of disabling a map that works there.
- On a Xiaomi map where only some room ids repeat, room ids stay as the vacuum sends them, so room
  cleaning from the map card targets the right rooms again and room names stay on their own rooms.
  Since 1.0.2 every room of such a map was renumbered by its grid id.
- Rooms of the `xiaomi.vacuum.ov21gl` are always keyed by their grid id, also on a one-room map, so
  their ids no longer change when a room is added.
- A live cleaning path whose points mostly fall outside the map is no longer drawn, so a vacuum
  whose path record the integration misreads cannot draw lines across the map.

## 1.0.6 - 2026-11-27

### Fixed

- Xiaomi vacuums that upload their map unencrypted, such as the Mijia M30 Pro (`xiaomi.vacuum.c107`),
  show their map. Before, the Live map stayed `unknown`. Encrypted maps of every other Xiaomi model are
  read exactly as before; the new decoding is only tried when decryption fails.

## 1.0.5 - 2026-11-27

### Fixed

- Connections to the Xiaomi cloud are always released, including failed map downloads and login
  redirect hops, so a long-running Home Assistant no longer slowly leaks connections.
- Downloading diagnostics no longer fails before the first map has been fetched.
- The map entities no longer keep the account password, username or device token in memory, and
  camera and image entities serve the cached map without an extra thread hop.
- Removing an entry clears its failure counters, and the update coordinator is tied to its config
  entry as Home Assistant expects.
- `manifest.json` in the repository carries the released version instead of upstream's `v3.0.0-beta`,
  so a manual install shows the right version.

## 1.0.4 - 2026-11-27

### Changed

- The leftover v2 YAML repair (`original_yaml`) is now instruction-only: it still names the exact
  file and line and shows the redacted YAML block to delete, without modifying user YAML files or
  writing backup copies (following HACS review feedback).

### Fixed

- Cloud sessions now use Home Assistant's configured timezone (`homeassistant.util.dt.get_default_time_zone()`)
  instead of `tzlocal`, avoiding an unlisted third-party import and timezone disk reads on the event
  loop.

## 1.0.3 - 2026-11-26

### Changed

- The AI agent problem-reporting skill (`.agents/skills/report-problem/SKILL.md`) and [`docs/report-a-problem.md`](docs/report-a-problem.md) now always show the full rendered, redacted report (including diagnostics, options, room names and log lines) and wait for explicit user confirmation before filing or commenting on GitHub (following HACS review feedback).

## 1.0.2 - 2026-11-25

### Fixed

- Xiaomi vacuums show the robot and its path while cleaning. The cloud map has neither, so they
  are read from the vacuum (position and the current clean's trajectory) and drawn on the map; the
  S20+ (`xiaomi.vacuum.b108gl`) map now refreshes during a clean instead of treating "Sweeping" as
  idle (upstream PR #781 by muryoh, extended to every Xiaomi model that reports them; upstream #720,
  #563; confirmed on `xiaomi.vacuum.b108gl` by LaZyCraZy71 on #20).
- Xiaomi vacuums read their status from the right property: on the S40, X20+, H50, 5 Pro and most
  newer models it was read from the firmware version, so the map could not tell cleaning from
  docked.
- A Xiaomi vacuum that Home Assistant cannot reach on the local network keeps showing the current
  map: the map number and the robot position come through the Xiaomi cloud, or the vacuum's last
  reported map is kept. A vacuum that never said which map is current is reported unreachable
  instead of showing an old, deleted map; a map number missing from the vacuum's map name is read
  from its current map id (upstream #720).
- A Xiaomi vacuum that stores its maps under another Xiaomi account id than the one logged in, as
  an H40 (`xiaomi.vacuum.ov51gl`) does, gets its map instead of "404 Object Not Found": the map is
  downloaded from the path the vacuum reports (upstream #762).
- Rooms of the Xiaomi 5 Pro (`xiaomi.vacuum.ov21gl`) and any other map that repeats a room id stay
  separate instead of merging into one room (upstream PR #748 by Luciano Benitez, generalised;
  upstream #702, #657).
- No-go zones, no-mop zones and virtual walls of the S40 (`ov81gl`), 5 Pro and other Xiaomi models
  that store them as point lists are drawn (`vacuum-map-parser-xiaomi` 0.1.4; upstream #739, PR
  #748).

## 1.0.1 - 2026-11-25

### Fixed

- Ijai vacuums (`ijai.vacuum.*` and Xiaomi models on the Ijai map format) no longer fail with `TypeError: aes_decrypt() takes 2 positional arguments but 3 were given` when installed side by side with the original `xiaomi_cloud_map_extractor` (whose `v3.0.0-alpha-24` pins `vacuum-map-parser-ijai==0.1.0`). Map decryption now runs directly via `pycryptodome`, so both key formats work whether parser `0.1.0` or `0.1.1` is loaded (#9, PR #49; verified on `ijai.vacuum.v3` by Altar82).

### Changed

- Rewrote `README.md` for end users with a side-by-side comparison table and clearer installation and migration steps (PR #39).
- Added AI-agent-first problem reporting (`report-problem` skill, zero-dependency Python collector/redactor CLI, and automated issue triage, PR #40).

## 1.0.0 - 2026-11-25

The first stable release. Every open issue and pull request of the original is analysed in
[TRIAGE.md](TRIAGE.md), and the code is split into focused, tested modules.

### Fixed

- A Roborock, Viomi or Roidmi map that can't be read (corrupt or cut off) now says the map couldn't be read and keeps the last map, instead of "Unexpected error" with every entity unavailable.
- Options: entering a room id that is not a number in **Room colors** shows the error again instead of an empty next step that cleared every room colour; stored room colours show in the colour picker.
- Options: **Sizes** fills in every size, so the form can be saved without typing each one.
- The **Goto predicted path** sensor no longer fails when the vacuum reports a predicted path.
- QR login: an unexpected answer or error while getting the code ends on the retry form instead of "Unknown error".
- Dreame models with encrypted maps: a status answer without a time no longer breaks the next map request.
- `protobuf` is installed with the integration; Ijai map parsing needs it and some installations did not have it.
- A map download that hangs gives up after a minute instead of five, and one that breaks off midway keeps the last map instead of "Unexpected error".
- Dreame and Ijai maps that unpack but can't be parsed keep the last map instead of "Unexpected error".
- Logging in with a verification code no longer dead-ends:
  - after the emailed code, setup finishes even when Xiaomi sends the login on through a regional
    account address (seen on `ru` accounts) or skips a step, instead of failing with "Unable to
    determine finish location after verifyEmail" (upstream #780);
  - accounts verified by phone get the code by SMS; before, an email was requested that never came;
  - a mistyped code asks for the code again, and the form says so when Xiaomi did not send a code
    (then the verification page linked on the form is the way), instead of "check the credentials".
- After the code, setup no longer sits for minutes and then fails when a Xiaomi region never answers
  (for example `us` from Russia): each region gets 20 seconds and the vacuums of the others are
  listed (upstream #700). This also covers what the region choice of upstream PR #793 by MTrab worked
  around, so no extra setup step was added.
- A wrong password typed while Xiaomi asks for a captcha now goes back to the username and password
  form ("Xiaomi rejected the login") instead of asking for the captcha again and again; this also
  covers re-authentication after a password change (upstream #712).

### Changed

- Docs: the README's switch from Xiaomi Cloud Map Extractor matches what the import does (install
  next to the original; Repairs then lists what is left), the issue forms carry this integration's
  name and ask for diagnostics instead of a YAML configuration, and the "moved from Xiaomi Cloud Map
  Extractor" repair points at the one-click removal of the leftover YAML.

## 0.1.6 - 2026-11-25

### Changed

- The Repairs issue about the original's leftover YAML removes the block in one click: a backup copy of the file is saved next to it, only that block goes, and nothing needs a restart. When the file can't be changed safely, it says what to delete, as before. The issue title no longer repeats the integration name.

## 0.1.5 - 2026-11-25

### Fixed

- A vacuum imported from v2 YAML with `force_api` set now loads; before, setup failed with `ValueError: 'viomi' is not a valid VacuumApi`.
- The cloud connection no longer uses `locale.getdefaultlocale`, which Python 3.15 removes; the locale sent to Xiaomi stays the same, and `LC_CTYPE=utf-8` no longer fails.

### Changed

- Internal: the cloud connector, config flow, repairs, v2 YAML import and map update are split into focused modules; no behaviour change.

## 0.1.4 - 2026-11-25

### Added

- Ijai vacuums (and the Xiaomi models on the Ijai map format) can fit the map to the part the vacuum
  has explored: turn on **Configure → Image dimensions → Fit to the explored area**. The vacuum
  uploads a fixed 800×800 canvas however little of it is explored, so the floor plan used to be a
  small island in a large background. With the option on, the map is cropped to the explored area
  and enlarged to about 960 px, with the vacuum, charger, paths and room names enlarged with it. Your
  trim and scale still apply when they cut or enlarge more. It is off by default, so existing maps
  look the same until you turn it on. Based on upstream PR #794 by Korkuttum, without its bundled
  font and transparent background.
- Failures that keep happening show up under Settings → Repairs with a one-click fix, and go away by
  themselves once the problem is gone:
  - the vacuum is not in the configured Xiaomi region: the fix finds the region (and IP address and
    token) that has it and moves the entry there, without logging in again;
  - the vacuum refuses the stored token, or has not answered on the local network for 5 minutes: the
    fix offers the IP address and token Xiaomi Cloud lists now (the stored ones when Xiaomi can't be
    reached);
  - the map download keeps failing: the fix checks the region and address, and says what to do when
    they are already right.

  A login is asked for only when the saved session can't be renewed or the account no longer has
  the vacuum.
- Ijai vacuums (and the Xiaomi models on the Ijai map format, such as the S12) say when map
  saving is turned off in the Xiaomi Home app, instead of failing with "Padding is incorrect" or a
  generic map failure (upstream #759). The update message and a Repairs issue say to turn on map
  saving in the Xiaomi Home app; the last map stays on screen meanwhile, and the issue goes away
  with the next map.

### Removed

- `scripts/map_processor.py`, the offline map renderer, which has not worked since the v3 rewrite and
  was never part of the installed integration. (Upstream PR #591, a fix to its README, is therefore
  not imported.)

### Fixed

- A Dreame vacuum whose map Xiaomi Cloud sends encrypted, in a way the integration can't decrypt yet
  (dreame.vacuum.md1808, the Xiaomi Robot Vacuum-Mop 2C), failed every update with "The map update
  failed unexpectedly" ("incorrect header check" in the log, upstream #450, #757, #772). The update
  message and a Repairs issue now say that the map of this model is encrypted and can't be decrypted
  yet, so nothing in your configuration needs changing, and where support for the model is tracked.
  Any other Dreame map that can't be read now shows "The downloaded map could not be read" and is
  retried, instead of an unexpected error.
- When Xiaomi Cloud or the map storage did not answer in time, the "Failed to update" message and the
  log quoted the whole request address, including the session secret (`ssecurity`) or, during a
  login, the `clientSign`. They now show only the host and path. If you posted such a message
  publicly, change your Xiaomi account password to end that session.
- Encrypted Dreame maps: the map decryption key no longer appears in debug logs (the map parser logged
  it).
- After importing a vacuum that came from v2 YAML, Repairs now says to remove the old
  `camera: - platform: xiaomi_cloud_map_extractor` block: it shows the file, the line and the block
  (username, password and token hidden) and that removing it is safe. Left in place, it made Home
  Assistant log "Platform error: camera - Integration 'xiaomi_cloud_map_extractor' not found" at
  every start once the original was uninstalled. The "moved from Xiaomi Cloud Map Extractor" repair
  lists removing the block before uninstalling the original.
- No more "Detected blocking call" warnings: the status and map-name requests to the vacuum on the
  local network, and the map decoding and drawing, run outside Home Assistant's event loop, so a slow
  or unreachable vacuum no longer freezes Home Assistant for seconds on every update (upstream PR
  #775 by tovisb, which also covers PR #769 by its author).
- "Neither the class nor the parameter defines the mapping" is no longer logged at every start for
  Xiaomi and Ijai vacuums (upstream #791).
- A docked vacuum's map is no longer downloaded and redrawn every 10 seconds (upstream #764).
  Vacuums that report their status stop after the usual few updates once docked; vacuums that
  cannot (Viomi, Roidmi, Dreame, and the Xiaomi H50, whose status property holds the firmware
  version) are downloaded every update only while the map changes, and checked once a minute after
  three unchanged downloads.
- A Viomi (V6, V7, V8, V10, V13), Roidmi Eve Plus (v60) or Dreame (1C, F9, D9, Z10 Pro, Mop 2
  family) that starts cleaning is followed from the next update (10 seconds) instead of up to a
  minute late: the vacuum's run state is read through the Xiaomi cloud on every update, so it works
  even when Home Assistant can't reach the vacuum on the local network. When the cloud can't tell,
  the map is checked once a minute as before.
- Updates that bring the same map no longer write new states to the recorder and logbook (upstream
  #719). The `last_update_timestamp` and `last_successful_update_timestamp` attributes now change
  with the map, not with every check; diagnostics still show the last check.
- An Ijai vacuum that Home Assistant cannot reach on the local network keeps getting new maps from
  the cloud instead of keeping the first one.
- A map that failed to download at startup is retried while the vacuum is docked, instead of never.
- Roborock no longer waits after a successful map name request.
- A vacuum that is not in the configured region, or refuses the stored token, no longer starts
  re-authentication: the login was never the problem. The Repairs issue above handles it.
- Setup no longer finishes with a session that could not be saved, which made every restart ask for
  a login: the last step shows an error and one click tries again.

## 0.1.3 - 2026-11-24

### Fixed

- Setup no longer ends in "Unknown error". When the login worked but the vacuum list could not be
  loaded, a form says why (Xiaomi unreachable, session refused, unexpected answer) and one click
  tries again; a login that fails because Xiaomi can't be reached says so instead of asking you to
  check the password.
- A Xiaomi region that is down no longer reads as "No vacuums found" during setup.
- Every failed map update has a translated reason (Xiaomi unreachable, vacuum not answering on the
  network, login paused to avoid a captcha, ...), including errors that used to escape as an
  unhandled exception.

## 0.1.2 - 2026-11-24

### Fixed

- QR code login works on Home Assistant 2026.9 and later (upstream #779): the QR code and link
  stay visible while waiting instead of `MISSING_VALUE` (upstream PR #795 by david-romero), the
  flow finishes once the login is approved, and the saved session keeps the `cUserId` Xiaomi needs
  to list the vacuums after a restart (upstream PR #796 by dzabel). Works in re-authentication too.
- The QR login link opens Xiaomi's sign-in page in a signed-out browser instead of a JSON document
  (upstream PR #766 by stephenwilley).
- A QR code that expires, a declined login or Xiaomi being unreachable ends in a clear message,
  and one click shows a new code; the wait for the scan lasts as long as the code is valid
  instead of 60 seconds.

## 0.1.1 - 2026-11-24

### Added

- When a vacuum of another vendor (Roborock, Dreame, Viomi, ...) is set to the Xiaomi map format
  and its map cannot be read, Settings → Repairs offers to switch it to its own format in one
  click. Vacuums whose map works are never touched.

### Fixed

- Vacuums set up from v2 YAML (`platform: better_xiaomi_cloud_map_extractor`) get the vacuum's MAC
  as unique id, and setup fills it in for existing ones, so Home Assistant recognises the vacuum as
  already set up.
- Diagnostics no longer include the map decryption key or the signed map download URL (upstream
  #778).

## 0.1.0 - 2026-11-24

First release of this fork under its own name, based on upstream v3.0.0-alpha-24. It installs
next to the original as `better_xiaomi_cloud_map_extractor`.

### Added

- The Xiaomi cloud session renews itself with the stored passToken instead of logging in again
  with your password, so the map keeps working past the session's 30 days without a captcha or
  identity check (upstream PR #777 by chrodriguez). The session is saved after every renewal.
- When Xiaomi does need you, re-authentication says why: separate screens for a captcha and for
  identity verification (with the link to open), a one-click "log in again with the saved
  username and password", and a two-factor step that shows the verification link.
- Import from Xiaomi Cloud Map Extractor: vacuums set up in the original integration move over
  with their settings, Xiaomi login, device and entity ids, so dashboards and automations keep
  working. This includes vacuums the original imported from v2 YAML; one whose Xiaomi lookup
  failed back then asks to log in once after the import. The import works while the original is
  still installed: it disables the original's entry (nothing is deleted), and a repair then tells
  you when you can delete that entry and uninstall the original.

### Fixed

- Xiaomi-format maps no longer fail with "Incorrect AES key length" on models such as
  xiaomi.vacuum.c107, d101 or b112: the key is the last 16 characters of the model, as in the
  Xiaomi Home app. Models whose map already worked use the same key as before.
- A vacuum imported from v2 YAML without `force_api` no longer fails to set up with
  "None is not a valid VacuumApi"; the map API is detected from the model.
- Ijai vacuums (ijai.vacuum.v1, v3, v17, v18, Xiaomi S10, S12, S20 and others on the Ijai map
  format) download and decrypt their map. Fixes "Padding is incorrect",
  `FailedMapDownloadException`, "Failed to get wifi_sn from vacuum" and "sequence item 0: expected
  str instance, NoneType found":
  - vacuums whose map already worked make the same requests and use the same key as before;
  - the map key type of the Mi Home plugin is tried, with `vacuum-map-parser-ijai` 0.1.1
    (upstream PR #725 by maksp86);
  - the standard map endpoint is tried when the "pro" one has no map (upstream PRs #725, #782 by
    Korkuttum and #787 by ave-tipsy);
  - WiFi serial numbers of 19 characters, with a slash, or reported as `null` are found, and are
    read through the Xiaomi cloud when Home Assistant cannot reach the vacuum (upstream PRs #782
    and #787);
  - maps encrypted with a device id of "0" to "9", or on a shared vacuum with the logged-in
    account, decrypt (upstream PRs #792 by Altar82, #785 by fixoid, #787 and #789 by
    odegaard12);
  - a map no key decrypts keeps the last map instead of making every entity unavailable, and a
    map uploaded while cleaning no longer fails on a missing map name (upstream PR #792);
  - the Xiaomi S12 asks for a fresh map while cleaning, so the map follows the vacuum (upstream
    PR #789);
  - the cleaned rooms sensor no longer logs an error with Ijai maps (upstream PR #786 by
    Korkuttum);
  - the vacuum's local token is no longer written to the debug log (upstream PR #787).
- Setup no longer aborts with "Unknown error occurred" when the Xiaomi cloud times out while listing
  the devices of one of your homes; that home is skipped.
- Re-authentication no longer fails with "Unknown error occurred" when the vacuum's IP address
  differs from the stored one (for example a setup imported from YAML). Picking a different vacuum
  during re-authentication now stops with a message instead of rewriting the setup.
- A Xiaomi outage (an error page or HTTP 5xx) no longer asks you to log in again or reports the
  vacuum as missing; the map update is retried, and a failed background login is not repeated
  every few seconds. Debug logs no longer contain session tokens, verification links or the
  signed map URL.

### Changed

- The integration is named **Better Xiaomi Cloud Map Extractor** (domain
  `better_xiaomi_cloud_map_extractor`), and bugs go to this fork's issue tracker.
