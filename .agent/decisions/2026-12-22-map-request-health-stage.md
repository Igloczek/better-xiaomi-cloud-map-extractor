# 2026-12-22: `map_request` health stage: does a requested upload reach the history (council)

Raised by #188. On the X20+ the upload history alone says which map is newest, and a map request only
makes the vacuum upload. Whether such an upload ever appears in that history is not known, and it
decides whether the design can stay. An accepted request that brought nothing read `ok`, like success.
The stage is additive, so the schema version stays 1.

**Stage `map_request`.** Recorded once per request sent, after the history was read again:

- `ok` / `new_upload`: the history lists an upload newer than the one shown that it did not list before.
- `degraded` / `no_new_upload`: it was read and lists none.
- `degraded` / `history_unavailable`: before or after, it could not be read or gave an answer older than
  the map shown, so there is no verdict.
- `failed` / why the request was not accepted (`api_code_…`, `result_code_…`, `http_…`, `error_…`,
  `no_response`, `unreadable`).

Detail, on accepted requests only: `named_upload`, whether the answer named an upload; `null` when it
gave a name in an unknown form.

**Reading it.** `no_new_upload` means "not by the re-read", never "never".

- After "Force map update" on a docked vacuum, `ok` means requested uploads are listed.
- Forced twice, a minute apart: `ok` or a newer map at the second press means they are listed late;
  neither means they are not listed.
- One later file: `map_name` `last_at` minus `upload_age_s` just after `map_request` `last_at` means the
  upload was listed late (a few seconds' difference proves nothing: Xiaomi's clock and Home Assistant's).
- The history is read again for up to 3.5 s only while an upload the answer named is not listed. When it
  named none, one already listed or one in an unknown form, there is a single read, so `no_new_upload`
  is weak evidence there.
- While cleaning, one `ok` proves nothing (the vacuum also uploads by itself): compare the counts.

**A stage, not a key in `map_name`.** It is written only when a request is sent, so the hourly idle
check does not erase it, and it has counts and times. `degraded` raises no repair and fails no update.

**Left out.** Whether names are used again (two files show it: `map_name` in the map data) and whether
the history went back (`map_name` `lookup_failed` with `older_answer` says so).

**Event buffer.** `EVENT_MERGE_WINDOW` is 4: an upload that stays unavailable records four stages per
update, which would otherwise flush the 40 slots.

Sources: [#188](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/188),
[#191](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/191).
