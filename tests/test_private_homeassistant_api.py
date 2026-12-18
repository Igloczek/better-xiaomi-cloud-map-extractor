"""The integration uses only Home Assistant's public API.

Home Assistant changes its internals in any release, with no deprecation: 2026.11 removed
`RestoreStateData.last_states`, and v1.4.0-alpha.172.1, which read it, failed to set up on every newer
Home Assistant. This check reads the integration's source and fails on:

- an underscored attribute (also through `getattr`, `hasattr`, `setattr` or `delattr` with a constant
  name) other than on `self` or `cls` for a member the integration's own classes define: Home
  Assistant's private attributes and methods (`hass._x`, `store._data`, an inherited
  `self._async_write_ha_state()`). Home Assistant's documented `_attr_*` entity attributes and the
  names in `ALLOWED`, each with its reason, are exempt.
- an import of a private Home Assistant module or name (`from homeassistant.helpers._z import ...`).
- anything beyond the public helpers of a Home Assistant module that is otherwise internal
  (`INTERNAL_MODULES`), however it is reached: imported, aliased (`x = restore_state`), through a
  parent package (`helpers.restore_state.async_get`) or `getattr`. `restore_state.async_get` returns
  `RestoreStateData`, whose public-looking attributes like `last_states` are internal.
- a `hass.data` key that is not the integration's own: a constant the integration defines or a string
  starting with its domain. Other keys are Home Assistant's internal stores (`hass.data["restore_state"]`).

Not covered: attribute names computed at runtime, `hass.data` reached through another variable, and
public-looking internals of modules not listed in `INTERNAL_MODULES`.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

import pytest

INTEGRATION = Path(__file__).resolve().parent.parent / "custom_components" / "better_xiaomi_cloud_map_extractor"
DOMAIN = INTEGRATION.name

# Home Assistant modules whose public surface is only a few names; everything else in them is internal.
INTERNAL_MODULES: dict[str, dict[str, str]] = {
    "homeassistant.helpers.restore_state": {
        "RestoreEntity": "the entity's restored state: async_get_last_state, async_get_last_extra_data",
        "ExtraStoredData": "the type of an entity's extra restored data",
        "RestoredExtraData": "the extra restored data of an entity",
    },
}
# Underscored names that are fine all the same: name -> (reason, the one file it is fine in, or None
# for any). Add one only with the documentation or ownership that makes it fine;
# test_allowed_names_are_used drops the ones no longer used.
ALLOWED: dict[str, tuple[str, str | None]] = {
    # ConfigFlow helpers Home Assistant documents for integrations' config flows
    # (developers.home-assistant.io, "Config flow").
    "_abort_if_unique_id_configured": ("documented ConfigFlow helper (unique ids)", None),
    "_async_abort_entries_match": ("documented ConfigFlow helper (duplicate entries)", None),
    "_async_current_entries": ("documented ConfigFlow helper (existing entries)", None),
    "_get_reauth_entry": ("documented ConfigFlow helper (reauthentication)", None),
    "_get_reconfigure_entry": ("documented ConfigFlow helper (reconfiguration)", None),
    # Not Home Assistant: map parsers pinned exactly in manifest.json.
    "_draw_on_new_layer": ("vacuum-map-parser-base ImageGenerator", "connector/vacuums/ijai_render.py"),
    "_get_color": ("vacuum-map-parser-base ImageGenerator, which the iJai renderer extends",
                   "connector/vacuums/ijai_render.py"),
    "_use_transparency": ("vacuum-map-parser-base ImageGenerator", "connector/vacuums/ijai_render.py"),
    "_image_generator": ("vacuum-map-parser-ijai IjaiMapDataParser", "connector/vacuums/ijai_render.py"),
    "_iv": ("vacuum-map-parser-dreame DreameMapDataParser", "connector/vacuums/vacuum_dreame.py"),
    # The integration's own XiaomiCloudClient, read in its own from_config.
    "_session": ("XiaomiCloudClient's own session", "connector/xiaomi_cloud/client.py"),
}
HOW_TO_FIX = (
    "Home Assistant can change or remove internals in any release without notice (2026.11 removed "
    "RestoreStateData.last_states, which broke setup for every user of v1.4.0-alpha.172.1). Use a public "
    "API instead: an entity's own RestoreEntity.async_get_last_state()/async_get_last_extra_data(), the "
    "registries' async_get helpers, or data the integration stores itself."
)
ATTRIBUTE_FUNCTIONS = {"getattr", "hasattr", "setattr", "delattr"}
HASS_DATA_METHODS = {"get", "setdefault", "pop"}


@dataclass(frozen=True)
class Use:
    file: str
    line: int
    what: str

    def __str__(self) -> str:
        return f"{self.file}:{self.line}: {self.what}"


def private(name: str) -> bool:
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def own_members(trees: dict[str, ast.Module]) -> set[str]:
    """Underscored members of the integration's own classes: methods, class attributes, self./cls. stores."""
    names: set[str] = set()
    for tree in trees.values():
        for cls in (node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)):
            for item in cls.body:
                if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                    names.add(item.name)
                elif isinstance(item, ast.Assign | ast.AnnAssign):
                    targets = item.targets if isinstance(item, ast.Assign) else [item.target]
                    names |= {target.id for target in targets if isinstance(target, ast.Name)}
            for node in ast.walk(cls):
                if (isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store)
                        and isinstance(node.value, ast.Name) and node.value.id in ("self", "cls")):
                    names.add(node.attr)
    return {name for name in names if private(name)}


def own_constants(trees: dict[str, ast.Module]) -> set[str]:
    """Module-level names the integration assigns: its own hass.data keys among them."""
    names: set[str] = set()
    for tree in trees.values():
        for item in tree.body:
            if isinstance(item, ast.Assign | ast.AnnAssign):
                targets = item.targets if isinstance(item, ast.Assign) else [item.target]
                names |= {target.id for target in targets if isinstance(target, ast.Name)}
    return names


def attribute_uses(tree: ast.Module) -> list[tuple[ast.expr, str, int]]:
    """(receiver, attribute name, line) of every attribute access, getattr & co. with a constant name included."""
    uses: list[tuple[ast.expr, str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            uses.append((node.value, node.attr, node.lineno))
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ATTRIBUTE_FUNCTIONS
              and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant)
              and isinstance(node.args[1].value, str)):
            uses.append((node.args[0], node.args[1].value, node.lineno))
    return uses


def homeassistant_names(tree: ast.Module) -> dict[str, str]:
    """Local names bound to a Home Assistant module or object, as dotted paths ("helpers" -> "homeassistant.helpers")."""
    bound: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            if node.module.split(".")[0] == "homeassistant":
                for alias in node.names:
                    bound[alias.asname or alias.name] = f"{node.module}.{alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == "homeassistant":
                    if alias.asname:
                        bound[alias.asname] = alias.name
                    else:
                        bound["homeassistant"] = "homeassistant"
    # Plain aliases ("x = restore_state"), until nothing new binds.
    assignments = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
    ]
    changed = True
    while changed:
        changed = False
        for node in assignments:
            target = node.targets[0]
            assert isinstance(target, ast.Name)
            path = dotted(node.value, bound)
            if path is not None and bound.get(target.id) != path:
                bound[target.id] = path
                changed = True
    return bound


def dotted(node: ast.expr, bound: dict[str, str]) -> str | None:
    """The Home Assistant path an expression names (helpers.restore_state -> homeassistant.helpers.restore_state)."""
    if isinstance(node, ast.Name):
        return bound.get(node.id)
    if isinstance(node, ast.Attribute):
        parent = dotted(node.value, bound)
        return None if parent is None else f"{parent}.{node.attr}"
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr"
            and len(node.args) == 2 and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str)):
        parent = dotted(node.args[0], bound)
        return None if parent is None else f"{parent}.{node.args[1].value}"
    return None


def hass_data(node: ast.expr) -> bool:
    """Whether an expression is `hass.data` (or `<something>.hass.data`)."""
    return (isinstance(node, ast.Attribute) and node.attr == "data"
            and ((isinstance(node.value, ast.Name) and node.value.id == "hass")
                 or (isinstance(node.value, ast.Attribute) and node.value.attr == "hass")))


def own_key(key: ast.expr, constants: set[str]) -> bool:
    if isinstance(key, ast.Name):
        return key.id in constants or key.id == "DOMAIN"
    if isinstance(key, ast.Constant) and isinstance(key.value, str):
        return key.value.startswith(DOMAIN)
    if isinstance(key, ast.JoinedStr) and key.values:
        first = key.values[0]
        if isinstance(first, ast.FormattedValue):
            return isinstance(first.value, ast.Name) and first.value.id == "DOMAIN"
        return isinstance(first, ast.Constant) and str(first.value).startswith(DOMAIN)
    return False


def internal_uses(path: str, tree: ast.Module, members: set[str], constants: set[str]) -> list[Use]:
    uses: list[Use] = []
    file = path.removeprefix(f"custom_components/{DOMAIN}/")
    bound = homeassistant_names(tree)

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
                if private(alias.name):
                    uses.append(Use(path, node.lineno, f"imports the private name {node.module}.{alias.name}"))
                else:
                    check_internal(node.module, alias.name, node.lineno)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == "homeassistant" and any(private(p) for p in alias.name.split(".")):
                    uses.append(Use(path, node.lineno, f"imports the private module {alias.name}"))
        elif isinstance(node, ast.Subscript) and hass_data(node.value) and not own_key(node.slice, constants):
            uses.append(Use(path, node.lineno, f"reads hass.data[{ast.unparse(node.slice)}], not the integration's key"))
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and hass_data(node.func.value)
              and node.func.attr in HASS_DATA_METHODS and node.args and not own_key(node.args[0], constants)):
            key = ast.unparse(node.args[0])
            uses.append(Use(path, node.lineno, f"reads hass.data.{node.func.attr}({key}), not the integration's key"))
        elif (isinstance(node, ast.Compare) and len(node.comparators) == 1 and hass_data(node.comparators[0])
              and isinstance(node.ops[0], ast.In | ast.NotIn) and not own_key(node.left, constants)):
            uses.append(Use(path, node.lineno, f"checks {ast.unparse(node.left)} in hass.data, not the integration's key"))

    for receiver, name, line in attribute_uses(tree):
        on_self = isinstance(receiver, ast.Name) and receiver.id in ("self", "cls")
        allowed = name in ALLOWED and ALLOWED[name][1] in (None, file)
        if (private(name) and not name.startswith("_attr_") and not allowed
                and not (on_self and name in members)):
            where = "on self" if on_self else f"on {ast.unparse(receiver)}"
            uses.append(Use(path, line, f"uses the private name {name} {where}, which the integration does not own"))
        module = dotted(receiver, bound)
        if module is not None:
            check_internal(module, name, line)
    return uses


def scan(sources: dict[str, str]) -> list[Use]:
    trees = {path: ast.parse(source, filename=path) for path, source in sources.items()}
    members, constants = own_members(trees), own_constants(trees)
    return sorted(
        (use for path, tree in trees.items() for use in internal_uses(path, tree, members, constants)),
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
        name
        for source in integration_sources().values()
        for _receiver, name, _line in attribute_uses(ast.parse(source))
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
        # An underscored name the integration also defines, read on a Home Assistant object
        "class Cache:\n    def __init__(self):\n        self._data = {}\n"
        "def stored(hass):\n    return session_store(hass, 'mac')._data\n",
        "def unload(hass):\n    return getattr(hass, '_background_tasks')\n",
        "def unload(hass):\n    return hasattr(hass, '_background_tasks')\n",
        "def restored(hass):\n    return hass.data['restore_state'].last_states\n",
        "from homeassistant.helpers.restore_state import RestoreEntity\n"
        "def restored(hass):\n    return hass.data.get('restore_state')\n",
        "from homeassistant import helpers\nhelpers.restore_state.async_get(None)\n",
        "import homeassistant\nhomeassistant.helpers.restore_state.async_get(None)\n",
        "from homeassistant.helpers import restore_state\nx = restore_state\nx.async_get(None)\n",
        "from homeassistant.helpers import restore_state\ngetattr(restore_state, 'async_get')(None)\n",
        "def restored(hass):\n    return 'restore_state' in hass.data\n",
        # an allowance scoped to one file does not reach another
        "def session(client):\n    return client._session\n",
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
        "class Store:\n    def __init__(self):\n        self._private = True\n    def save(self):\n"
        "        return self._private\n",
        "class Coordinator:\n    async def _async_update_data(self):\n        return await self._async_update_data()\n",
        "from homeassistant.core import HomeAssistant\nHomeAssistant.__name__\n",
        "DATA_CACHE = 'better_xiaomi_cloud_map_extractor_cache'\n"
        "def cache(hass):\n    hass.data[DATA_CACHE] = 1\n    return hass.data.get(DATA_CACHE), hass.data.setdefault(DATA_CACHE, 2)\n",
        "def cache(hass):\n    return hass.data['better_xiaomi_cloud_map_extractor_cache']\n",
        "class Base:\n    def __init__(self):\n        self._lock = None\nclass Child(Base):\n"
        "    def run(self):\n        return self._lock\n",
        "def entry_runtime(entry):\n    return getattr(entry, 'runtime_data', None)\n",
    ],
)
def test_public_api_and_own_names_pass(source: str) -> None:
    assert scan({"example.py": source}) == []
