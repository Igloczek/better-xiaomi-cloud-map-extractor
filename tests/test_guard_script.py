"""Tests for scripts/guard: the regression guard run before every alpha and stable release."""

from __future__ import annotations

from importlib.machinery import SourceFileLoader
import importlib.util
from pathlib import Path

import pytest

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "guard"
_loader = SourceFileLoader("guard_script", str(SCRIPT_PATH))
_spec = importlib.util.spec_from_loader("guard_script", _loader)
guard = importlib.util.module_from_spec(_spec)
_loader.exec_module(guard)

ROOT = Path(__file__).resolve().parent.parent
MODULE = guard.INTEGRATION + "coordinator.py"

DIFF = f"""\
diff --git a/{MODULE} b/{MODULE}
index 1111111..2222222 100644
--- a/{MODULE}
+++ b/{MODULE}
@@ -10,0 +11,3 @@ class Coordinator:
+    a
+    b
+    c
@@ -40 +43 @@ def x():
-    old
+    new
@@ -60,2 +63,0 @@ def y():
-    gone
-    gone
diff --git a/{guard.INTEGRATION}removed.py b/{guard.INTEGRATION}removed.py
deleted file mode 100644
--- a/{guard.INTEGRATION}removed.py
+++ /dev/null
@@ -1,2 +0,0 @@
-x = 1
-y = 2
"""


def test_every_real_path_test_exists() -> None:
    assert [test for test in guard.REAL_PATH_TESTS if not (ROOT / test).is_file()] == []


def test_changed_lines_are_the_added_lines_of_the_new_file() -> None:
    # Pure deletions add nothing to cover; a deleted file is not listed.
    assert guard.changed_lines(DIFF) == {MODULE: {11, 12, 13, 43}}


def test_only_changed_lines_no_test_ran_are_uncovered() -> None:
    changes = {MODULE: {11, 12, 13, 43}, guard.INTEGRATION + "never_imported.py": {1, 2}}
    coverage = {"files": {MODULE: {"executed_lines": [11, 13], "missing_lines": [12, 43, 99]}}}

    assert guard.uncovered(changes, coverage) == {
        MODULE: [12, 43],
        guard.INTEGRATION + "never_imported.py": [1, 2],
    }


def test_absolute_coverage_paths_match_the_diff() -> None:
    coverage = {"files": {str(ROOT / MODULE): {"executed_lines": [5], "missing_lines": []}}}

    assert guard.uncovered({MODULE: {5}}, coverage) == {}


@pytest.mark.parametrize(("lines", "text"), [([1, 2, 3, 7, 9, 10], "1-3, 7, 9-10"), ([4], "4")])
def test_ranges(lines: list[int], text: str) -> None:
    assert guard.ranges(lines) == text


def test_a_missing_base_cannot_run(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[list[str]] = []
    monkeypatch.setattr(guard, "run", lambda cmd: ran.append(cmd) or 0)

    assert guard.main(["no-such-ref-for-the-guard"]) == guard.CANNOT_RUN
    assert ran == []
