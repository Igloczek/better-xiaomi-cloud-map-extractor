"""A stable release deletes the pre-releases it shipped, and nothing else.

`scripts/delete_shipped_prereleases.py` runs in `.github/workflows/release.yaml`. It is driven here
against a real git history and a fake `gh` that records what it was asked to delete.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "scripts" / "delete_shipped_prereleases.py"
WORKFLOW = ROOT / ".github" / "workflows" / "release.yaml"

FAKE_GH = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")
if args[:2] == ["release", "list"]:
    print(os.environ["FAKE_GH_RELEASES"])
elif args[0] == "api":
    sha = args[1].split("/")[-2]
    pulls = json.loads(os.environ["FAKE_GH_PULLS"])
    if sha not in pulls:
        print("HTTP 422", file=sys.stderr)
        sys.exit(1)
    print(json.dumps(pulls[sha]))
elif args[:2] == ["release", "delete"] and args[2] in os.environ.get("FAKE_GH_FAIL", "").split():
    print("HTTP 404", file=sys.stderr)
    sys.exit(1)
"""


def _git(cwd: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env |= {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _commit(repo: Path, message: str) -> None:
    _git(repo, "commit", "--allow-empty", "-q", "-m", message)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """master: v1.1.0 → beta.1 → beta.2 → v1.2.0 (squash of #80) → v1.3.0-beta.1 (squash of #70).

    Branches: #80 (alpha, merged before v1.2.0), #90 (alpha, open), #60 (alpha, closed unmerged),
    #70 (beta from its head, merged after v1.2.0).
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    _commit(repo, "1.1.0")
    _git(repo, "tag", "v1.1.0")
    _commit(repo, "a")
    _git(repo, "tag", "v1.2.0-beta.1")
    _git(repo, "checkout", "-q", "-b", "fix-80")
    _commit(repo, "fix 80")
    _git(repo, "tag", "v1.2.0-alpha.80.1")
    _git(repo, "checkout", "-q", "-b", "fix-90", "master")
    _commit(repo, "fix 90, never merged")
    _git(repo, "tag", "v1.2.0-alpha.90.1")
    _git(repo, "checkout", "-q", "-b", "fix-60", "master")
    _commit(repo, "fix 60, closed")
    _git(repo, "tag", "v1.2.0-alpha.60.1")
    _git(repo, "checkout", "-q", "-b", "fix-70", "master")
    _commit(repo, "fix 70")
    _git(repo, "tag", "v1.2.0-beta.3")
    _git(repo, "checkout", "-q", "master")
    _commit(repo, "b")
    _git(repo, "tag", "v1.2.0-beta.2")
    _commit(repo, "fix 80 (squash merge)")
    _git(repo, "tag", "v1.2.0")
    _commit(repo, "c, after the release")
    _git(repo, "tag", "v1.3.0-beta.1")
    return repo


def _sha(repo: Path, ref: str) -> str:
    return _git(repo, "rev-parse", f"{ref}^{{commit}}")


def _pulls(repo: Path) -> dict[str, list[dict]]:
    """What GitHub's commits/<sha>/pulls answers for each branch commit."""

    def pull(number: int, merge: str | None, *, merged: bool) -> dict:
        return {"number": number, "merged_at": "2026-12-13T00:00:00Z" if merged else None, "merge_commit_sha": merge}

    return {
        _sha(repo, "v1.2.0-alpha.80.1"): [pull(80, _sha(repo, "v1.2.0"), merged=True)],
        _sha(repo, "v1.2.0-alpha.90.1"): [pull(90, "0" * 40, merged=False)],  # test merge commit only
        _sha(repo, "v1.2.0-alpha.60.1"): [pull(60, "1" * 40, merged=False)],
        _sha(repo, "v1.2.0-beta.3"): [pull(70, _sha(repo, "v1.3.0-beta.1"), merged=True)],
    }


def _run(repo: Path, tmp_path: Path, releases: list[dict], *args: str, fail: str = "") -> tuple[str, list[list[str]]]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    gh = bin_dir / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)
    log = tmp_path / "gh.log"
    log.write_text("")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env |= {
        "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
        "FAKE_GH_LOG": str(log),
        "FAKE_GH_RELEASES": json.dumps(releases),
        "FAKE_GH_FAIL": fail,
        "FAKE_GH_PULLS": json.dumps(_pulls(repo)),
    }
    result = subprocess.run(
        [sys.executable, str(SCRIPT), *args], cwd=repo, env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    return result.stdout, calls


def _release(tag: str, *, pre: bool = True, draft: bool = False) -> dict:
    return {"tagName": tag, "isPrerelease": pre, "isDraft": draft}


RELEASES = [
    _release("v1.1.0", pre=False),
    _release("v1.2.0", pre=False),
    _release("v1.2.0-beta.1"),
    _release("v1.2.0-beta.2"),
    _release("v1.2.0-alpha.80.1"),
    _release("v1.2.0-alpha.90.1"),
    _release("v1.2.0-alpha.60.1"),
    _release("v1.2.0-beta.3"),
    _release("v1.3.0-beta.1"),
    _release("v1.2.0-beta.9", draft=True),
    _release("v1.2.0-beta.4"),  # its tag is gone
]


def _deleted(calls: list[list[str]]) -> list[str]:
    return [call[2] for call in calls if call[:2] == ["release", "delete"]]


def test_a_stable_release_deletes_what_it_shipped(repo: Path, tmp_path: Path) -> None:
    out, calls = _run(repo, tmp_path, RELEASES, "v1.2.0", "--repo", "owner/repo")

    # The betas on master, and the alpha whose pull request was squash-merged before the release.
    assert _deleted(calls) == ["v1.2.0-alpha.80.1", "v1.2.0-beta.1", "v1.2.0-beta.2"]
    assert "v1.2.0-alpha.80.1: pull request #80 shipped in v1.2.0, deleted" in out
    for call in calls:
        if call[:2] == ["release", "delete"]:
            assert call[3:] == ["-R", "owner/repo", "--yes", "--cleanup-tag"]
        if call[0] == "api":
            assert call[1].startswith("repos/owner/repo/commits/")
    # Open and closed-unmerged pull requests: the sweep handles them.
    assert "v1.2.0-alpha.90.1: not in v1.2.0, kept" in out
    assert "v1.2.0-alpha.60.1: not in v1.2.0, kept" in out
    # A pull request merged after this release, and a later beta.
    assert "v1.2.0-beta.3: not in v1.2.0, kept" in out
    assert "v1.3.0-beta.1: not in v1.2.0, kept" in out
    assert "v1.2.0-beta.4: tag not found, skipped" in out


def test_the_next_release_deletes_the_beta_built_from_a_pull_request_head(repo: Path, tmp_path: Path) -> None:
    _git(repo, "tag", "v1.3.0", "master")
    out, calls = _run(repo, tmp_path, RELEASES, "v1.3.0")

    assert "v1.2.0-beta.3: pull request #70 shipped in v1.3.0, deleted" in out
    assert "v1.2.0-alpha.90.1: not in v1.3.0, kept" in out
    assert "v1.2.0-beta.3" in _deleted(calls)


def test_a_failed_pull_request_lookup_keeps_the_pre_release(repo: Path, tmp_path: Path) -> None:
    _git(repo, "checkout", "-q", "-b", "fix-99", "v1.1.0")
    _commit(repo, "unknown to GitHub")
    _git(repo, "tag", "v1.2.0-alpha.99.1")
    out, calls = _run(repo, tmp_path, [*RELEASES, _release("v1.2.0-alpha.99.1")], "v1.2.0")

    assert "cannot look up its pull request: HTTP 422" in out
    assert "v1.2.0-alpha.99.1: not in v1.2.0, kept" in out
    assert "v1.2.0-alpha.99.1" not in _deleted(calls)


def test_stable_releases_and_drafts_are_never_deleted(repo: Path, tmp_path: Path) -> None:
    _, calls = _run(repo, tmp_path, RELEASES, "v1.2.0")

    assert not {"v1.1.0", "v1.2.0", "v1.2.0-beta.9"} & set(_deleted(calls))


def test_dry_run_deletes_nothing(repo: Path, tmp_path: Path) -> None:
    out, calls = _run(repo, tmp_path, RELEASES, "v1.2.0", "--dry-run")

    assert _deleted(calls) == []
    assert "v1.2.0-beta.1: shipped in v1.2.0, would delete" in out


def test_a_failed_deletion_is_logged_and_the_rest_continue(repo: Path, tmp_path: Path) -> None:
    out, calls = _run(repo, tmp_path, RELEASES, "v1.2.0", fail="v1.2.0-beta.1")

    assert _deleted(calls) == ["v1.2.0-alpha.80.1", "v1.2.0-beta.1", "v1.2.0-beta.2"]
    assert "v1.2.0-beta.1: deletion failed, skipped: HTTP 404" in out
    assert "v1.2.0-beta.2: shipped in v1.2.0, deleted" in out


def test_a_pre_release_tag_or_a_missing_tag_deletes_nothing(repo: Path, tmp_path: Path) -> None:
    out, calls = _run(repo, tmp_path, RELEASES, "v1.3.0-beta.1")
    assert _deleted(calls) == []
    assert "is a pre-release, nothing deleted" in out

    out, calls = _run(repo, tmp_path, RELEASES, "v9.9.9")
    assert calls == []
    assert "tag not found, nothing deleted" in out


def test_the_release_workflow_runs_it_only_for_a_stable_release() -> None:
    workflow = yaml.safe_load(WORKFLOW.read_text())
    # Listing a token's scopes sets every other one to none: without pull-requests: read the
    # pull request lookup fails and every squash-merged alpha would be kept without notice.
    assert workflow["permissions"] == {"contents": "write", "pull-requests": "read"}
    steps = workflow["jobs"]["release"]["steps"]
    checkout = next(step for step in steps if step.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["fetch-depth"] == 0
    assert checkout["with"]["fetch-tags"] is True

    names = [step.get("name") for step in steps]
    upload = names.index("Upload the zip to the release")
    cleanup = next(step for step in steps if "delete_shipped_prereleases.py" in step.get("run", ""))
    assert steps.index(cleanup) > upload
    assert cleanup["if"] == "${{ !github.event.release.prerelease }}"
    assert cleanup["continue-on-error"] is True
    assert "--dry-run" not in cleanup["run"]
