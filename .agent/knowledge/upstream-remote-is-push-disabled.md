# The upstream remote cannot be pushed to, and brings no tags

Upstream (`PiotrMachowski/Home-Assistant-custom-components-Xiaomi-Cloud-Map-Extractor`) is
unmaintained and read-only for this fork: any push, pull request, issue, comment, reaction or
workflow run there notifies its maintainer. The shared git config sets
`remote.upstream.pushurl` to `DISABLED-upstream-is-unmaintained`; never change it.

Its 51 inherited tags (v1.x, v2.x, v3.0.0-alpha-N) were deleted on 2026-11-24 and must not come
back, so every checkout sets `remote.upstream.tagOpt` and `remote.origin.tagOpt` to `--no-tags`
and fetches upstream with `--no-tags`. Upstream versions are named by commit: v3.0.0-alpha-24, the
fork's baseline, is `688fe3e`.

Upstream authors hear about fork fixes only in the pinned fork issue
[#104](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/issues/104) (steps in
`RELEASING.md`). See `FORK.md` "Versioning" and "Upstream snapshot".
