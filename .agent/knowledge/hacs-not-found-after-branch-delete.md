# HACS check "Not Found": the branch was deleted before checks finished

The HACS action reads the pushed branch from GitHub. Merging a pull request and deleting its
branch seconds later, while the HACS check of that push still runs, fails it with "Not Found".
It is not a repository or `hacs.json` problem; re-running does not help once the branch is gone.
Wait for every check before merging or deleting the branch (rule in `.agent/oss/channels/ha.md` and `.agent/oss/topics/engineering.md`). The offline
equivalent is `scripts/hacs_check.py` in `scripts/verify --ci`.

Source: [#134](https://github.com/Igloczek/better-xiaomi-cloud-map-extractor/pull/134).
