# Use uv's managed Python for the venvs

The host's system Python lacks the headers `netifaces` (a python-miio dependency) needs to build, so
the venvs use uv's managed Python:

```sh
uv python install 3.14 && uv venv -p 3.14 --managed-python .venv && uv pip install -p .venv -r requirements_test.txt
```

`scripts/verify --ci` builds `.venv` (latest Home Assistant) and `.venv-ha-min` (the minimum in
`hacs.json`) itself the same way and rebuilds them when the requirements or `.python-version`
change. Set the venv up once and reuse it; don't fight the environment.
