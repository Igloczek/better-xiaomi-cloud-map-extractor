"""The integration uses only Home Assistant's public API.

Home Assistant changes its internals in any release, with no deprecation: 2026.11 removed
`RestoreStateData.last_states`, and v1.4.0-alpha.172.1, which read it, failed to set up on every newer
Home Assistant. This check reads the integration's source and fails on:

- a name with a leading underscore that the integration does not define itself: Home Assistant's
  private attributes, methods, functions and modules (`hass._x`, `entry._async_y`,
  `from homeassistant.helpers._z import ...`). Home Assistant's documented `_attr_*` entity attributes
  and the hooks the integration overrides (such as `_async_update_data`) are public.
- anything beyond the public helpers of a Home Assistant module that is otherwise internal
  (`INTERNAL_MODULES`), whatever its spelling: such as `restore_state.async_get`, whose
  `RestoreStateData` has public-looking but internal attributes like `last_states`.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

import pytest

INTEGRATION = Path(__file__).resolve().parent.parent / "custom_components" / "better_xiaomi_cloud_map_extractor"

# Home Assistant modules whose public surface is only a few names; everything else in them is internal.
INTERNAL_MODULES: dict[str, dict[str, str]] = {
    "homeassistant.helpers.restore_state": {
        "RestoreEntity": "the entity's restored state: async_get_last_state, async_get_last_extra_data",
        "ExtraStoredData": "the type of an entity's extra restored data",
        "RestoredExtraData": "the extra restored data of an entity",
    },
}
# Underscored names that are public all the same, each with its reason. Add one only with the
# documentation that makes it public; test_allowed_names_are_used drops the ones no longer used.
ALLOWED: dict[str, str] = {
    # ConfigFlow helpers Home Assistant documents for integrations' config flows
    # (developers.home-assistant.io, "Config flow").
    "_abort_if_unique_id_configured": "documented ConfigFlow helper (unique ids)",
    "_async_abort_entries_match": "documented ConfigFlow helper (duplicate entries)",
    "_async_current_entries": "documented ConfigFlow helper (existing entries)",
    "_get_reauth_entry": "documented ConfigFlow helper (reauthentication)",
    "_get_reconfigure_entry": "documented ConfigFlow helper (reconfiguration)",
    # Not Home Assistant: ImageGenerator helpers of vacuum-map-parser-base, pinned exactly in
    # manifest.json, which the iJai renderer extends (connector/vacuums/ijai_render.py).
    "_draw_on_new_layer": "vacuum-map-parser-base ImageGenerator, pinned exactly",
    "_get_color": "vacuum-map-parser-base ImageGenerator, pinned exactly",
    "_use_transparency": "vacuum-map-parser-base ImageGenerator, pinned exactly",
}
HOW_TO_FIX = (
    "Home Assistant can change or remove internals in any release without notice (2026.11 removed "
    "RestoreStateData.last_states, which broke setup for every user of v1.4.0-alpha.172.1). Use a public "
    "API instead: an entity's own RestoreEntity.async_get_last_state()/async_get_last_extra_data(), the "
    "registries' async_get helpers, or data the integration stores itself."
)


@dataclass(frozen=True)
class Use:
    file: str
    line: int
    what: str

    def __str__(self) -> str:
        return f"{self.file}:{self.line}: {self.what}"


def private(name: str) -> bool:
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def own_private_names(trees: dict[str, ast.Module]) -> set[str]:
    """Every underscored name the integration defines: its functions, classes, attributes and variables."""
    names: set[str] = set()
    for tree in trees.values():
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                names.add(node.name)
            elif isinstance(node, ast.Attribute | ast.Name) and isinstance(node.ctx, ast.Store):
                names.add(node.attr if isinstance(node, ast.Attribute) else node.id)
            elif isinstance(node, ast.arg):
                names.add(node.arg)
            elif isinstance(node, ast.alias):
                names.add(node.asname or node.name.split(".")[0])
    return {name for name in names if private(name)}


def internal_uses(path: str, tree: ast.Module, own: set[str]) -> list[Use]:
    uses: list[Use] = []
    # Local names bound to an internal module, such as "restore_state" after
    # "from homeassistant.helpers import restore_state".
    module_aliases: dict[str, str] = {}

    def check_internal(module: str, name: str, line: int) -> None:
        if module in INTERNAL_MODULES and name not in INTERNAL_MODULES[module]:
            public = ", ".join(sorted(INTERNAL_MODULES[module]))
            uses.append(Use(path, line, f"{module}.{name} is internal; its public names are {public}"))

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            if node.module.split(".")[0] != "homeassistant":
                continue
            if any(private(part) for part in node.module.split(".")):
                uses.append(Use(path, node.lineno, f"imports the private module {node.module}"))
            for alias in node.names:
                full = f"{node.module}.{alias.name}"
                if full in INTERNAL_MODULES:
                    module_aliases[alias.asname or alias.name] = full
                elif private(alias.name):
                    uses.append(Use(path, node.lineno, f"imports the private name {full}"))
                else:
                    check_internal(node.module, alias.name, node.lineno)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] != "homeassistant":
                    continue
                if any(private(part) for part in alias.name.split(".")):
                    uses.append(Use(path, node.lineno, f"imports the private module {alias.name}"))
                if alias.name in INTERNAL_MODULES and alias.asname:
                    module_aliases[alias.asname] = alias.name
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute):
            continue
        if private(node.attr) and node.attr not in own | ALLOWED.keys() and not node.attr.startswith("_attr_"):
            uses.append(Use(path, node.lineno, f"uses {node.attr}, a private name the integration does not define"))
        dotted = ast.unparse(node.value)
        if dotted in module_aliases:
            check_internal(module_aliases[dotted], node.attr, node.lineno)
        elif dotted in INTERNAL_MODULES:  # "import homeassistant.helpers.restore_state" spelled in full
            check_internal(dotted, node.attr, node.lineno)
    return uses


def scan(sources: dict[str, str]) -> list[Use]:
    trees = {path: ast.parse(source, filename=path) for path, source in sources.items()}
    own = own_private_names(trees)
    return sorted(
        (use for path, tree in trees.items() for use in internal_uses(path, tree, own)),
        key=lambda use: (use.file, use.line, use.what),
    )


def integration_sources() -> dict[str, str]:
    return {
        str(path.relative_to(INTEGRATION.parent.parent)): path.read_text(encoding="utf-8")
        for path in sorted(INTEGRATION.rglob("*.py"))
    }


def test_integration_uses_only_public_homeassistant_api() -> None:
    uses = scan(integration_sources())
    assert not uses, "\n".join(["Private Home Assistant API in the integration:", *map(str, uses), HOW_TO_FIX])


def test_allowed_names_are_used() -> None:
    used = {
        node.attr
        for source in integration_sources().values()
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Attribute)
    }
    assert ALLOWED.keys() <= used, f"no longer used, remove from ALLOWED: {sorted(ALLOWED.keys() - used)}"


@pytest.mark.parametrize(
    "source",
    [
        # v1.4.0-alpha.172.1, which Home Assistant 2026.11 broke
        "from homeassistant.helpers import restore_state\n"
        "def restored(hass, entity_id):\n"
        "    return restore_state.async_get(hass).last_states.get(entity_id)\n",
        "from homeassistant.helpers.restore_state import async_get\n",
        "from homeassistant.helpers.restore_state import DATA_RESTORE_STATE\n",
        "import homeassistant.helpers.restore_state as rs\nrs.async_get(None)\n",
        "import homeassistant.helpers.restore_state\nhomeassistant.helpers.restore_state.async_get(None)\n",
        "from homeassistant.helpers import restore_state as rs\nrs.RestoreStateData\n",
        "def unload(hass):\n    hass._background_tasks.clear()\n",
        "def store(entry):\n    return entry._async_schedule_save()\n",
        "class Sensor:\n    def update(self):\n        self._async_write_ha_state()\n",
        "from homeassistant.helpers.storage import _FileStoreIO\n",
        "from homeassistant.helpers._internal import thing\n",
        "import homeassistant.helpers._internal\n",
    ],
)
def test_internals_are_caught(source: str) -> None:
    assert scan({"example.py": source})


@pytest.mark.parametrize(
    "source",
    [
        "from homeassistant.helpers.restore_state import RestoreEntity, ExtraStoredData\n",
        "from homeassistant.helpers import restore_state\nclass S(restore_state.RestoreEntity):\n    pass\n",
        "class Sensor:\n    _attr_name = None\n    def __init__(self):\n        self._attr_native_value = 1\n",
        "class Store:\n    def __init__(self):\n        self._private = True\n    def save(self, other):\n"
        "        return other._private\n",
        "class Coordinator:\n    async def _async_update_data(self):\n        return await self._async_update_data()\n",
        "from homeassistant.core import HomeAssistant\nHomeAssistant.__name__\n",
    ],
)
def test_public_api_and_own_names_pass(source: str) -> None:
    assert scan({"example.py": source}) == []
