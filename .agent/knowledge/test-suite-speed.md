# The test suite is bound by Home Assistant's per-test setup

The suite (about 1000 tests) is slow because of Home Assistant's per-test fixture setup, not
because of single slow tests. `scripts/verify` runs it on xdist workers (`-n auto`), which roughly
halves wall time; each worker costs several seconds to boot, so `--changed` selections under about
40 KB of test source run serially (`PARALLEL_MIN_BYTES`). `VERIFY_WORKERS=0` forces a serial run.

While iterating, run the affected files directly (`.venv/bin/pytest tests/test_x.py` or `-k`), then
`scripts/verify --ci` once on the head you push.

Any change under `custom_components/` runs the full suite in `--changed`: most tests reach an
integration module through Home Assistant setup and config flows, never by name, so no file mapping
can pick them safely (`tests/test_verify_script.py`).
