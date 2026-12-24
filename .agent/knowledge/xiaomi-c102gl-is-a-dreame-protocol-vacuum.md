# Xiaomi X20+ (xiaomi.vacuum.c102gl) is a Dreame-protocol vacuum

The X20+ is built by Dreame and sold under the `xiaomi.vacuum.` prefix, so its entries store the
Xiaomi map format. Its miot-spec instance (`urn:miot-spec-v2:device:vacuum:0000A006:xiaomi-c102gl:1`)
has no Xiaomi map property. It has the Dreame map service 6 instead: 1 map-data, 2 frame-info,
3 object-name (notify only, `"<uid>/<did>/<name>,<key>"`), 4 map-extend-data, and the actions
1 map-req and 2 update-map. In the Xiaomi class it fell back to map "0", and
`get_interim_file_url_pro` answered HTTP 200 without a URL.

Since #188 the entry keeps `XIAOMI` and `connector/platforms.py` `vacuum_class` routes the model to
`XiaomiDreameCloudVacuum`. The 6/3 history (`/user/get_user_device_data`, key `6.3`) alone orders the
uploads. The map-req action makes the vacuum upload; the name in its answer
is used only for the first map, when the history has none. The map is a Dreame I-frame; an upload with a key is
AES-CBC encrypted with sha256(key)[:32], one without a key is not encrypted.

**Where the IV came from:** `OFULk9To37qRdXY3`, from public decoders, not checked against the plugin. Confirmed on 2026-12-23:
1.4.0-alpha.188.1 drew the maps of two c102gl vacuums (server de) with it (#188). The model's Xiaomi Home plugin was not read: the
download needs a signed-in account, and home.miot-spec.com no longer links plugins. Several
independent open decoders use this value for c102gl, and the same value for c102cn, d103cn, d110ch
and dreame r2210. A c102gl owner reports that it opens the map with rooms
(letitbe-dull/xiaomi-vac#99). Another public decoder
(roquerodrigo/xiaomi-vacuum-sdk#14) saw unencrypted c102gl uploads (no key, plain base64 zlib) on
firmware 4.5.6_1087, so both forms are read.

**Not known: do uploads made on a map request appear in the 6/3 history?** Public sources read on
2026-12-22 don't settle it: Tasshack's dreame-vacuum takes the name from the action's answer or from
the history, and letitbe-dull/xiaomi-vac reads only the history. During a clean it doesn't matter: the
vacuum uploads by itself, the map refreshed about every 21 s, and one came about 11 s after "Force map
update" (#188, 2026-12-23), which therefore doesn't settle it. It decides what "Force map update"
brings on a docked vacuum, not reported yet. `health` → `stages` → `map_request` in a
reporter's diagnostics answers it (how to read it:
[decision](../decisions/2026-12-22-map-request-health-stage.md)). The alternative lookup, which also
compared the names the vacuum gives, kept drawing older maps in reviews of #191.

**Accepted limit, reopen on evidence:** when the history stays empty although the vacuum uploads, only the
first map is drawn (from the name in the action's answer, which has no time) and later updates fail visibly.
Drawing later unlisted uploads could bring an older map back. Reopen it if a report's diagnostics show an empty
history (`map_name` detail `history: empty`) while `map_request` says the vacuum named an upload (`named_upload: true`).

The other `_C102CN` models (c102cn, d103cn, d110ch) are probably the same, but nobody has tested
them, so they stay on the Xiaomi class until an owner asks.

Sources: [#188](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/188),
upstream [#558](https://github.com/PiotrMachowski/Home-Assistant-custom-components-Xiaomi-Cloud-Map-Extractor/issues/558).
