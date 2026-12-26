# Closing keywords close the issue at merge, before the fix is stable

A pull request or commit that says `Fixes #N`, `Closes #N` or `Resolves #N` makes GitHub close
issue N when it merges to `master`. Here the issue closes only after the stable release
with the last comment ([[2026-12-13-release-on-confirmation]]). A closing keyword closes it
before that, so the reporter gets no "the release with your fix is live" comment.

It happened with [#131](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/131):
its closing keyword closed [#130](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/130)
while the fix was only in v1.2.0-beta.2/3, and the issue had to be reopened. The sister card
repository hit the same thing.

GitHub matches prose too: any tense of fix, close or resolve directly before `#N` is a closing
keyword, so a description saying "merging it closed #130" links #130 for closing again. The pull
request adding this rule ([#140](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/140))
did exactly that until its description was reworded. After opening a pull request and before every
merge, `bun .agent/oss/bin/oss_check.ts --pr <n> --message-file <squash message>` must pass: it fails
on a closing keyword in the title, body, commits or squash message and on any issue GitHub links to
close.

Rule (`.agent/oss/topics/closing.md`, `.agent/oss/topics/engineering.md`): write `Refs #N` in pull requests and commit
messages, including squash-merge messages. The issue closes only once the reporter confirmed the
fix and it shipped in a stable release, with the marked last comment
([[2026-12-13-close-issues-only-on-confirmation]]).
