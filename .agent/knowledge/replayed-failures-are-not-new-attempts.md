# A skipped update can repeat a saved failure

While backing off, and on a docked vacuum whose failure no map status shows, `get_data` raises the last
download's exception again on every skipped update. `connector.replayed_failure` is then True. A log meant once per
failed attempt must check it. The repair counters (`issues.async_report_update`) still count repeats.
Source: https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/236
