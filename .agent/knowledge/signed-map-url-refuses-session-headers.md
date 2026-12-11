# The map URL is pre-signed storage: send it no session headers

The URL from `getmapfileurl` / interim file calls is pre-signed object storage (S3/OSS style).
The signature covers `Content-Type` (and `Content-MD5`), so any extra header such as the session's
`Content-Type: application/x-www-form-urlencoded` or app `User-Agent` gets HTTP 403.

1.1.0 (#127) routed the download through the session request helper and every vendor's map
download returned 403; 1.1.1 (#136) went back to a plain GET. The fake cloud's object storage in
the tests now refuses those headers like S3, so this class is caught for every vendor.

Symptom in diagnostics `health`: `map_name` and `map_url` ok, `map_download` `http_403` in the
same second.

Sources: [#135](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/135), [#136](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/136).
