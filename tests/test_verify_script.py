"""Tests for scripts/verify: which tests --changed runs for a changed file."""

from __future__ import annotations

from importlib.machinery import SourceFileLoader
import importlib.util
import os
import re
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
        (".github/workflows/release.yaml", "tests/test_release_versions.py"),
        ("scripts/guard", "tests/test_guard_script.py"),
    ],
)
def test_changed_file_runs_the_tests_that_use_it(path: str, expected: str) -> None:
    tests = verify.related_tests(path)
    assert tests is not None
    assert expected in tests


@pytest.mark.parametrize("path", ["FORK.md", "AGENTS.md", "ROADMAP.md", "tests/test_deleted.py"])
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
    monkeypatch.setenv("VERIFY_VENV", "/venv")
    monkeypatch.setattr(verify, "tool", lambda name: name)

    assert verify.main() == 0
    assert ran == ["ruff", "mypy", "pytest"]


@pytest.mark.parametrize("mode", ["--full", "--changed"])
def test_a_local_run_builds_the_venv_ci_would_install(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    """Without a given venv, --full and --changed test in .venv as ensure_venv builds it, never a stale one."""
    ran: list[str] = []
    monkeypatch.delenv("VERIFY_VENV", raising=False)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(verify, "ensure_venv", lambda ha: ran.append(f"ensure_venv {ha}") or verify.ROOT / ".venv")
    monkeypatch.setattr(verify, "tool", lambda name: name)
    monkeypatch.setattr(verify, "run", lambda cmd, env=None: ran.append(Path(cmd[0]).name) or 0)
    monkeypatch.setattr(verify, "select_tests", list)
    monkeypatch.setattr(verify, "pytest", lambda tests, extra: ran.append("pytest") or 0)
    monkeypatch.setattr("sys.argv", ["verify", mode])

    assert verify.main() == 0
    assert ran[:3] == ["ensure_venv latest", "ruff", "mypy"]


@pytest.mark.parametrize("given", [{"VERIFY_VENV": "/venv"}, {"CI": "true"}])
def test_a_given_venv_or_ci_is_used_as_it_is(monkeypatch: pytest.MonkeyPatch, given: dict[str, str]) -> None:
    """--ci's legs pass their venv in VERIFY_VENV; CI installs its own environment."""
    monkeypatch.delenv("VERIFY_VENV", raising=False)
    monkeypatch.delenv("CI", raising=False)
    for name, value in given.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(verify, "ensure_venv", lambda _ha: pytest.fail("built a venv"))
    monkeypatch.setattr(verify, "tool", lambda name: name)
    monkeypatch.setattr(verify, "run", lambda cmd, env=None: 0)
    monkeypatch.setattr(verify, "pytest", lambda tests, extra: 0)
    monkeypatch.setattr("sys.argv", ["verify", "--full"])

    assert verify.main() == 0


def test_a_venv_that_cannot_be_built_fails_the_run(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.delenv("VERIFY_VENV", raising=False)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(verify, "ensure_venv", lambda _ha: "uv is not installed, so .venv cannot match")
    monkeypatch.setattr(verify, "run", lambda cmd, env=None: pytest.fail("ran a tool"))
    monkeypatch.setattr("sys.argv", ["verify", "--changed"])

    assert verify.main() == 1
    assert "verify: uv is not installed" in capsys.readouterr().out


def test_a_type_error_fails_verify_without_running_the_tests(monkeypatch) -> None:
    ran: list[str] = []
    monkeypatch.setattr(
        verify, "run", lambda cmd, env=None: ran.append(Path(cmd[0]).name) or (1 if ran[-1] == "mypy" else 0)
    )
    monkeypatch.setattr(verify, "pytest", lambda tests, extra: ran.append("pytest") or 0)
    monkeypatch.setattr("sys.argv", ["verify", "--full"])
    monkeypatch.setenv("VERIFY_VENV", "/venv")
    monkeypatch.setattr(verify, "tool", lambda name: name)

    assert verify.main() == 1
    assert "pytest" not in ran


# --ci: every check CI runs, locally, before a push.


def _workflows() -> dict[str, dict]:
    import yaml

    root = SCRIPT_PATH.parent.parent / ".github" / "workflows"
    return {path.name: yaml.safe_load(path.read_text(encoding="utf-8")) for path in sorted(root.glob("*.y*ml"))}


def test_every_workflow_that_checks_a_push_has_a_local_leg() -> None:
    """A workflow that can turn a push or pull request red must run in scripts/verify --ci too."""
    checking = {
        name
        for name, workflow in _workflows().items()
        # PyYAML reads the bare key "on" as True.
        if {"push", "pull_request"} & set(workflow.get(True) or workflow.get("on") or {})
    }
    assert checking == set(verify.CI_WORKFLOWS)


def test_ci_legs_cover_the_tests_matrix() -> None:
    matrix = _workflows()["tests.yml"]["jobs"]["tests"]["strategy"]["matrix"]["homeassistant"]
    assert [leg for leg in verify.CI_WORKFLOWS["tests.yml"]] == [f"Home Assistant {name}" for name in matrix]


# Path filters: a change that touches no code runs no workflow (.agent/oss/topics/engineering.md,
# "Changes"); scripts/verify --ci still runs every leg locally before its direct push.

# Code and CI config: every tracked file here must run every workflow (Tests, hassfest, HACS). Only
# HACS's action checks LICENSE, through GitHub's API: scripts/hacs_check.py cannot. The
# report-problem skill is prose, but tests/test_agent_report.py checks it as a contract.
CODE_AND_CI_CONFIG = re.compile(
    r"(custom_components|tests|scripts|\.github/workflows)/.*"
    r"|requirements[^/]*|pyproject\.toml|\.python-version|hacs\.json|LICENSE|\.gitignore|\.github/dependabot\.yml"
    r"|\.agents/skills/report-problem/SKILL\.md"
)
# Agent, docs and triage changes like the ones that ran (and failed) Tests on master. CI also skips
# .agent/oss.json, which is code (a pull request) but which CI does not test: the local verify and
# the gate cover it.
NON_CODE = [
    "README.md", "CHANGELOG.md", "AGENTS.md", "CONTRIBUTING.md", "FORK.md", "TRIAGE.md", ".agent/oss.json",
    ".agent/oss/VERSION.json", ".agent/knowledge/a-note.md", ".agent/memory-vectors/v1/roots/x.json",
    "docs/FAQ.md", ".github/triage.md",
]


def _github_glob(pattern: str) -> re.Pattern[str]:
    """A GitHub Actions path filter: '**' crosses directories, '*' stays within one."""
    assert not re.search(r"[?+\[\]!]", pattern), f"{pattern}: a filter character this emulation lacks"
    parts = re.split(r"(\*\*|\*)", pattern)
    return re.compile("".join({"**": ".*", "*": "[^/]*"}.get(part, re.escape(part)) for part in parts))


def _non_code_filter() -> list[str]:
    """The one paths-ignore every workflow that checks a push or pull request keeps."""
    filters = set()
    for name in verify.CI_WORKFLOWS:
        events = _workflows()[name][True]
        for event in ("push", "pull_request"):
            trigger = events[event] or {}
            assert "paths" not in trigger, f"{name}: {event} lists paths; non-code changes go in paths-ignore"
            filters.add(tuple(trigger.get("paths-ignore", ())))
    assert len(filters) == 1, f"the workflows' paths-ignore lists differ: {filters}"
    return list(filters.pop())


def _runs(path: str) -> bool:
    return not any(_github_glob(pattern).fullmatch(path) for pattern in _non_code_filter())


def test_pushes_run_the_checks_only_on_master() -> None:
    """A branch push already runs them as its pull request; a second run on push is waste."""
    assert {name: _workflows()[name][True]["push"].get("branches") for name in verify.CI_WORKFLOWS} == {
        name: ["master"] for name in verify.CI_WORKFLOWS
    }


def _tracked() -> list[str]:
    root = SCRIPT_PATH.parent.parent
    return subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, text=True, check=True).stdout.split("\0")


def test_every_code_and_ci_config_file_runs_every_workflow() -> None:
    code = [path for path in _tracked() if CODE_AND_CI_CONFIG.fullmatch(path)]
    assert len(code) > 100  # the listing worked
    assert [path for path in code if not _runs(path)] == []


@pytest.mark.parametrize("path", NON_CODE)
def test_non_code_changes_run_no_workflow(path: str) -> None:
    assert not CODE_AND_CI_CONFIG.fullmatch(path)
    assert not _runs(path)


# Every workflow, release.yaml and installs-chart.yml too: a tag or branch can be moved to other code.
PINNED_ACTION = re.compile(r"uses: [\w.-]+/[\w./-]+@[0-9a-f]{40}  # \S+")


@pytest.mark.parametrize("name", sorted(_workflows()))
def test_workflows_pin_actions_and_bound_their_jobs(name: str) -> None:
    text = (SCRIPT_PATH.parent.parent / ".github" / "workflows" / name).read_text(encoding="utf-8")
    uses = [line.strip().removeprefix("- ") for line in text.splitlines() if re.match(r"\s*(- )?uses:", line)]
    workflow = _workflows()[name]
    assert len(uses) == sum("uses" in step for job in workflow["jobs"].values() for step in job["steps"])
    assert [line for line in uses if not PINNED_ACTION.fullmatch(line)] == [], "pin the commit SHA, then its tag or branch"
    assert [job for job, spec in workflow["jobs"].items() if "timeout-minutes" not in spec] == []


def test_workflows_that_check_a_push_can_only_read_the_code() -> None:
    for name in verify.CI_WORKFLOWS:
        workflow = _workflows()[name]
        assert workflow.get("permissions") == {"contents": "read"}, name
        assert not any("permissions" in job for job in workflow["jobs"].values()), name


def test_dependabot_moves_the_pinned_actions() -> None:
    import yaml

    config = yaml.safe_load((SCRIPT_PATH.parent.parent / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    (actions,) = [update for update in config["updates"] if update["package-ecosystem"] == "github-actions"]
    assert not {"allow", "ignore"} & set(actions)


def test_minimum_requirements_are_composed_like_ci() -> None:
    latest = (SCRIPT_PATH.parent.parent / "requirements_test.txt").read_text(encoding="utf-8")
    minimum = (SCRIPT_PATH.parent.parent / "requirements_test_min.txt").read_text(encoding="utf-8")
    composed = verify.requirements("minimum").splitlines()

    pins = [line for line in composed if line.startswith("pytest-homeassistant-custom-component==")]
    assert len(pins) == 1
    assert pins[0] in minimum
    assert pins[0] not in latest
    kept = [line for line in latest.splitlines() if not line.startswith("pytest-homeassistant==")]
    assert composed[: len(kept)] == kept
    assert verify.requirements("latest") == latest


# An executable pip install: pip, pip3, python -m pip or uv pip, however spaced; quoted text is not one.
PIP_INSTALL = re.compile(r"(?:^|[;&|(]\s*)(?:(?:python3?\s+-m\s+)|(?:uv\s+))?pip3?\s+install\b")
QUOTED = re.compile(r"\"[^\"]*\"|'[^']*'")


@pytest.mark.parametrize(
    ("line", "installs"),
    [
        ("pip install -r requirements.txt", True),
        ("pip3  install -U habluetooth", True),
        ("python -m pip install habluetooth", True),
        ("uv pip install -r requirements.txt", True),
        ("cd x && pip install y", True),
        ('echo "pip install"', False),
        ("constraints=$(python -c 'import homeassistant')", False),
    ],
)
def test_the_install_guard_recognises_pip_invocations(line: str, installs: bool) -> None:
    assert bool(PIP_INSTALL.search(QUOTED.sub("", line))) is installs


def test_both_installs_honour_home_assistant_constraints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every workflow install and scripts/verify reinstall within Home Assistant's pins (habluetooth et al.)."""
    installing: dict[str, list[str]] = {}
    for name, workflow in _workflows().items():
        for job in workflow["jobs"].values():
            for step in job["steps"]:
                active = [line.strip() for line in step.get("run", "").splitlines() if not line.strip().startswith("#")]
                installs = [line for line in active if PIP_INSTALL.search(QUOTED.sub("", line))]
                if installs:
                    assert name not in installing, f"{name}: one install step"
                    installing[name] = active
                    # The bootstrap that brings in Home Assistant, then the same set within its pins.
                    assert len(installs) == 2, f"{name}: {installs}"
                    assert installs[1] == f'{installs[0]} -c "$constraints"'
                    lookup = [line for line in active if line.startswith("constraints=") and "package_constraints.txt" in line]
                    assert len(lookup) == 1 and active.index(lookup[0]) < active.index(installs[1])
    assert set(installing) == {"tests.yml", "release.yaml"}

    calls: list[list[str]] = []
    monkeypatch.setattr(verify, "ROOT", tmp_path)
    (tmp_path / ".python-version").write_text("3.14\n")
    (tmp_path / "requirements_test.txt").write_text("pytest-homeassistant==1.0.0\n")
    monkeypatch.setattr(verify.shutil, "which", lambda _name: "/uv")

    def fake_run(cmd: list[str], env: dict[str, str] | None = None) -> int:
        calls.append(cmd)
        (tmp_path / ".venv" / "bin").mkdir(parents=True, exist_ok=True)  # what "uv venv" makes
        return 0

    monkeypatch.setattr(verify, "run", fake_run)
    monkeypatch.setattr(verify, "homeassistant_constraints", lambda _venv: "/site/homeassistant/package_constraints.txt")

    assert verify.ensure_venv("latest") == tmp_path / ".venv"
    # The bootstrap install brings in Home Assistant, whose constraints the second install then honours.
    bootstrap, constrained = calls[-2:]
    assert bootstrap[:3] == ["/uv", "pip", "install"] and "-c" not in bootstrap
    assert constrained == [*bootstrap, "-c", "/site/homeassistant/package_constraints.txt"]
    assert "# constraints" in (tmp_path / ".venv" / "verify-requirements.txt").read_text(encoding="utf-8")


def test_tool_uses_the_selected_venv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "pytest").touch()
    monkeypatch.setenv("VERIFY_VENV", str(tmp_path))

    assert verify.tool("pytest") == str(tmp_path / "bin" / "pytest")


def _fake_legs(monkeypatch: pytest.MonkeyPatch, results: dict[str, int | str]) -> list[str]:
    ran: list[str] = []

    def leg(name: str):
        def run_leg(_extra: list[str]) -> int | str:
            ran.append(name)
            return results.get(name, 0)

        return run_leg

    monkeypatch.setattr(verify, "ci_legs", lambda: {name: leg(name) for name in verify.all_ci_legs()})
    monkeypatch.setattr(verify, "dirty_worktree", lambda: False)
    monkeypatch.setattr("sys.argv", ["verify", "--ci"])
    return ran


def test_ci_runs_every_leg_and_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    ran = _fake_legs(monkeypatch, {})

    assert verify.main() == 0
    assert ran == verify.all_ci_legs()


def test_ci_runs_every_leg_after_a_failure_and_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    ran = _fake_legs(monkeypatch, {"hassfest": 1})

    assert verify.main() == 1
    assert ran == verify.all_ci_legs()


def test_a_skipped_leg_is_never_green(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _fake_legs(monkeypatch, {"HACS": "docker is not available"})

    assert verify.main() == verify.INCOMPLETE
    assert "HACS: SKIPPED (docker is not available)" in capsys.readouterr().out


def _pinned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pin: str, newest: str | Exception) -> None:
    (tmp_path / "requirements_test.txt").write_text(f"pytest-homeassistant=={pin}\nruff\n")
    monkeypatch.setattr(verify, "ROOT", tmp_path)

    def newest_stable(package: str) -> str:
        assert package == "pytest-homeassistant"
        if isinstance(newest, Exception):
            raise newest
        return newest

    monkeypatch.setattr(verify, "newest_stable", newest_stable)


@pytest.mark.parametrize(("pin", "newest"), [("2026.10.4", "2026.11.0"), ("2026.11.3", "2026.12.2"), ("2026.12.2", "2027.1.0")])
def test_latest_leg_fails_a_monthly_release_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], pin: str, newest: str
) -> None:
    """2026.11 removed an internal a test build used while the suite still ran 2026.10: never again."""
    _pinned(tmp_path, monkeypatch, pin, newest)

    assert verify.latest_pin_is_newest() == 1
    assert f"pin pytest-homeassistant=={newest}" in capsys.readouterr().out


def test_latest_leg_warns_a_patch_release_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _pinned(tmp_path, monkeypatch, "2026.12.1", "2026.12.2")

    assert verify.latest_pin_is_newest() == 0
    assert "warning: Home Assistant 2026.12.2 is out" in capsys.readouterr().out


def test_latest_leg_passes_on_the_newest_home_assistant(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _pinned(tmp_path, monkeypatch, "2026.12.2", "2026.12.2")

    assert verify.latest_pin_is_newest() == 0


def test_an_unreadable_pypi_skips_the_latest_leg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _pinned(tmp_path, monkeypatch, "2026.12.2", OSError("offline"))

    result = verify.latest_pin_is_newest()

    assert isinstance(result, str) and "offline" in result


def test_dependabot_bumps_only_the_latest_harness() -> None:
    import yaml

    config = yaml.safe_load((SCRIPT_PATH.parent.parent / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    (pip,) = [update for update in config["updates"] if update["package-ecosystem"] == "pip"]
    assert pip["allow"] == [{"dependency-name": verify.HARNESS}]
    assert verify.HARNESS_PIN in (SCRIPT_PATH.parent.parent / "requirements_test.txt").read_text(encoding="utf-8")


def test_a_truncated_pypi_answer_skips_the_latest_leg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import http.client

    _pinned(tmp_path, monkeypatch, "2026.12.2", http.client.IncompleteRead(b"{", 100))

    assert isinstance(verify.latest_pin_is_newest(), str)


def test_newest_stable_skips_prereleases_and_empty_releases(monkeypatch: pytest.MonkeyPatch) -> None:
    import io
    import json

    releases = {
        "2026.9.0": [{}],
        "2026.12.1": [{}],
        "2026.12.10": [],
        "2026.12.3": [{"yanked": True}, {"yanked": True}],
        "2027.1.0b0": [{}],
        "2026.12.2": [{"yanked": True}, {"yanked": False}],
    }
    body = io.BytesIO(json.dumps({"releases": releases}).encode())
    monkeypatch.setattr(verify.urllib.request, "urlopen", lambda url, timeout: body)

    assert verify.newest_stable("homeassistant") == "2026.12.2"


@pytest.mark.parametrize(("homeassistant", "checked"), [("latest", True), ("minimum", False)])
def test_only_the_latest_leg_checks_the_pin(monkeypatch: pytest.MonkeyPatch, homeassistant: str, checked: bool) -> None:
    monkeypatch.setattr(verify, "ensure_venv", lambda _ha: Path("/venv"))
    monkeypatch.setattr(verify, "run", lambda cmd, env=None: 0)
    monkeypatch.setattr(verify, "latest_pin_is_newest", lambda: 1)

    assert verify.test_leg(homeassistant)([]) == (1 if checked else 0)
