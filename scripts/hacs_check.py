"""The HACS action's checks of the files a push changes, run offline against a local checkout.

scripts/verify --ci runs this inside the image `hacs/action` uses (ghcr.io/hacs/action:main),
so the schemas are HACS's own:

    docker run --rm -v <repo>:/repo:ro -v <this file>:/check.py:ro \
        -e PYTHONPATH=/hacs --entrypoint python3 -w /hacs ghcr.io/hacs/action:main /check.py /repo

The action itself reads the pushed ref through the GitHub API, so it cannot see an unpushed
commit. Its other checks (archived, description, topics, issues, license) read repository
settings on GitHub that no push changes.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys

from custom_components.hacs.utils.validate import (  # type: ignore[import-not-found]
    HACS_MANIFEST_JSON_SCHEMA,
    INTEGRATION_MANIFEST_CATEGORIES_SCHEMA,
    INTEGRATION_MANIFEST_JSON_SCHEMA,
)
from voluptuous import Invalid  # type: ignore[import-not-found]
from voluptuous.humanize import humanize_error  # type: ignore[import-not-found]


def check(root: Path) -> list[str]:
    errors: list[str] = []

    def validate(name: str, schema, data: dict) -> None:
        try:
            schema(data)
        except Invalid as exception:
            errors.append(f"{name}: {humanize_error(data, exception)}")

    hacs_json = root / "hacs.json"
    if not hacs_json.is_file():
        return ["the repository has no 'hacs.json' file"]
    hacs = json.loads(hacs_json.read_text(encoding="utf-8"))
    validate("hacs.json", HACS_MANIFEST_JSON_SCHEMA, hacs)
    if hacs.get("zip_release") and not hacs.get("filename"):
        errors.append("hacs.json: zip_release is true, but filename is not set")

    manifests = sorted((root / "custom_components").glob("*/manifest.json"))
    if len(manifests) != 1:
        return [*errors, f"expected one custom_components/<domain>/manifest.json, found {len(manifests)}"]
    manifest_path = manifests[0]
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    validate("manifest.json", INTEGRATION_MANIFEST_JSON_SCHEMA, manifest)
    if "categories" in manifest:
        validate("manifest.json categories", INTEGRATION_MANIFEST_CATEGORIES_SCHEMA, manifest)

    # HACS falls back to the Home Assistant brands repository; this integration ships its own.
    if not (manifest_path.parent / "brand" / "icon.png").is_file():
        errors.append(f"no brand icon at {manifest_path.parent.relative_to(root)}/brand/icon.png")

    readme = next((path for path in root.iterdir() if path.name.lower() in ("readme", "readme.md")), None)
    if readme is None:
        errors.append("the repository has no information file (README.md)")
    elif not any("<img" in line or "![" in line for line in readme.read_text(encoding="utf-8").splitlines()):
        errors.append("the README has no images")
    return errors


def main() -> int:
    errors = check(Path(sys.argv[1]))
    for error in errors:
        print(f"HACS: {error}")
    print("HACS: local checks " + ("FAILED" if errors else "passed"))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
