# 2026-12-24: an entry without a region uses the one its vacuum was found in

A YAML import can leave the region open. Map requests and commands then go to the region the vacuum was
found in, not to the login's ([#206](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/206), [#217](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/217)). A stored region is never
overridden. Found in our own review; no user report.

The listing found can be a stale copy ([region-flips-to-cn](../knowledge/region-flips-to-cn.md)), because
the vacuum's own region may not have answered. So when it was not online, a failed download has the vacuum
looked up again (`_leave_stale_copy`), at most every five minutes, or at once with "Force map update". It
moves only to a region that lists the vacuum as online; any other answer changes nothing.

Rejected:

- **Failing the setup while a region is down**: one region's outage would stop vacuums in all the others.
- **Rebuilding the vacuum when nothing shows it moved**: the region found first may be right and only down
  now, and a rebuilt vacuum forgets what it was told so far. Only a new region or a new owner (the map's
  name holds the owner's id) rebuilds it.
- **Looking it up at every update**: a vacuum that is switched off can fail every update, and each lookup
  asks every region.
- **Starting a login when that lookup gets a session error** (decided 2026-12-25): one region can reject a
  session that the vacuum's own region accepts. In a simulated hour with the vacuum's region down and one
  other region answering 403, that made 12 renewals or password logins, and repeated password logins make Xiaomi ask for a
  captcha. The map request right after the lookup recovers a session that really expired.

Accepted: once moved, the vacuum stays in the region that lists it online even if the map fails there, as
after a first setup. The `map_download_failing` repair then looks the region up.
