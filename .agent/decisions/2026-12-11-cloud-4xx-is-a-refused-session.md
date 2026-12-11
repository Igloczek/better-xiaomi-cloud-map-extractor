# 2026-12-11: a 4xx from Xiaomi is a refused session; renew, log in once, then say so

From #131 (HTTP 426 on `gethome`):
- Any 4xx except 401/403/408/429 from the encrypted API counts as a refused session: passToken
  renewal, then at most one password login (a QR entry without a password goes to reauth).
- If the fresh session is refused too: `CloudRefusedException`; the status is stored with the
  session so no later update, restart or setup retry logs in again for it; a fixable Repairs issue
  `cloud_refused` names status and region and offers reauth; the first good map clears it.
- 5xx, 408, 429 and network errors stay outages and never log in.

Why: an outage message ("could not be reached") is wrong when Xiaomi answered, and an unbounded
login loop risks captchas and verification codes on the user's account.

Source: [#130](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/130), [#131](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/131).
