"""Everything the integration and its map parsers import is installed by manifest.json.

Home Assistant installs only the manifest's requirements and what those declare. A package that a
parser imports without declaring it (vacuum-map-parser-ijai and protobuf) works in the test venv and
on installations where another integration happens to bring it, and fails setup everywhere else.
"""

from __future__ import annotations

import ast
import json
import sys
from importlib import metadata
from pathlib import Path

from packaging.requirements import Requirement

INTEGRATION = Path(__file__).parents[1] / "custom_components" / "better_xiaomi_cloud_map_extractor"
MANIFEST = json.loads((INTEGRATION / "manifest.json").read_text())


def _closure(names: list[str]) -> set[str]:
    """Distributions installed for these requirements, with everything they declare."""
    seen: set[str] = set()
    todo = list(names)
    while todo:
        name = metadata.distribution(todo.pop()).metadata["Name"].lower().replace("_", "-")
        if name in seen:
            continue
        seen.add(name)
        for requirement in metadata.requires(name) or []:
            parsed = Requirement(requirement)
            if parsed.marker is not None and not parsed.marker.evaluate({"extra": ""}):
                continue
            try:
                metadata.distribution(parsed.name)
            except metadata.PackageNotFoundError:
                continue
            todo.append(parsed.name)
    return seen


def _imports(files: list[Path]) -> set[str]:
    modules = set()
    for file in files:
        # Top-level imports only: those run on import; ones in try blocks or functions are optional.
        for node in ast.parse(file.read_text()).body:
            if isinstance(node, ast.Import):
                modules |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                modules.add(node.module.split(".")[0])
    return modules


def _files(requirement: str) -> list[Path]:
    distribution = metadata.distribution(Requirement(requirement).name)
    return [
        Path(distribution.locate_file(f))
        for f in distribution.files or []
        # Their own test suites import pytest; nothing loads them at runtime.
        if f.suffix == ".py" and not {"tests", "SelfTest"} & set(f.parts) and not f.name.startswith("test_")
        and not f.stem.endswith(("_test", "_benchmark"))
    ]


def test_every_import_is_installed_by_the_manifest() -> None:
    requirements = MANIFEST["requirements"]
    installed = _closure([Requirement(r).name for r in requirements] + ["homeassistant"])
    providers = metadata.packages_distributions()
    files = list(INTEGRATION.rglob("*.py")) + [f for r in requirements for f in _files(r)]

    missing = {}
    for module in _imports(files) - set(sys.stdlib_module_names):
        distributions = {d.lower().replace("_", "-") for d in providers.get(module, [])}
        if distributions and not distributions & installed:
            missing[module] = sorted(distributions)

    assert not missing, f"imported but not installed through manifest.json: {missing}"


def test_integration_imports_are_direct_manifest_or_homeassistant_requirements() -> None:
    """Integration code must not rely on transitive dependencies of third-party requirements."""
    manifest_direct = {
        metadata.distribution(Requirement(r).name).metadata["Name"].lower().replace("_", "-")
        for r in MANIFEST["requirements"]
    }
    allowed = manifest_direct | _closure(["homeassistant"])
    providers = metadata.packages_distributions()
    files = list(INTEGRATION.rglob("*.py"))

    indirect = {}
    for module in _imports(files) - set(sys.stdlib_module_names):
        distributions = {d.lower().replace("_", "-") for d in providers.get(module, [])}
        if distributions and not distributions & allowed:
            indirect[module] = sorted(distributions)

    assert not indirect, f"imported from transitive requirement not in manifest.json or Home Assistant: {indirect}"


# Published advisories for what the manifest requires (GitHub advisory database, OSV): the last affected
# release of each line. One the integration cannot reach may stay only when Home Assistant's own pin on
# the oldest supported version is affected (.agent/decisions/2026-12-24-dependency-floors-and-unreachable-advisories.md).
AFFECTED = {
    "GHSA-hgg3-g7gr-66r7": ("pycryptodome", ["3.6.5"]),
    "GHSA-j225-cvw7-qrx7": ("pycryptodome", ["3.19.0"]),
    "GHSA-8qvm-5x2c-j2w7": ("protobuf", ["5.29.4", "6.31.0"]),
    "GHSA-7gcm-g887-7qv7": ("protobuf", ["5.29.5"]),  # and 6.30.0 to 6.33.4, unreachable: 2026.9 pins 6.32.0
}


def test_manifest_allows_no_release_with_a_known_advisory() -> None:
    specifiers = {Requirement(r).name: Requirement(r).specifier for r in MANIFEST["requirements"]}
    allowed = {
        advisory: versions
        for advisory, (name, affected) in AFFECTED.items()
        if (versions := [version for version in affected if version in specifiers[name]])
    }
    assert allowed == {}, "raise the minimum in manifest.json and requirements_test.txt"


def test_the_tests_run_with_the_manifests_minimums() -> None:
    """requirements_test.txt repeats the manifest's ranges; only the Roborock parser is pinned there."""
    lines = (INTEGRATION.parents[1] / "requirements_test.txt").read_text().splitlines()
    tested = {r.name: r for r in map(Requirement, filter(None, (line.split("#")[0].strip() for line in lines)))}
    different = {
        requirement: str(tested.get(requirement.name))
        for requirement in map(Requirement, MANIFEST["requirements"])
        if requirement.name != "vacuum-map-parser-roborock" and tested.get(requirement.name) != requirement
    }
    assert different == {}


def _homeassistant_pins() -> dict[str, Requirement]:
    """What the installed Home Assistant pins: its package constraints and its own python-miio integration."""
    import homeassistant

    root = Path(homeassistant.__file__).parent
    lines = (root / "package_constraints.txt").read_text().splitlines()
    lines += json.loads((root / "components" / "xiaomi_miio" / "manifest.json").read_text())["requirements"]
    pins = {}
    for line in lines:
        if (line := line.split("#")[0].strip()):
            requirement = Requirement(line)
            pins[requirement.name.lower()] = requirement
    return pins


def test_shared_requirements_are_bounded_and_fit_home_assistant() -> None:
    """Home Assistant installs a custom integration's requirements under its own constraints.

    An unbounded requirement takes whatever version comes first; one that excludes Home Assistant's
    own pin fails to install and the integration does not load. CI runs this on the oldest supported
    and the latest Home Assistant.
    """
    pins = _homeassistant_pins()
    requirements = {Requirement(r).name.lower(): Requirement(r) for r in MANIFEST["requirements"]}

    unbounded = sorted(name for name, requirement in requirements.items() if not requirement.specifier)
    assert unbounded == [], "give every requirement a version"
    conflicts = {}
    for name, requirement in requirements.items():
        pin = pins.get(name)
        if pin is None:
            continue
        exact = [s.version for s in pin.specifier if s.operator == "=="]
        if exact and not requirement.specifier.contains(exact[0], prereleases=True):
            conflicts[name] = (str(requirement.specifier), str(pin.specifier))
    assert conflicts == {}, "manifest excludes the version Home Assistant pins"
    # hassfest refuses an exact pin on a package Home Assistant itself depends on.
    exact_shared = sorted(
        name for name, requirement in requirements.items()
        if name in pins and any(s.operator == "==" for s in requirement.specifier)
    )
    assert exact_shared == [], "use a minimum version (>=) for packages Home Assistant pins"
    for name in ("python-miio", "pycryptodome", "protobuf"):
        assert name in pins, f"Home Assistant no longer pins {name}; recheck the manifest's range"
