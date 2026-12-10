"""Tests for scripts/verify: which tests --changed runs for a changed file."""

from __future__ import annotations

from importlib.machinery import SourceFileLoader
import importlib.util
import os
from pathlib import Path
import subprocess

import pytest

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "verify"
_loader = SourceFileLoader("verify_script", str(SCRIPT_PATH))
_spec = importlib.util.spec_from_loader("verify_script", _loader)
verify = importlib.util.module_from_spec(_spec)
_loader.exec_module(verify)

INTEGRATION = verify.INTEGRATION


@pytest.mark.parametrize(
    "path",
    [
        "pyproject.toml",
        "requirements_test.txt",
        "requirements_test_min.txt",
        ".python-version",
        "scripts/verify",
        ".github/workflows/tests.yml",
        "tests/conftest.py",
        "tests/fake_xiaomi.py",
        "tests/fixtures/xiaomi/map.json",
        INTEGRATION + "__init__.py",
        INTEGRATION + "const.py",
        INTEGRATION + "manifest.json",
        INTEGRATION + "translations/en.json",
        # Tests reach integration modules through Home Assistant setup, rarely by name.
        INTEGRATION + "options_flow.py",
        INTEGRATION + "flow/login.py",
        INTEGRATION + "migration.py",
        INTEGRATION + "connector/xiaomi_cloud/login_credentials.py",
        INTEGRATION + "connector/vacuums/__init__.py",
        "scripts/some_new_tool.py",
    ],
)
def test_core_and_unmapped_files_need_the_full_suite(path: str) -> None:
    assert verify.related_tests(path) is None


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("tests/test_config_flow.py", "tests/test_config_flow.py"),
        ("tests/test_verify_script.py", "tests/test_verify_script.py"),
        ("scripts/agent-report/core.py", "tests/test_agent_report.py"),
        (".agents/skills/report-problem/SKILL.md", "tests/test_agent_report.py"),
        ("scripts/update_installs_chart.py", "tests/test_installs_chart.py"),
        ("CHANGELOG.md", "tests/test_manifest_version.py"),
        ("README.md", "tests/test_minimum_homeassistant.py"),
        ("hacs.json", "tests/test_minimum_homeassistant.py"),
    ],
)
def test_changed_file_runs_the_tests_that_use_it(path: str, expected: str) -> None:
    tests = verify.related_tests(path)
    assert tests is not None
    assert expected in tests


@pytest.mark.parametrize("path", ["FORK.md", "AGENTS.md", ".github/workflows/release.yaml", "tests/test_deleted.py"])
def test_docs_and_deleted_tests_run_no_tests(path: str) -> None:
    assert verify.related_tests(path) == set()


@pytest.fixture
def isolated_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep git in tmp_path: no GIT_DIR from a hook, no global signing or hooks config."""
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.mark.usefixtures("isolated_git")
def test_changed_files_include_renames_untracked_and_spaced_paths(tmp_path: Path, monkeypatch) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q", "-b", "master")
    git("config", "user.email", "verify@example.invalid")
    git("config", "user.name", "verify")
    (tmp_path / "old_name.py").write_text("x = 1\n")
    git("add", ".")
    git("commit", "-qm", "base")
    git("mv", "old_name.py", "new_name.py")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test new.py").write_text("")
    monkeypatch.setattr(verify, "ROOT", tmp_path)
    monkeypatch.setattr(verify, "BASE_REF", "HEAD")

    assert verify.changed_files() == ["new_name.py", "old_name.py", "tests/test new.py"]


@pytest.mark.usefixtures("isolated_git")
def test_changed_files_is_unknown_without_the_base(tmp_path: Path, monkeypatch) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    monkeypatch.setattr(verify, "ROOT", tmp_path)
    monkeypatch.setattr(verify, "BASE_REF", "origin/master")

    assert verify.changed_files() is None


def test_verify_type_checks_the_integration_before_the_tests(monkeypatch) -> None:
    """CI runs scripts/verify; mypy (pyproject.toml [tool.mypy]) is part of it, like ruff."""
    ran: list[str] = []
    monkeypatch.setattr(verify, "run", lambda cmd, env=None: ran.append(Path(cmd[0]).name) or 0)
    monkeypatch.setattr(verify, "pytest", lambda tests, extra: ran.append("pytest") or 0)
    monkeypatch.setattr("sys.argv", ["verify", "--full"])

    assert verify.main() == 0
    assert ran == ["ruff", "mypy", "pytest"]


def test_a_type_error_fails_verify_without_running_the_tests(monkeypatch) -> None:
    ran: list[str] = []
    monkeypatch.setattr(
        verify, "run", lambda cmd, env=None: ran.append(Path(cmd[0]).name) or (1 if ran[-1] == "mypy" else 0)
    )
    monkeypatch.setattr(verify, "pytest", lambda tests, extra: ran.append("pytest") or 0)
    monkeypatch.setattr("sys.argv", ["verify", "--full"])

    assert verify.main() == 1
    assert "pytest" not in ran
