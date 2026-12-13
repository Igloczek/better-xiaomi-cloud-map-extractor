# Deeper Home Assistant architecture audits

For an audit beyond `scripts/verify` (which already enforces Home Assistant Core's correctness,
async, logging, deprecation and Bandit Ruff rules from `pyproject.toml`), use `home-assistant/core`'s
official skills (`ha-integration-knowledge`, `ha-review`, `ha-quality-scale-verify`) and
`pylint-home-assistant`.
