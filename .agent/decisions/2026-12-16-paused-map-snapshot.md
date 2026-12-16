# Keep the displayed map only with permission and paused updates

[Issue #172](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/172)
describes two manually corrected maps replaced at startup. The cause of missing rooms
on a fresh download remains unknown.

The API council agreed on per-entry `map_updates.keep_map_when_paused`, absent or false
by default. The existing Update map switch owns the pause. A second switch would give
conflicting instructions and skipping only the initial download would allow the next poll
to replace the map. A disabled switch still means automatic updates.

Restore the rendered image, calibration and exposed sensor readings together, before
the first refresh. Raw vendor bytes cannot reproduce live overlays or encrypted maps
without fresh input. Save only while paused, replace on successful Force, and delete
on resume, opt-out or removal. Missing or invalid snapshots need an explicit Force
instead of silently downloading. Older releases ignore this option and resume their
usual startup download. Turn the option off before downgrading to remove the local copy.
