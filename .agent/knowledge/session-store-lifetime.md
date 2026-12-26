# Home Assistant storage and entry lifetime

Home Assistant serializes writes per `Store` instance. Two instances with the same key
have separate locks. Keep coordination in `store.py` where all callers share the same
normalized key. A YAML import may have no MAC until its first successful login, so its
removal hook cannot always identify the store. Initial setup can run before registration.

See [#228](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/228)
and `tests/test_session_ownership.py`.
