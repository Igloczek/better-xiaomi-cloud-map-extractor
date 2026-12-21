"""The integration uses only Home Assistant's public API.

Home Assistant changes its internals in any release, with no deprecation: 2026.11 removed
`RestoreStateData.last_states`, and v1.4.0-alpha.172.1, which read it, failed to set up on every newer
Home Assistant. This check reads the integration's source and fails on:

- an underscored attribute (also through `getattr`, `hasattr`, `setattr` or `delattr` with a constant
  name) other than on `self` or `cls` for a member the enclosing class or one of its integration-owned
  bases defines: Home
  Assistant's private attributes and methods (`hass._x`, `store._data`, an inherited
  `self._async_write_ha_state()`). Home Assistant's documented `_attr_*` entity attributes and the
  names in `ALLOWED`, each with its reason, are exempt.
- an import of a private Home Assistant module or name (`from homeassistant.helpers._z import ...`).
- anything beyond the public helpers of a Home Assistant module that is otherwise internal
  (`INTERNAL_MODULES`), however it is reached: imported, aliased (`x = restore_state`), through a
  parent package (`helpers.restore_state.async_get`) or `getattr`. `restore_state.async_get` returns
  `RestoreStateData`, whose public-looking attributes like `last_states` are internal.
- a `hass.data` key that is not the integration's own: a string starting with its domain, or a
  module constant whose value is one (`HassKey(f"{DOMAIN}_x")`, also imported from another module of the
  integration). Other keys are Home Assistant's internal stores (`hass.data["restore_state"]`, also as
  `RESTORE = "restore_state"`).

Classes are told apart by file and name; a base counts when it is defined in the same file or imported
from another module of the integration (`from .base import Base`, `from . import base` and `base.Base`).

Not covered: attribute names computed at runtime, `hass.data` reached through another variable,
public-looking internals of modules not listed in `INTERNAL_MODULES`, aliases bound in one scope
and used in another (bindings are read by line, not by scope), absolute imports of the integration's own
modules, and module names bound other than by an assignment or a relative import.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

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
# Each name maps to its reason and where it is allowed: one file, several, or None for anywhere.
ALLOWED: dict[str, tuple[str, str | tuple[str, ...] | None]] = {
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
    "_image_generator": ("vacuum-map-parser-base MapDataParser (the iJai parser, and the XTL parser that extends it)",
                         ("connector/vacuums/ijai_render.py", "connector/vacuums/map_parser_xtl.py")),
    "_image_config": ("vacuum-map-parser-base MapDataParser, which the XTL parser extends",
                      "connector/vacuums/map_parser_xtl.py"),
    "_palette": ("vacuum-map-parser-base MapDataParser, which the XTL parser extends",
                 "connector/vacuums/map_parser_xtl.py"),
    "_iv": ("vacuum-map-parser-dreame DreameMapDataParser", "connector/vacuums/vacuum_dreame.py"),
    # The integration's own XiaomiCloudClient, read in its own from_config.
    "_session": ("XiaomiCloudClient's own session", "connector/xiaomi_cloud/client.py"),
}
def allowed_in(files: str | tuple[str, ...] | None, file: str) -> bool:
    """Whether an ALLOWED entry's files (one, several, or None for anywhere) include this file."""
    return files is None or file in ((files,) if isinstance(files, str) else files)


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


Position = tuple[int, int]
Bindings = dict[str, list[tuple[Position, str | None]]]
# A class or module constant of the integration: (file, name).
Ref = tuple[str, str]
# What a relative import binds a local name to: (file, name in it), or (file, None) for the module itself.
Imports = dict[str, tuple[str, str | None]]


def module_file(path: str, level: int, module: str | None, files: set[str]) -> str | None:
    """The scanned file a relative import from `path` names (`from ..x import` with level 2, module x)."""
    package = PurePosixPath(path).parent
    for _ in range(level - 1):
        package = package.parent
    target = package.joinpath(*module.split(".")) if module else package
    candidates = [target / "__init__.py"] + ([target.parent / f"{target.name}.py"] if module else [])
    return next((str(candidate) for candidate in candidates if str(candidate) in files), None)


def relative_imports(path: str, tree: ast.Module, files: set[str]) -> Imports:
    """The module-level names a file binds by importing another module of the integration, or a name from one."""
    found: Imports = {}
    for node in class_statements(tree.body):
        if not isinstance(node, ast.ImportFrom) or node.level == 0:
            continue
        for alias in node.names:
            submodule = f"{node.module}.{alias.name}" if node.module else alias.name
            if (file := module_file(path, node.level, submodule, files)) is not None:
                found[alias.asname or alias.name] = (file, None)
            elif (file := module_file(path, node.level, node.module, files)) is not None:
                found[alias.asname or alias.name] = (file, alias.name)
    return found


def all_imports(trees: dict[str, ast.Module]) -> dict[str, Imports]:
    return {path: relative_imports(path, tree, set(trees)) for path, tree in trees.items()}


def class_members(trees: dict[str, ast.Module], imports: dict[str, Imports]) -> dict[Ref, set[str]]:
    """Underscored members each of the integration's classes defines itself, with those of its own bases.

    Classes are keyed by file and name. Members are methods, class attributes and self./cls. stores,
    not those of nested classes. A class's bases count only when they are integration classes too: one in
    the same file, or one imported from another module of the integration; a Home Assistant base
    contributes nothing.
    """
    own: dict[Ref, set[str]] = {}
    bases: dict[Ref, list[ast.expr]] = {}
    for path, tree in trees.items():
        for cls in (node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)):
            names = own.setdefault((path, cls.name), set())
            for item in class_statements(cls.body):
                if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                    names.add(item.name)
                elif isinstance(item, ast.Assign | ast.AnnAssign):
                    targets = item.targets if isinstance(item, ast.Assign) else [item.target]
                    names |= {target.id for target in targets if isinstance(target, ast.Name)}
            for node in in_class(cls):
                if (isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store)
                        and isinstance(node.value, ast.Name) and node.value.id in ("self", "cls")):
                    names.add(node.attr)
            bases.setdefault((path, cls.name), []).extend(cls.bases)

    def defined(path: str, name: str, seen: frozenset[Ref] = frozenset()) -> Ref | None:
        """The integration class a name in a file is: defined there, or imported (also re-exported)."""
        if (path, name) in own:
            return path, name
        file, imported = imports[path].get(name, (path, None))
        if imported is None or (file, imported) in seen:
            return None
        return defined(file, imported, seen | {(path, name)})

    def base_class(path: str, base: ast.expr) -> Ref | None:
        if isinstance(base, ast.Name):
            return defined(path, base.id)
        if isinstance(base, ast.Attribute) and isinstance(base.value, ast.Name):
            module, name = imports[path].get(base.value.id, (path, ""))
            if name is None:
                return defined(module, base.attr)
        return None

    def members(cls: Ref, seen: frozenset[Ref] = frozenset()) -> set[str]:
        found = {member for member in own.get(cls, set()) if private(member)}
        for base in bases.get(cls, []):
            if (resolved := base_class(cls[0], base)) is not None and resolved not in seen | {cls}:
                found |= members(resolved, seen | {cls})
        return found

    return {cls: members(cls) for cls in own}


def class_statements(body: list[ast.stmt]) -> list[ast.stmt]:
    """A class body's statements, also those under if/try/with (such as `if TYPE_CHECKING:` declarations)."""
    found: list[ast.stmt] = []
    for item in body:
        found.append(item)
        if isinstance(item, ast.If | ast.With):
            found += class_statements(item.body) + class_statements(getattr(item, "orelse", []))
        elif isinstance(item, ast.Try):
            found += class_statements(item.body + item.orelse + item.finalbody)
            for handler in item.handlers:
                found += class_statements(handler.body)
    return found


def in_class(cls: ast.ClassDef) -> list[ast.AST]:
    """The nodes of a class body, without those of classes nested in it."""
    found: list[ast.AST] = []
    pending: list[ast.AST] = [node for node in cls.body if not isinstance(node, ast.ClassDef)]
    while pending:
        node = pending.pop()
        found.append(node)
        pending.extend(child for child in ast.iter_child_nodes(node) if not isinstance(child, ast.ClassDef))
    return found


@dataclass(frozen=True)
class Keys:
    """The integration's own hass.data keys among module constants, and how each file imports others."""

    constants: set[Ref]
    imports: dict[str, Imports]

    def own(self, path: str, key: ast.expr) -> bool:
        """Whether a key read in `path` is the integration's: its domain, or a string starting with it.

        Also a constant whose value is one, imported or as `module.NAME`, and a call wrapping one
        (`HassKey(f"{DOMAIN}_x")`).
        """
        if isinstance(key, ast.Name):
            if (path, key.id) in self.constants:
                return True
            file, name = self.imports[path].get(key.id, (path, None))
            return name is not None and (file, name) in self.constants
        if isinstance(key, ast.Attribute) and isinstance(key.value, ast.Name):
            module, name = self.imports[path].get(key.value.id, (path, ""))
            return name is None and (module, key.attr) in self.constants
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            return key.value.startswith(DOMAIN)
        if isinstance(key, ast.JoinedStr) and key.values:
            first = key.values[0]
            if isinstance(first, ast.FormattedValue):
                return isinstance(first.value, ast.Name | ast.Attribute) and self.own(path, first.value)
            return isinstance(first, ast.Constant) and str(first.value).startswith(DOMAIN)
        if isinstance(key, ast.Call) and key.args:
            return self.own(path, key.args[0])
        return False


def own_keys(trees: dict[str, ast.Module], imports: dict[str, Imports]) -> Keys:
    """The module constants whose every binding is one of the integration's own keys.

    A constant counts by its value, not its name (`RESTORE = "restore_state"` is Home Assistant's
    key). Constants derived from others (`f"{DOMAIN}_x"`, imported ones) resolve until nothing changes.
    """
    unknown = ast.Constant(value=None)  # a binding by tuple unpacking: never the integration's key
    bindings: dict[Ref, list[ast.expr]] = {}
    for path, tree in trees.items():
        for item in class_statements(tree.body):
            if isinstance(item, ast.Assign | ast.AnnAssign) and item.value is not None:
                for target in item.targets if isinstance(item, ast.Assign) else [item.target]:
                    for name in (node for node in ast.walk(target) if isinstance(node, ast.Name)):
                        bindings.setdefault((path, name.id), []).append(item.value if name is target else unknown)
        for name in imports[path]:
            bindings.setdefault((path, name), []).append(ast.Name(id=name))
    keys = Keys(set(), imports)
    changed = True
    while changed:
        changed = False
        for (path, name), values in bindings.items():
            if (path, name) not in keys.constants and all(keys.own(path, value) for value in values):
                keys.constants.add((path, name))
                changed = True
    return keys


def attribute_uses(tree: ast.Module) -> list[tuple[ast.expr, str, int, str | None]]:
    """(receiver, attribute name, line, enclosing class) of every attribute access.

    getattr, hasattr, setattr and delattr with a constant name count as one.
    """
    uses: list[tuple[ast.expr, str, int, str | None]] = []
    classes = [node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]
    owner = {id(node): cls.name for cls in classes for node in in_class(cls)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            uses.append((node.value, node.attr, node.lineno, owner.get(id(node))))
        elif constant_getattr(node, ATTRIBUTE_FUNCTIONS):
            assert isinstance(node, ast.Call)
            name = node.args[1]
            assert isinstance(name, ast.Constant)
            uses.append((node.args[0], name.value, node.lineno, owner.get(id(node))))
    return uses


def constant_getattr(node: ast.AST, functions: set[str]) -> bool:
    """A call such as getattr(x, "name") or getattr(x, "name", default)."""
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in functions
            and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str))


def homeassistant_names(tree: ast.Module) -> Bindings:
    """Where each local name is bound to a Home Assistant module or object, by source position.

    Imports bind "helpers" to "homeassistant.helpers"; assignments ("x = restore_state", annotated
    ones with a value too) bind an alias, and rebinding to anything else unbinds it. A binding takes
    effect where its statement ends, so the statement's own right-hand side reads the one before.
    Bindings are read in source order, one pass.
    """
    bound: Bindings = {}

    def bind(name: str, node: ast.stmt, path: str | None) -> None:
        end = (node.end_lineno or node.lineno, node.end_col_offset or 0)
        bound.setdefault(name, []).append((end, path))

    events: list[tuple[int, int, ast.stmt]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom | ast.Import | ast.Assign | ast.AnnAssign):
            events.append((node.lineno, node.col_offset, node))
    for _line, _col, node in sorted(events, key=lambda event: (event[0], event[1])):
        if isinstance(node, ast.ImportFrom):
            if node.module and node.level == 0 and node.module.split(".")[0] == "homeassistant":
                for alias in node.names:
                    bind(alias.asname or alias.name, node, f"{node.module}.{alias.name}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == "homeassistant":
                    bind(alias.asname or "homeassistant", node, alias.name if alias.asname else "homeassistant")
        elif isinstance(node, ast.Assign):
            path = dotted(node.value, bound)
            for target in node.targets:
                if isinstance(target, ast.Name):
                    bind(target.id, node, path)
        elif isinstance(node, ast.AnnAssign) and node.value is not None and isinstance(node.target, ast.Name):
            bind(node.target.id, node, dotted(node.value, bound))
    return bound


def lookup(bound: Bindings, name: ast.Name) -> str | None:
    """The binding in force where a name is read: the last one whose statement ended before it."""
    path = None
    for end, bound_path in bound.get(name.id, []):
        if end <= (name.lineno, name.col_offset):
            path = bound_path
    return path


def dotted(node: ast.expr, bound: Bindings) -> str | None:
    """The Home Assistant path an expression names (helpers.restore_state -> homeassistant.helpers.restore_state)."""
    if isinstance(node, ast.Name):
        return lookup(bound, node)
    if isinstance(node, ast.Attribute):
        parent = dotted(node.value, bound)
        return None if parent is None else f"{parent}.{node.attr}"
    if constant_getattr(node, {"getattr"}):
        assert isinstance(node, ast.Call)
        name = node.args[1]
        assert isinstance(name, ast.Constant)
        parent = dotted(node.args[0], bound)
        return None if parent is None else f"{parent}.{name.value}"
    return None


def hass_data(node: ast.expr) -> bool:
    """Whether an expression is `hass.data` (or `<something>.hass.data`)."""
    return (isinstance(node, ast.Attribute) and node.attr == "data"
            and ((isinstance(node.value, ast.Name) and node.value.id == "hass")
                 or (isinstance(node.value, ast.Attribute) and node.value.attr == "hass")))


def internal_uses(path: str, tree: ast.Module, members: dict[Ref, set[str]], keys: Keys) -> list[Use]:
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
        elif isinstance(node, ast.Subscript) and hass_data(node.value) and not keys.own(path, node.slice):
            uses.append(Use(path, node.lineno, f"reads hass.data[{ast.unparse(node.slice)}], not the integration's key"))
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and hass_data(node.func.value)
              and node.func.attr in HASS_DATA_METHODS and node.args and not keys.own(path, node.args[0])):
            key = ast.unparse(node.args[0])
            uses.append(Use(path, node.lineno, f"reads hass.data.{node.func.attr}({key}), not the integration's key"))
        elif (isinstance(node, ast.Compare) and len(node.comparators) == 1 and hass_data(node.comparators[0])
              and isinstance(node.ops[0], ast.In | ast.NotIn) and not keys.own(path, node.left)):
            uses.append(Use(path, node.lineno, f"checks {ast.unparse(node.left)} in hass.data, not the integration's key"))

    for receiver, name, line, owner in attribute_uses(tree):
        on_self = isinstance(receiver, ast.Name) and receiver.id in ("self", "cls")
        allowed = name in ALLOWED and allowed_in(ALLOWED[name][1], file)
        own = on_self and owner is not None and name in members.get((path, owner), set())
        if private(name) and not name.startswith("_attr_") and not allowed and not own:
            where = "on self" if on_self else f"on {ast.unparse(receiver)}"
            uses.append(Use(path, line, f"uses the private name {name} {where}, which the integration does not own"))
        module = dotted(receiver, bound)
        if module is not None:
            check_internal(module, name, line)
    return uses


def scan(sources: dict[str, str]) -> list[Use]:
    trees = {path: ast.parse(source, filename=path) for path, source in sources.items()}
    imports = all_imports(trees)
    members, keys = class_members(trees, imports), own_keys(trees, imports)
    return sorted(
        (use for path, tree in trees.items() for use in internal_uses(path, tree, members, keys)),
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


def unused_allowances(sources: dict[str, str]) -> list[str]:
    """ALLOWED names not used where their allowance applies: in their file, or anywhere if global."""
    used = {
        (name, path.removeprefix(f"custom_components/{DOMAIN}/"))
        for path, source in sources.items()
        for _receiver, name, _line, _owner in attribute_uses(ast.parse(source))
    }
    return sorted(
        name for name, (_reason, file) in ALLOWED.items()
        if not any(used_name == name and allowed_in(file, used_file) for used_name, used_file in used)
    )


def test_allowed_names_are_used() -> None:
    unused = unused_allowances(integration_sources())
    assert not unused, f"no longer used, remove from ALLOWED: {unused}"


def test_an_allowance_counts_only_in_its_file() -> None:
    sources = integration_sources()
    client = f"custom_components/{DOMAIN}/connector/xiaomi_cloud/client.py"
    sources[client] = sources[client].replace("._session", ".renamed_session")
    assert "_session" in unused_allowances(sources)
    assert unused_allowances(integration_sources()) == []


def test_an_allowance_for_several_files_applies_in_each_and_nowhere_else() -> None:
    files = ("connector/vacuums/ijai_render.py", "connector/vacuums/map_parser_xtl.py")
    assert allowed_in(files, "connector/vacuums/ijai_render.py")
    assert allowed_in(files, "connector/vacuums/map_parser_xtl.py")
    assert not allowed_in(files, "connector/vacuums/vacuum_dreame.py")
    assert allowed_in(None, "connector/vacuums/vacuum_dreame.py")
    other = "class Parser:\n    def draw(self):\n        return self._image_generator\n"
    uses = scan({f"custom_components/{DOMAIN}/connector/vacuums/vacuum_dreame.py": other})
    assert [use.line for use in uses] == [3]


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
        "from homeassistant import helpers\ngetattr(helpers, 'restore_state', None).async_get(None)\n",
        "from homeassistant import helpers\nrs = getattr(helpers, 'restore_state', None)\nrs.async_get(None)\n",
        # an unrelated class's member does not make an inherited Home Assistant private name own
        "class Local:\n    _async_write_ha_state = None\n"
        "class Sensor:\n    def update(self):\n        self._async_write_ha_state()\n",
        "class Local:\n    def __init__(self):\n        self._hidden = 1\n"
        "class Other:\n    def read(self):\n        return self._hidden\n",
        # a rebound alias is resolved where it is used
        "from homeassistant.helpers import restore_state\nx = restore_state.RestoreEntity\nx = restore_state\n"
        "x.async_get(None)\n",
        # an annotated assignment binds an alias; a bare annotation keeps it
        "from homeassistant import helpers\nrs: object = helpers.restore_state\nrs.async_get(None)\n",
        "from homeassistant.helpers import restore_state\nrs: object = restore_state\nrs: object\nrs.async_get(None)\n",
        # an assignment's right-hand side reads the binding before it
        "def restored(hass):\n    from homeassistant.helpers import restore_state\n"
        "    restore_state = restore_state.async_get(hass)\n    return restore_state.last_states\n",
        # a constant is the integration's key only by its value: this one is Home Assistant's
        "RESTORE = 'restore_state'\ndef restored(hass):\n    return hass.data[RESTORE].last_states\n",
        "RESTORE = f'restore_{1}'\ndef restored(hass):\n    return hass.data.get(RESTORE)\n",
        "KEY = HassKey('restore_state')\ndef restored(hass):\n    return hass.data[KEY]\n",
        "KEY = 'better_xiaomi_cloud_map_extractor_x'\nKEY = 'restore_state'\n"
        "def restored(hass):\n    return hass.data[KEY]\n",
        "DOMAIN = 'restore_state'\ndef restored(hass):\n    return hass.data[DOMAIN]\n",
        "DOMAIN = 'restore'\ndef restored(hass):\n    return hass.data[f'{DOMAIN}_state']\n",
        {"const.py": "RESTORE = 'restore_state'\n",
         "example.py": "from .const import RESTORE\ndef restored(hass):\n    return hass.data[RESTORE]\n"},
        # a same-named class in another module owns nothing here
        {"a.py": "class Sensor:\n    def __init__(self):\n        self._async_write_ha_state = None\n",
         "b.py": "class Sensor:\n    def update(self):\n        self._async_write_ha_state()\n"},
        {"a.py": "class Base:\n    _async_write_ha_state = None\n",
         "b.py": "class Base:\n    pass\nclass Sensor(Base):\n    def update(self):\n        self._async_write_ha_state()\n"},
        # a directly nested class's members are not the outer class's
        "class Outer:\n    class Inner:\n        def __init__(self):\n            self._async_write_ha_state = None\n"
        "    def update(self):\n        self._async_write_ha_state()\n",
    ],
)
def test_internals_are_caught(source: str | dict[str, str]) -> None:
    assert scan(source if isinstance(source, dict) else {"example.py": source})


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
        # rebinding an alias terminates and is resolved where it is used
        "from homeassistant.helpers import restore_state\nx = restore_state.RestoreEntity\n"
        "x = restore_state.ExtraStoredData\n",
        "from homeassistant.helpers import restore_state\nx = restore_state\nx = 1\nx.async_get\n",
        "from typing import TYPE_CHECKING\nclass Base:\n    if TYPE_CHECKING:\n        def _after(self): ...\n"
        "class Steps(Base):\n    def run(self):\n        return self._after()\n",
        "class Grand:\n    def __init__(self):\n        self._lock = None\nclass Base(Grand):\n    pass\n"
        "class Child(Base):\n    def run(self):\n        return self._lock\n",
        "from homeassistant.helpers import restore_state\nrs: object = restore_state\nrs: int = 1\nrs.async_get\n",
        # constants whose value is the integration's key, directly or derived from DOMAIN
        "from typing import Final\nDOMAIN: Final = 'better_xiaomi_cloud_map_extractor'\n"
        "DATA_X = HassKey(f'{DOMAIN}_x')\nKEY = DATA_X\n"
        "def cache(hass):\n    return hass.data[DOMAIN], hass.data.get(DATA_X), KEY in hass.data, hass.data[f'{DOMAIN}_y']\n",
        {"custom_components/better_xiaomi_cloud_map_extractor/const.py":
             "DOMAIN = 'better_xiaomi_cloud_map_extractor'\n",
         "custom_components/better_xiaomi_cloud_map_extractor/issues.py":
             "from .const import DOMAIN\nDATA_FAILURES = HassKey(f'{DOMAIN}_failures')\n",
         "custom_components/better_xiaomi_cloud_map_extractor/sub/diagnostics.py":
             "from ..issues import DATA_FAILURES as FAILURES\nfrom .. import const\n"
             "def failures(hass):\n    return hass.data.get(FAILURES), hass.data[const.DOMAIN]\n"},
        # a base imported from another module of the integration
        {"pkg/base.py": "class Base:\n    def __init__(self):\n        self._lock = None\n",
         "pkg/child.py": "from .base import Base\nclass Child(Base):\n    def run(self):\n        return self._lock\n",
         "pkg/other.py": "from . import base\nclass Other(base.Base):\n    def run(self):\n        return self._lock\n",
         "pkg/sub/deep.py": "from ..base import Base as Root\nclass Deep(Root):\n    def run(self):\n        return self._lock\n"},
        # one module's Sensor owns what it stores
        {"a.py": "class Sensor:\n    def __init__(self):\n        self._value = None\n    def read(self):\n"
                 "        return self._value\n",
         "b.py": "class Unrelated:\n    pass\n"},
        "class Outer:\n    class Inner:\n        def __init__(self):\n            self._x = None\n"
        "        def read(self):\n            return self._x\n    def make(self):\n        return self.Inner()\n",
    ],
)
def test_public_api_and_own_names_pass(source: str | dict[str, str]) -> None:
    assert scan(source if isinstance(source, dict) else {"example.py": source}) == []
