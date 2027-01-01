# A skipped update can repeat a saved failure

While backing off, and on a docked vacuum whose failure no map status shows, `get_data` raises the last
download's exception again on every skipped update. `connector.replayed_failure` is then True. Anything the
coordinator does once per failed attempt (a log with a traceback, a counter) must check it.
Source: https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/236
