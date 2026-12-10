"""The test suite's own layout: shared helpers live in helper modules, not in test modules.

A test module that imports from another one runs that module's autouse fixtures in a second place
(the `no_map_parsing` patch did), collects any test it imports twice, and breaks when the other
module is renamed or split. Shared code goes in `tests/` helper modules and shared fixtures in
`conftest.py`, which pytest loads itself and nothing imports.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

TESTS = Path(__file__).parent


def _relative_imports(path: Path) -> list[tuple[int, str]]:
    return [
        (node.lineno, node.module or "")
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.ImportFrom) and node.level == 1
    ]


@pytest.mark.parametrize("path", sorted(TESTS.glob("*.py")), ids=lambda path: path.name)
def test_nothing_imports_a_test_module_or_conftest(path: Path) -> None:
    wrong = [
        f"{path.name}:{line} imports .{module}"
        for line, module in _relative_imports(path)
        if module.startswith("test_") or module == "conftest"
    ]
    assert not wrong, "move what is shared into a tests/ helper module or a conftest fixture"
