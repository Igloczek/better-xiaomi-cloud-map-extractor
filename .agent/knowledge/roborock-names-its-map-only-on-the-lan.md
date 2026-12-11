# Roborock names its map only over the LAN

A Roborock's map name (`get_map_v1`) and status (`get_status`) come from python-miio on the local
network. A Roborock Home Assistant can't reach on the LAN gets no map and no idle check. Getting
them through the cloud RPC (`/v2/home/rpc/<did>`, upstream #601) is in open PR #22, modelled on the
LAN answers, not captured: it needs an off-LAN Roborock owner to test a pre-release.

Support answer: check the vacuum's IP and token (Reconfigure, no login needed since 1.1.0) and
that Home Assistant can reach it.

Source: [#22](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/22), [#24](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/24).
