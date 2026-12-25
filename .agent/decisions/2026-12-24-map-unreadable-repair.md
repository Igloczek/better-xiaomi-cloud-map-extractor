# 2026-12-24: `map_unreadable` repair for maps that can't be read (council, 4 rounds)

Issue #209: a map that downloads but can't be read raised nothing unless the entry was stored in the
Xiaomi format and its vendor had its own. The council agreed on the following.

**A new key.** No existing repair is true here: `map_download_failing` says Xiaomi has no map to hand
out, `map_encrypted` that the configuration is fine, `unsupported_model` that no release reads the model.
It is a non-fixable WARNING: no fix flow could do anything true.

**Trigger.** Three unreadable maps, the first at least 5 minutes old. Retries come
10 s apart at first, so three in a row can be the same damaged upload. Only a readable map or other settings
start over: with a reset on every other failure, alternating failures would never raise anything.

**Another format that fits comes first.** Any stored format that differs from the model's own gets
`wrong_map_format`, not only Xiaomi: a Viomi S9 stored as Viomi is one click from the Roidmi parser
(tried only with a synthetic map in the layout upstream #746 describes, never a real capture). The
immediate offer for entries stored as Xiaomi stays as it was. A format that has read a map since
Home Assistant started is not doubted: a damaged upload of a docked vacuum is downloaded for hours, and the offer (or "try the other
formats") would break a setup that works. Known limit: a restart forgets that the
format worked, so a damaged upload right after one can still bring up the offer.

**One explanation at a time.** `map_saving_disabled` and `map_encrypted` say why no map can be read, so they
replace this one and start its count over. Three unreadable maps without either mean the cause is outdated
(map saving was turned on again), so this one then replaces it.

**Text.** It never says the configuration is fine or that a new login won't help (a wrong format, trims
and Ijai keys disprove the first; the second can't be ruled out for Ijai). It asks nobody to post the
diagnostics file: `device_data` in it holds the last map picture and room names. Only its `health` part
goes into a public report. A model this version doesn't recognise has its own text
(`map_unreadable_unknown_model`, same issue id): try the other formats, then request support.

**Left out.** A `wrong_map_format` helper shared with `async_check_map_format`: #198 rewrites that
function, so the two are joined after it. Leaving the map picture out of diagnostics changes their
shape and needs its own council.
