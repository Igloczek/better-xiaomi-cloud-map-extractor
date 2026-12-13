# Closing keywords close the issue at merge, before the fix is stable

A pull request or commit that says `Fixes #N`, `Closes #N` or `Resolves #N` makes GitHub close
issue N when it merges to `master`. Here a merge ships only a `vX.Y+1.0-beta.N` pre-release; the
stable release comes on Friday. So the issue closes while users on stable still have the bug,
and the reporter gets no "Fixed in vX.Y.Z" comment.

It happened with [#131](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/131):
its closing keyword closed [#130](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/130)
while the fix was only in v1.2.0-beta.2/3, and the issue had to be reopened. The sister card
repository hit the same thing.

GitHub matches prose too: any tense of fix, close or resolve directly before `#N` is a closing
keyword, so a description saying "merging it closed #130" links #130 for closing again. The pull
request adding this rule ([#140](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/140))
did exactly that until its description was reworded. After opening a pull request, check
`gh pr view <n> --json closingIssuesReferences` is empty.

Rule (AGENTS.md "Releases", `.github/triage.md`): write `Refs #N` in pull requests and commit
messages, including squash-merge messages. The issue closes only once the reporter confirmed the
fix and it shipped in a stable release, with the marked "Fixed in vX.Y.Z" comment
([[2026-12-13-close-issues-only-on-confirmation]]).
