# Xiaomi X20+ (xiaomi.vacuum.c102gl) is a Dreame-protocol vacuum

The X20+ is built by Dreame and sold under the `xiaomi.vacuum.` prefix, so its entries store the
Xiaomi map format. Its miot-spec instance (`urn:miot-spec-v2:device:vacuum:0000A006:xiaomi-c102gl:1`)
has no Xiaomi map property. It has the Dreame map service 6 instead: 1 map-data, 2 frame-info,
3 object-name (notify only, `"<uid>/<did>/<name>,<key>"`), 4 map-extend-data, and the actions
1 map-req and 2 update-map. In the Xiaomi class it fell back to map "0", and
`get_interim_file_url_pro` answered HTTP 200 without a URL.

Since #188 the entry keeps `XIAOMI` and `connector/platforms.py` `vacuum_class` routes the model to
`XiaomiDreameCloudVacuum`. It reads the 6/3 history (`/user/get_user_device_data`, key `6.3`), else
the map-req action. The map is a Dreame I-frame, AES-CBC with key sha256(key)[:32].

**Where the IV came from:** `OFULk9To37qRdXY3`, from public decoders, not checked against the plugin (Chief of staff accepted that for the #188 alpha). The model's Xiaomi Home plugin was not read: the
download needs a signed-in account, and home.miot-spec.com no longer links plugins. Several
independent open decoders use this value for c102gl, and the same value for c102cn, d103cn, d110ch
and dreame r2210. A c102gl owner reports that it opens the map with rooms
(letitbe-dull/xiaomi-vac#99). The alpha for #188 is the first confirmation in this project; until a
reporter confirms it, treat the IV as reported, not verified. Another public decoder
(roquerodrigo/xiaomi-vacuum-sdk#14) saw unencrypted c102gl uploads (no key, plain base64 zlib) on
firmware 4.5.6_1087, so both forms are read.

The other `_C102CN` models (c102cn, d103cn, d110ch) are probably the same, but nobody has tested
them, so they stay on the Xiaomi class until an owner asks.

Sources: [#188](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/188),
upstream [#558](https://github.com/PiotrMachowski/Home-Assistant-custom-components-Xiaomi-Cloud-Map-Extractor/issues/558).
