#!/usr/bin/env python3
"""Delete the pre-releases a stable release has shipped: the GitHub release and its tag.

Run by `.github/workflows/release.yaml` after a stable (non-prerelease) release is published.
A pre-release is shipped when either:

- its tagged commit is an ancestor of (or equal to) the released commit
  (`git merge-base --is-ancestor <pre-release commit> <release commit>`): the betas built from
  `master` and anything else tagged on the released history; or
- it was built from a pull request branch (an alpha, or a beta built from a pull request head)
  and that pull request is merged with its `merge_commit_sha` an ancestor of the released commit.
  A squash merge puts a new commit on `master`, so the branch commit itself never is.

A pre-release whose pull request is still open, was closed unmerged, or cannot be looked up is
kept; the weekly release run and the daily sweep delete abandoned ones (AGENTS.md "GitHub releases").

Stable releases are never touched. A missing tag or a failed deletion is logged and skipped; the
script exits 0 so it can never fail the release job.

Needs a clone with full history and tags (`fetch-depth: 0`) and an authenticated `gh`.

Usage: python3 scripts/delete_shipped_prereleases.py <released tag> [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

DEFAULT_REPO = "Igloczek/better-xiaomi-cloud-map-extractor"


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, capture_output=True, text=True, check=False)


def commit_of(tag: str) -> str | None:
    """The commit a tag points at, or None when the tag is not in this clone."""
    result = _run("git", "rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}")
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def is_ancestor(commit: str, of: str) -> bool:
    return _run("git", "merge-base", "--is-ancestor", commit, of).returncode == 0


def merged_pull_request(repo: str, commit: str, released: str) -> int | None:
    """The merged pull request that carries `commit` into the released commit, if there is one."""
    result = _run("gh", "api", f"repos/{repo}/commits/{commit}/pulls")
    if result.returncode != 0:
        print(f"{commit[:12]}: cannot look up its pull request: {result.stderr.strip()}")
        return None
    for pull in json.loads(result.stdout):
        merge = pull.get("merge_commit_sha")
        if pull.get("merged_at") and merge and is_ancestor(merge, released):
            return int(pull["number"])
    return None


def pre_releases(repo: str) -> list[str] | None:
    """Tags of the published (non-draft) pre-releases, or None when GitHub cannot be read."""
    result = _run("gh", "release", "list", "-R", repo, "--limit", "1000", "--json", "tagName,isPrerelease,isDraft")
    if result.returncode != 0:
        print(f"cannot list releases: {result.stderr.strip()}")
        return None
    return [
        release["tagName"]
        for release in json.loads(result.stdout)
        if release.get("isPrerelease") and not release.get("isDraft")
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("release_tag", help="the stable release just published, such as v1.2.0")
    parser.add_argument("--dry-run", action="store_true", help="only print what would be deleted")
    parser.add_argument("--repo", default=os.environ.get("GH_REPO") or DEFAULT_REPO)
    args = parser.parse_args(argv)

    released = commit_of(args.release_tag)
    if released is None:
        print(f"{args.release_tag}: tag not found, nothing deleted")
        return 0
    tags = pre_releases(args.repo)
    if tags is None:
        return 0
    if args.release_tag in tags:
        print(f"{args.release_tag} is a pre-release, nothing deleted")
        return 0

    for tag in sorted(tags):
        commit = commit_of(tag)
        if commit is None:
            print(f"{tag}: tag not found, skipped")
            continue
        if is_ancestor(commit, released):
            why = f"shipped in {args.release_tag}"
        elif (number := merged_pull_request(args.repo, commit, released)) is not None:
            why = f"pull request #{number} shipped in {args.release_tag}"
        else:
            print(f"{tag}: not in {args.release_tag}, kept")
            continue
        if args.dry_run:
            print(f"{tag}: {why}, would delete")
            continue
        result = _run("gh", "release", "delete", tag, "-R", args.repo, "--yes", "--cleanup-tag")
        if result.returncode == 0:
            print(f"{tag}: {why}, deleted")
        else:
            print(f"{tag}: deletion failed, skipped: {result.stderr.strip()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
