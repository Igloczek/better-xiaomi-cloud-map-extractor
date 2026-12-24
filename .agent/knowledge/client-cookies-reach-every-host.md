# Two harmless client cookies reach every host; left as it is

`_new_session_data` (`connector/xiaomi_cloud/session.py`) sets the `deviceId` and `sdkVerdion` cookies
with `URL("mi.com")` and `URL("xiaomi.com")`. Without a scheme these URLs have no host, so aiohttp keeps
them as shared cookies and sends them to every host, the map storage included:

```python
jar = CookieJar()
jar.update_cookies({"deviceId": "x"}, URL("mi.com"))
jar.update_cookies({"serviceToken": "x", "userId": "x"}, URL("https://api.io.mi.com"))
jar.filter_cookies(URL("https://example.org/map"))  # deviceId only
```

`serviceToken` and `userId`, which the client sets with a full URL, stay on their own hosts.

Decided on 2026-12-24 not to fix it. What leaks is a random id the client made up and an SDK version, no
credential. A fix changes what every login sends, and logins can't be tested in all regions.

Reopen it when a secret is set the same way, or when a login rework touches these cookies anyway.

Found in the review for [#196](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/196).
