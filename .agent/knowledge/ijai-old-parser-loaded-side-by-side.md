# Ijai: the original integration can keep an old parser loaded

Installed next to the original `xiaomi_cloud_map_extractor` (v3.0.0-alpha-24), Home Assistant's
Python may hold `vacuum-map-parser-ijai==0.1.0`, whose `aes_decrypt` takes 2 arguments and
hardcodes hex keys, not 0.1.1+'s 3. So the fork decrypts Ijai maps itself with pycryptodome
(`vacuum_ijai.py`) instead of importing the parser's decryptor. Keep it that way when bumping the
parser; tests simulate 0.1.0.

Source: [#49](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/49), [#9](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/9).
