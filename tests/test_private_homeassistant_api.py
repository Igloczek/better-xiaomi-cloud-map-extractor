"""The integration uses only Home Assistant's public API.

Home Assistant changes its internals in any release, with no deprecation: 2026.11 removed
`RestoreStateData.last_states`, and v1.4.0-alpha.172.1, which read it, failed to set up on every newer
Home Assistant. This check reads the integration's source and fails on:

- an underscored attribute (also through `getattr`, `hasattr`, `setattr` or `delattr` with a constant
  name) other than on `self` or `cls` for a member the enclosing class or one of its integration-owned
  bases defines: Home Assistant's private attributes and methods (`hass._x`, `store._data`, an
  inherited `self._async_write_ha_state()`). Home Assistant's documented `_attr_*` entity attributes and the
  names in `ALLOWED`, each with its reason, are exempt.
- an import of a private Home Assistant module or name (`from homeassistant.helpers._z import ...`).
- anything beyond the public helpers of a Home Assistant module that is otherwise internal
  (`INTERNAL_MODULES`), however it is reached: imported, aliased (`x = restore_state`), through a
  parent package (`helpers.restore_state.async_get`) or `getattr`. `restore_state.async_get` returns
  `RestoreStateData`, whose public-looking attributes like `last_states` are internal.
- a `hass.data` key that is not the integration's own: a string starting with its domain, or a
  constant only ever bound to one (`HassKey(f"{DOMAIN}_x")`, also imported from another module of the
  integration). Other keys are Home Assistant's internal stores (`hass.data["restore_state"]`, also as
  `RESTORE = "restore_state"`).

Classes are told apart by file and name; a base counts when it is defined in the same file or imported
from another module of the integration (`from .base import Base`, `from . import base` and `base.Base`),
also through a re-export. What the scanner can't resolve is not the integration's: a base class or module
whose name has more than one binding in its file, a key passed through a call other than `HassKey` or
`HassEntryKey`, a constant named like a Python builtin, a parameter or a local variable, or in a file
with a star import, or any of these named with `__` (in a class, `__X` is `_Class__X`). A local name in a
package's `__init__.py` hides the submodule of that name too. Give each its own name.

Not covered: attribute names computed at runtime, `hass.data` reached through another variable,
public-looking internals of modules not listed in `INTERNAL_MODULES`, aliases bound in one scope
and used in another (bindings are read by line, not by scope), Home Assistant
aliases whose name Python mangles (`__X` in a class), and a constant another module assigns to
(`const.DOMAIN = ...`).
"""

from __future__ import annotations

import ast
import builtins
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
ALLOWED: dict[str, tuple[str, str | None]] = {
    # ConfigFlow helpers Home Assistant documents for integrations' config flows
    # (developers.home-assistant.io, "Config flow").
    "_abort_if_unique_id_configured": ("documented ConfigFlow helper (unique ids)", None),
    "_async_abort_entries_match": ("documented ConfigFlow helper (duplicate entries)", None),
    "_async_current_entries": ("documented ConfigFlow helper (existing entries)", None),
    "_get_reauth_entry": ("documented ConfigFlow helper (reauthentication)", None),
    "_get_reconfigure_entry": ("documented ConfigFlow helper (reconfiguration)", None),
    # Not Home Assistant: map parsers pinned exactly in manifest.json.
    "_draw_on_new_layer": ("vacuum-map-parser-base ImageGenerator", "connector/vacuums/room_labels.py"),
    "_get_color": ("vacuum-map-parser-base ImageGenerator, which the room label renderer extends",
                   "connector/vacuums/room_labels.py"),
    "_use_transparency": ("vacuum-map-parser-base ImageGenerator", "connector/vacuums/room_labels.py"),
    "_image_generator": ("vacuum-map-parser-base MapDataParser", "connector/vacuums/room_labels.py"),
    "_parse_rooms": ("vacuum-map-parser-roidmi RoidmiMapDataParser", "connector/vacuums/vacuum_roidmi.py"),
    "_image_parser": ("vacuum-map-parser-roidmi RoidmiMapDataParser", "connector/vacuums/vacuum_roidmi.py"),
    "_iv": ("vacuum-map-parser-dreame DreameMapDataParser", "connector/vacuums/vacuum_dreame.py"),
    # The integration's own XiaomiCloudClient, read in its own from_config.
    "_session": ("XiaomiCloudClient's own session", "connector/xiaomi_cloud/client.py"),
}
HOW_TO_FIX = (
    "Home Assistant can change or remove internals in any release without notice (2026.11 removed "
    "RestoreStateData.last_states, which broke setup for every user of v1.4.0-alpha.172.1). Use a public "
    "API instead: an entity's own RestoreEntity.async_get_last_state()/async_get_last_extra_data(), the "
    "registries' async_get helpers, or data the integration stores itself. A name the integration owns is "
    "reported when something else in its file, or in its package's __init__.py, is bound to it too, or when "
    "it has __ in it: give it its own name."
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
HASS_KEYS = {"homeassistant.util.hass_dict.HassKey", "homeassistant.util.hass_dict.HassEntryKey"}


@dataclass(frozen=True)
class Imported:
    """What a relative import binds a name to: `name` in the module `file`, or the submodule of that name."""

    file: str | None
    name: str
    submodule: str | None


# What binds a name: a relative import, an absolute one (its dotted path), a class, an assigned value,
# or None for anything the scanner does not resolve.
Binding = Imported | str | ast.ClassDef | ast.expr | None


def module_file(path: str, level: int, module: str | None, files: set[str]) -> str | None:
    """The scanned file a relative import from `path` names (`from ..x import` with level 2, module x)."""
    package = PurePosixPath(path).parent
    for _ in range(level - 1):
        package = package.parent
    target = package.joinpath(*module.split(".")) if module else package
    candidates = [target / "__init__.py"] + ([target.parent / f"{target.name}.py"] if module else [])
    return next((str(candidate) for candidate in candidates if str(candidate) in files), None)


def bound_names(node: ast.AST) -> list[str]:
    """The names a node binds, in whatever scope."""
    match node:
        case ast.Name(id=name, ctx=ast.Store() | ast.Del()):
            return [name]
        case ast.Import(names=aliases) | ast.ImportFrom(names=aliases):
            return [alias.asname or alias.name.split(".")[0] for alias in aliases]
        case ast.FunctionDef(name=name) | ast.AsyncFunctionDef(name=name) | ast.ClassDef(name=name):
            return [name]
        case ast.arg(arg=name) | ast.MatchMapping(rest=str(name)):
            return [name]
        case ast.ExceptHandler(name=str(name)) | ast.MatchAs(name=str(name)) | ast.MatchStar(name=str(name)):
            return [name]
        case ast.TypeVar(name=name) | ast.ParamSpec(name=name) | ast.TypeVarTuple(name=name):
            return [name]
    return []


def file_bindings(path: str, tree: ast.Module, files: set[str]) -> dict[str, list[Binding]]:
    """Everything each name is bound to anywhere in a file.

    Resolved are classes and the module's own imports and assignments of a value to a name. Any other
    binding, such as a loop, an unpacking, a parameter or a local variable of the same name, is None.
    """
    found: dict[str, list[Binding]] = {}
    resolved: set[int] = set()

    def bind(name: str, node: ast.AST, binding: Binding) -> None:
        found.setdefault(name, []).append(binding)
        resolved.add(id(node))

    for item in block_statements(tree.body):
        if isinstance(item, ast.ImportFrom):
            for alias in item.names:
                name = alias.asname or alias.name
                if item.level == 0:
                    bind(name, item, f"{item.module}.{alias.name}")
                else:
                    submodule = f"{item.module}.{alias.name}" if item.module else alias.name
                    bind(name, item, Imported(module_file(path, item.level, item.module, files), alias.name,
                                              module_file(path, item.level, submodule, files)))
        elif isinstance(item, ast.Assign):
            for target in item.targets:
                if isinstance(target, ast.Name):
                    bind(target.id, target, item.value)
        elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
            if item.value is None:
                resolved.add(id(item.target))  # a bare annotation binds nothing
            else:
                bind(item.target.id, item.target, item.value)
    for node in ast.walk(tree):
        if id(node) not in resolved:
            for name in bound_names(node):
                bind(name, node, node if isinstance(node, ast.ClassDef) else None)
    return found


@dataclass(frozen=True)
class Names:
    """What the names in the integration's files are bound to.

    A module or class counts as the integration's only when its name has a single binding in its file,
    in any scope: which of several is in force is not worked out.
    """

    files: dict[str, dict[str, list[Binding]]]

    def bindings(self, file: str, name: str) -> list[Binding]:
        """Every binding of a name in a file; a star import can bind any name.

        So can importing a submodule, from any file: it binds the submodule's name in its package. A name
        with `__` in it can be another one: in a class, `__X` is `_Class__X`.
        """
        names = self.files[file]
        bound = names.get(name, []) + ([None] if "*" in names or "__" in name else [])
        if PurePosixPath(file).name == "__init__.py":
            submodule = module_file(file, 1, name, set(self.files))
            if submodule is not None and any(binding != Imported(file, name, submodule) for binding in bound):
                bound.append(None)
        return bound

    def source(self, imported: Imported) -> Ref | None:
        """The file and name an import reads, or None when a submodule has that name."""
        if imported.file is None or imported.submodule is not None:
            return None
        return imported.file, imported.name

    def submodule(self, imported: Imported) -> str | None:
        """The submodule an import names, or None when its package also binds that name to anything else.

        Which of the two the import reads depends on what ran first, which is not worked out.
        """
        if imported.file is not None and any(
                binding != imported for binding in self.bindings(imported.file, imported.name)):
            return None
        return imported.submodule

    def follow(self, file: str, name: str, seen: frozenset[Ref] = frozenset()) -> tuple[str, str | None] | None:
        """The class (file, name) or module (file, None) of the integration a name in a file is."""
        bindings = self.bindings(file, name)
        if len(bindings) != 1 or (file, name) in seen:
            return None
        binding = bindings[0]
        if isinstance(binding, ast.ClassDef):
            return file, name
        if not isinstance(binding, Imported):
            return None
        if (source := self.source(binding)) is not None:
            return self.follow(*source, seen | {(file, name)})
        submodule = self.submodule(binding)
        return None if submodule is None else (submodule, None)

    def resolve(self, file: str, node: ast.expr) -> tuple[str, str | None] | None:
        """The same for an expression: a name, or an attribute of a module."""
        if isinstance(node, ast.Name):
            return self.follow(file, node.id)
        if isinstance(node, ast.Attribute) and (module := self.module(file, node.value)) is not None:
            return self.follow(module, node.attr)
        return None

    def module(self, file: str, node: ast.expr) -> str | None:
        """The file of the integration's module an expression names."""
        found = self.resolve(file, node)
        return found[0] if found is not None and found[1] is None else None


def all_names(trees: dict[str, ast.Module]) -> Names:
    return Names({path: file_bindings(path, tree, set(trees)) for path, tree in trees.items()})


def class_members(trees: dict[str, ast.Module], names: Names) -> dict[Ref, set[str]]:
    """Underscored members each of the integration's classes defines itself, with those of its own bases.

    Classes are keyed by file and name. Members are methods, class attributes and self./cls. stores,
    not those of nested classes. A class's bases count only when they are integration classes too: one in
    the same file, or one imported from another module of the integration; a Home Assistant base
    contributes nothing. Neither do classes that share a name in one file.
    """
    own: dict[Ref, set[str]] = {}
    bases: dict[Ref, list[ast.expr]] = {}
    repeated: set[Ref] = set()
    for path, tree in trees.items():
        for cls in (node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)):
            if (path, cls.name) in own:
                repeated.add((path, cls.name))
            defined = own.setdefault((path, cls.name), set())
            for item in block_statements(cls.body):
                if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                    defined.add(item.name)
                elif isinstance(item, ast.Assign | ast.AnnAssign):
                    targets = item.targets if isinstance(item, ast.Assign) else [item.target]
                    defined |= {target.id for target in targets if isinstance(target, ast.Name)}
            for node in in_class(cls):
                if (isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store)
                        and isinstance(node.value, ast.Name) and node.value.id in ("self", "cls")):
                    defined.add(node.attr)
            bases.setdefault((path, cls.name), []).extend(cls.bases)

    def members(cls: Ref, seen: frozenset[Ref] = frozenset()) -> set[str]:
        if cls in repeated:
            return set()
        found = {member for member in own.get(cls, set()) if private(member)}
        for base in bases.get(cls, []):
            match names.resolve(cls[0], base):
                case (str(file), str(name)) if (file, name) not in seen | {cls}:
                    found |= members((file, name), seen | {cls})
        return found

    return {cls: members(cls) for cls in own}


def block_statements(body: list[ast.stmt]) -> list[ast.stmt]:
    """A class or module body's statements, also those under if/try/with (such as `if TYPE_CHECKING:`)."""
    found: list[ast.stmt] = []
    for item in body:
        found.append(item)
        if isinstance(item, ast.If | ast.With):
            found += block_statements(item.body) + block_statements(getattr(item, "orelse", []))
        elif isinstance(item, ast.Try):
            found += block_statements(item.body + item.orelse + item.finalbody)
            for handler in item.handlers:
                found += block_statements(handler.body)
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
    """The integration's own hass.data keys: the names, by file, that are only ever bound to one."""

    constants: set[Ref]
    names: Names

    def own(self, path: str, key: ast.expr) -> bool:
        """Whether a key read in `path` is the integration's: its domain, or a string starting with it.

        Also a constant whose value is one, imported or as `module.NAME`, and Home Assistant's `HassKey`
        or `HassEntryKey`, imported by name, of one (`HassKey(f"{DOMAIN}_x")`). Nothing else keeps a key the integration's: no other call, and
        no format spec or conversion on what an f-string starts with.
        """
        match key:
            case ast.Name(id=name):
                return (path, name) in self.constants
            case ast.Attribute(value=value, attr=name):
                module = self.names.module(path, value)
                return module is not None and (module, name) in self.constants
            case ast.Constant(value=str(text)):
                return text.startswith(DOMAIN)
            case ast.JoinedStr(values=[ast.FormattedValue(value=value, conversion=-1, format_spec=None), *_]):
                return isinstance(value, ast.Name | ast.Attribute) and self.own(path, value)
            case ast.JoinedStr(values=[ast.Constant() as start, *_]):
                return self.own(path, start)
            case ast.Call(func=ast.Name(id=function) | ast.Subscript(value=ast.Name(id=function)),
                          args=[value], keywords=[]):
                bindings = self.names.bindings(path, function)
                return len(bindings) == 1 and bindings[0] in HASS_KEYS and self.own(path, value)
        return False

    def binds_own(self, path: str, binding: Binding) -> bool:
        if isinstance(binding, Imported):
            return self.names.source(binding) in self.constants
        return isinstance(binding, ast.expr) and self.own(path, binding)


def own_keys(names: Names) -> Keys:
    """The names whose every binding is one of the integration's own keys.

    A constant counts by its value, not its name (`RESTORE = "restore_state"` is Home Assistant's
    key). Names derived from others (`f"{DOMAIN}_x"`, imported ones) are added until nothing changes. One
    may build on its own earlier value (`KEY = f"{KEY}_x"`), but not on that alone.
    A name Python itself defines (`id`) never counts: before its first binding it is not ours.
    """
    candidates = {
        (path, name) for path, bound in names.files.items() for name in bound
        if not hasattr(builtins, name)
    }
    keys = Keys(set(), names)
    added = candidates
    while added:
        added = set()
        for path, name in candidates - keys.constants:
            bindings = names.bindings(path, name)
            itself = Keys(keys.constants | {(path, name)}, names)
            if (any(keys.binds_own(path, binding) for binding in bindings)
                    and all(itself.binds_own(path, binding) for binding in bindings)):
                added.add((path, name))
        keys.constants.update(added)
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
        elif (named := constant_getattr(node, ATTRIBUTE_FUNCTIONS)) is not None:
            receiver, name = named
            uses.append((receiver, name, node.lineno, owner.get(id(node))))
    return uses


def constant_getattr(node: ast.AST, functions: set[str]) -> tuple[ast.expr, str] | None:
    """(receiver, name) of a call such as getattr(x, "name") or getattr(x, "name", default)."""
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in functions
            and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant)
            and isinstance(node.args[1].value, str)):
        return node.args[0], node.args[1].value
    return None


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
    if (named := constant_getattr(node, {"getattr"})) is not None:
        receiver, name = named
        parent = dotted(receiver, bound)
        return None if parent is None else f"{parent}.{name}"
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
        allowed = name in ALLOWED and ALLOWED[name][1] in (None, file)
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
    names = all_names(trees)
    members, keys = class_members(trees, names), own_keys(names)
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
        if not any(used_name == name and file in (None, used_file) for used_name, used_file in used)
    )


def test_allowed_names_are_used() -> None:
    unused = unused_allowances(integration_sources())
    assert not unused, f"no longer used, remove from ALLOWED: {unused}"


def test_an_allowance_counts_only_in_its_file() -> None:
    sources = integration_sources()
    client = f"custom_components/{DOMAIN}/connector/xiaomi_cloud/client.py"
    sources[client] = sources[client].replace("._session", ".renamed_session")
    assert "_session" in unused_allowances(sources)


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
        "from homeassistant.util.hass_dict import HassKey\nKEY = HassKey('restore_state')\n"
        "def restored(hass):\n    return hass.data[KEY]\n",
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
        # a name bound to an integration class and then to a Home Assistant one is not the integration's
        {"local.py": "class Local:\n    _async_write_ha_state = None\n",
         "example.py": "from .local import Local as Parent\n"
                       "from homeassistant.helpers.restore_state import RestoreEntity as Parent\n"
                       "class Sensor(Parent):\n    def update(self):\n        self._async_write_ha_state()\n"},
        # a key counts only when it keeps the integration's prefix: not cut by a format spec, nor passed
        # through a call other than Home Assistant's HassKey
        "KEY = 'better_xiaomi_cloud_map_extractor_x'\ndef restored(hass):\n"
        "    return hass.data[f'{KEY:.0}restore_state']\n",
        "KEY = 'better_xiaomi_cloud_map_extractor_x'\ndef restored(hass):\n"
        "    return hass.data[KEY.replace(KEY, 'restore_state')]\n",
        "KEY = 'better_xiaomi_cloud_map_extractor_x'\ndef restored(hass):\n"
        "    return hass.data[other_key(KEY)]\n",
        "KEY = 'better_xiaomi_cloud_map_extractor_x'\ndef HassKey(key):\n    return 'restore_state'\n"
        "def restored(hass):\n    return hass.data[HassKey(KEY)]\n",
        # nor when its name can mean something else where it is read
        "KEY = 'better_xiaomi_cloud_map_extractor_x'\ndef restored(hass, KEY):\n    return hass.data[KEY]\n",
        "from homeassistant.helpers.restore_state import DATA_RESTORE_STATE as KEY\nKEY = f'{KEY}'\n"
        "def restored(hass):\n    return hass.data[KEY]\n",
        "KEY = 'better_xiaomi_cloud_map_extractor_x'\nfrom homeassistant.example import *\n"
        "def restored(hass):\n    return hass.data[KEY]\n",
        "KEY = 'better_xiaomi_cloud_map_extractor_x'\ndef change():\n    global KEY\n    KEY = 'restore_state'\n"
        "def restored(hass):\n    return hass.data[KEY]\n",
        # nor when it is only ever defined by itself
        "KEY = KEY\ndef restored(hass):\n    return hass.data[KEY]\n",
        # or is a builtin until the integration binds it
        "id = id\ndef restored(hass):\n    return hass.data[id]\n",
        "__file__ = __file__\nselected = hass.data[__file__]\n__file__ = 'better_xiaomi_cloud_map_extractor_x'\n",
        "id = id\nselected = hass.data[id]\nid = 'better_xiaomi_cloud_map_extractor_x'\n",
        # Python reads __X in a class as _Sensor__X, so a key named that way can be another one
        "__DATA = 'better_xiaomi_cloud_map_extractor_x'\n_Sensor__DATA = 'restore_state'\n"
        "class Sensor:\n    def restored(self, hass):\n        return hass.data[__DATA]\n",
        "_Sensor__DATA = 'better_xiaomi_cloud_map_extractor_x'\nclass Sensor:\n    def replace(self):\n        global __DATA\n"
        "        __DATA = 'restore_state'\ndef restored(hass):\n    return hass.data[_Sensor__DATA]\n",
        "from homeassistant.util.hass_dict import HassKey as __Key\n"
        "def _Sensor__Key(key):\n    return 'restore_state'\n"
        "class Sensor:\n    def restored(self, hass):\n        return hass.data[__Key('better_xiaomi_cloud_map_extractor_x')]\n",
        {"pkg/const.py": "KEY = 'better_xiaomi_cloud_map_extractor_x'\n", "pkg/other.py": "KEY = 'restore_state'\n",
         "pkg/sensor.py": "from . import const as __const\nfrom . import other as _Sensor__const\n"
                          "class Sensor:\n    def restored(self, hass):\n        return hass.data[__const.KEY]\n"},
        {"pkg/const.py": "KEY = 'better_xiaomi_cloud_map_extractor_x'\n", "pkg/other.py": "KEY = 'restore_state'\n",
         "pkg/hub.py": "from . import const as _Hub__const\nclass Hub:\n    global __const\n"
                       "    from . import other as __const\n",
         "pkg/sensor.py": "from .hub import _Hub__const as keys\ndef restored(hass):\n    return hass.data[keys.KEY]\n"},
        # nor is a base class named that way
        "from homeassistant.helpers.restore_state import RestoreEntity as _Outer__Base\n"
        "class __Base:\n    _async_write_ha_state = None\nclass Outer:\n    class Child(__Base):\n"
        "        def update(self):\n            self._async_write_ha_state()\n",
        # an f-string conversion changes how the key starts
        "KEY = 'better_xiaomi_cloud_map_extractor_x'\ndef restored(hass):\n    return hass.data[f'{KEY!r}']\n",
        # a submodule whose package also binds its name, before or after the import, can be either
        {"pkg/__init__.py": "from homeassistant.example import entity as base\n",
         "pkg/base.py": "class Base:\n    _async_write_ha_state = None\n",
         "pkg/child.py": "from . import base\nclass Child(base.Base):\n    def run(self):\n"
                         "        self._async_write_ha_state()\n"},
        {"pkg/__init__.py": "from homeassistant.example import entity as base\nfrom . import base as exported\n"
                            "class Child(exported.Base):\n    def run(self):\n        self._async_write_ha_state()\n",
         "pkg/base.py": "class Base:\n    _async_write_ha_state = None\n"},
        {"pkg/__init__.py": "from . import base as exported\nfrom . import decoy as base\n"
                            "class Child(exported.Base):\n    def run(self):\n        self._async_write_ha_state()\n",
         "pkg/base.py": "from homeassistant.helpers.restore_state import RestoreEntity as Base\n",
         "pkg/decoy.py": "class Base:\n    _async_write_ha_state = None\n"},
        # also when the package's name is read instead of the submodule imported
        {"__init__.py": "", "pkg/__init__.py": "from . import decoy as base\nfrom .base import OTHER\n",
         "pkg/decoy.py": "class Base:\n    _async_write_ha_state = None\n",
         "pkg/base.py": "from homeassistant.helpers.restore_state import RestoreEntity as Base\nOTHER = 1\n",
         "child.py": "from . import pkg\nclass Child(pkg.base.Base):\n    def run(self):\n"
                     "        self._async_write_ha_state()\n"},
        {"__init__.py": "", "pkg/__init__.py": "from . import decoy as const\n",
         "pkg/decoy.py": "KEY = 'better_xiaomi_cloud_map_extractor_x'\n",
         "pkg/const.py": "KEY = 'restore_state'\nOTHER = 1\n",
         "child.py": "from . import pkg\nfrom .pkg.const import OTHER\n"
                     "def restored(hass):\n    return hass.data[pkg.const.KEY]\n"},
        # classes of one name in a file do not own each other's members
        "from homeassistant.helpers.restore_state import RestoreEntity\nif OLD:\n    class Sensor:\n"
        "        _async_write_ha_state = None\nelse:\n    class Sensor(RestoreEntity):\n        def run(self):\n"
        "            self._async_write_ha_state()\n",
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
        "from typing import Final\nfrom homeassistant.util.hass_dict import HassKey\nDOMAIN: Final = 'better_xiaomi_cloud_map_extractor'\n"
        "DATA_X = HassKey(f'{DOMAIN}_x')\nKEY = DATA_X\n"
        "def cache(hass):\n    return hass.data[DOMAIN], hass.data.get(DATA_X), KEY in hass.data, hass.data[f'{DOMAIN}_y']\n",
        {"custom_components/better_xiaomi_cloud_map_extractor/const.py":
             "DOMAIN = 'better_xiaomi_cloud_map_extractor'\n",
         "custom_components/better_xiaomi_cloud_map_extractor/issues.py":
             "from homeassistant.util.hass_dict import HassKey\nfrom .const import DOMAIN\nDATA_FAILURES = HassKey(f'{DOMAIN}_failures')\n",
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
        # a base reached through a module another module re-exports
        {"pkg/base.py": "class Base:\n    def __init__(self):\n        self._lock = None\n",
         "pkg/api.py": "from . import base\n",
         "pkg/child.py": "from .api import base\nclass Child(base.Base):\n    def run(self):\n        return self._lock\n"},
        {"pkg/__init__.py": "from . import base\nfrom . import base as exported\n",
         "pkg/base.py": "class Base:\n    def __init__(self):\n        self._lock = None\n",
         "pkg/child.py": "from . import exported\nclass Child(exported.Base):\n    def run(self):\n"
                         "        return self._lock\n"},
        "from homeassistant.util.hass_dict import HassEntryKey\nKEY = HassEntryKey('better_xiaomi_cloud_map_extractor')\n"
        "def cache(hass):\n    return hass.data[KEY]\n",
        "from homeassistant.util.hass_dict import HassKey\nKEY = HassKey[dict]('better_xiaomi_cloud_map_extractor')\n"
        "def cache(hass):\n    return hass.data[KEY]\n",
        # a constant extended from its own earlier value
        "KEY = 'better_xiaomi_cloud_map_extractor_a'\nKEY = f'{KEY}_x'\ndef cache(hass):\n    return hass.data[KEY]\n",
        "_DATA = 'better_xiaomi_cloud_map_extractor_x'\ndef restored(hass):\n    return hass.data[_DATA]\n",
        # what follows the start of a key doesn't matter
        "DOMAIN = 'better_xiaomi_cloud_map_extractor'\nclass Sensor:\n    def cached(self, hass):\n"
        "        return hass.data[f'{DOMAIN}_{type(self).__name__}']\n",
    ],
)
def test_public_api_and_own_names_pass(source: str | dict[str, str]) -> None:
    assert scan(source if isinstance(source, dict) else {"example.py": source}) == []
