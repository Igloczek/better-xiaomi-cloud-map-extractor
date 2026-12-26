# Home Assistant storage and entry lifetime

Home Assistant serializes writes per `Store` instance. Two instances with the same key
have separate locks. Keep coordination in `store.py` where all callers share the same
normalized key. A YAML import may have no MAC until its first successful login, so its
removal hook cannot always identify the store. Initial setup can run before registration.

See [#228](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/228)
and `tests/test_session_ownership.py`.

## Overlapping operations for one vacuum

The order below is the order in which operations acquire the shared lock. An owner save
uses an entry with a known MAC. A first login uses a registered entry still waiting for its
MAC. Copy means an import from the original integration. An initial setup with no entry
can save before registration. A read sees the last completed storage operation.

| Pair | Result |
| --- | --- |
| Owner save and owner save | The last registered writer wins. A removed writer is skipped. |
| Owner save and first login | The later eligible write wins. A first login records its entry before releasing the lock. |
| Owner save and copy | A configured owner blocks the copy. A later owner save replaces an earlier copy. |
| Owner save and removal | Removal clears the departing owner's write. A subsequent save by that owner is rejected. An existing peer keeps the session. |
| Owner save and read | A read ahead of the save sees the previous value. A read behind it sees the completed write. |
| First login and first login | The later eligible writer wins. A removed first writer cleans up before the next write if no configured peer remains. |
| First login and copy | A live first writer blocks a queued copy. A first login behind a copy writes its own session. |
| First login and removal | Removal behind a live first writer preserves its login. Removal ahead clears the previous session before the login writes. A removed first writer cannot claim the file. |
| First login and read | A read behind login waits for the write and any stale-owner cleanup. An earlier read sees the old value. |
| Copy and copy | Each checks the destination under the lock. Until registration, a later eligible copy can replace the earlier copy. |
| Copy and removal | A copy queued behind removal checks the destination anew. A copy before removal has no registered owner of its own until setup registers it. |
| Copy and read | An earlier read sees the prior value. A later read sees the copy if accepted. |
| Removal and removal | The last owner to leave triggers deletion. Repeated deletion of an absent file is harmless. |
| Removal and read | A read behind deletion sees no session. An earlier read can return the prior value, but its removed caller cannot save it again. |
| Read and read | Both see the same value absent an intervening write or deletion. |

The FIFO lock orders a queued first login ahead of a later removal. Its writer is retained
only for the lifetime of overlapping operations. Checking the writer after the write avoids
treating a cancelled waiter as a claim. A new registration alone cannot inherit an old
session while deletion is queued. See the first-login and cancelled-removal tests in
`tests/test_session_ownership.py` and the destination check in `tests/test_import_original.py`.
