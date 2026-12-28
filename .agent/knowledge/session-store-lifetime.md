# Home Assistant storage and entry lifetime

Home Assistant serializes writes per `Store` instance. Different instances for the same
file need a shared lock keyed by normalized MAC. First login and adoption keep a missing
MAC in memory so removal can find the file while the save runs. Home Assistant
cannot persist the selection until the flow commits the verified login.
A pending selection cannot preserve a peer's login.
A verified write commits it even if the caller was cancelled during the write.
The flow applies account and device changes before propagating cancellation,
including when reauthentication kept the existing MAC.
Failure discards the staged MAC, preserving concurrent settings changes. A
renewal rechecks the MAC after I/O before it can postpone deletion or cache a retry.
Only one login can claim an entry at a time. Setup waits for first login before
moving entities. An explicit login invalidates older renewal callbacks for that MAC,
even if the entry and vacuum stay the same. Every verified renewal clears cached
retries across peers. Switching a duplicate entry rechecks the old vacuum after
the switch because its last peer may have left during verification.
An explicit login snapshots a committed owner's payload before writing, so a failed
readback can restore it while the same lock still excludes other writers. If the
restored login cannot be verified, remove the unverified session and keep the
previous payload in memory for the remaining owners to retry.

Home Assistant can log a write or serialization error and return from `Store.async_save`
normally. Read back through a fresh store under the same lock and compare the payload
before treating a login as saved. A map downloaded with an unsaved background login
after restart must still leave the original available for rollback. During shutdown,
Home Assistant defers new saves until final write. Reject them before submission,
because otherwise a deferred write can run after removal releases the lock.

A confirmed import holds the original session in memory until setup for the same source
and MAC takes it. Closing the flow discards any unused session. Only the normal setup
form saves before registration so it can report a failed write to the user.
Home Assistant saves the confirmed source entry ID and modification time as a
discovery key with the replacement. Setup can resume before the first session
write without disabling a source whose settings have since changed.
Setup clears that key immediately before disabling the source so a later
manual re-enable is respected. It checks the source, account and login again
after reading the session and recording the transfer. Setup records both entry IDs in a private per-vacuum store.
For a session transfer the original stays enabled until setup verifies either
this record or the destination session. Repairs uses the same in-memory retry
as the map update. After restart this record distinguishes a confirmed but unfinished import from an
ordinary setup with identical settings. A Repairs link alone cannot authorize a copy.
Retry the confirmed import first. Recheck that the source is still disabled and
linked after reading it. If the source is gone or a newer login completed during
the read, use the saved destination. A successful save or
last-owner removal retires the record. If the original is unreadable, setup can still
log in normally. No account credentials are stored in the confirmation record.

## Overlapping operations for one vacuum

The order below follows the lock in `store.py`. A removal checks for existing peers
before queuing deletion. A verified successor write advances the lock's revision and
survives a queued deletion. Registration alone cannot inherit the old file.
Started storage operations finish even if the caller is cancelled.

| Pair | Result |
| --- | --- |
| Save and save | The last eligible write wins. A removed entry cannot start a write. |
| Save and removal | Removal clears the departing entry's write. A committed peer or a successful successor keeps its login. |
| Save and read | A read sees the previous value or the completed write, in lock order. |
| Removal and removal | The last owner to leave triggers deletion. Repeated deletion is harmless. |
| Removal and read | A read queued after deletion sees no session. An earlier reader cannot save after its entry leaves. |
| Read and read | Both see the same value unless a save or deletion intervenes. |

See [#228](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/228),
`tests/test_session_ownership.py` and `tests/test_import_original.py`.
