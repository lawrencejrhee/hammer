"""
The files that the code of a project's hooks names, worked out from its source without running it.
"""
import ast
import bisect
import glob
import itertools
import os
import re
from collections import abc, defaultdict
from functools import partial
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Dict, Iterable, List, Mapping, NamedTuple, Optional, Sequence, Set, Tuple

from hammer.vlsi.fingerprints import (COPYING_PROGRAMS, DIR_WALK_CAP, NOT_WRITING, OUTPUT_OPTION, REPORT_OPTION,
                                      UNKNOWN_PART, NameLookup, skip_name)

_MOST_VALUES = 1000
_MOST_CHARACTERS = 1_000_000
_MOST_WORK = 40_000
_CHARACTERS_PER_STEP = 100
_LONGEST_NAME = 1000
_DEEPEST = 60

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
_LOOPS = (ast.For, ast.AsyncFor)
_BRANCHING = (*_LOOPS, ast.If, ast.While, ast.Try)
_NAMING = (ast.Constant, ast.JoinedStr, ast.BinOp, ast.Call, ast.Subscript)

_PATHS = ("Path", "PurePath", "PosixPath")
_LISTS = ("sorted", "list", "tuple", "set", "reversed", "dict")
_LISTING = ("glob", "iglob", "rglob", "listdir", "scandir", "iterdir", "walk", "copytree")
_MESSAGES = ("print", "debug", "info", "warning", "error", "critical")
_COPYING = ("copy", "copy2", "copyfile", "copytree", "move", "rename", "replace", "link", "symlink",
            "write_contents_to_path")
_REPLACING = ("move", "rename", "replace", "link", "symlink", "unlink", "remove")
_STARTING = ("run", "call", "check_call", "check_output", "Popen", "run_executable", "submit")
_ASKING = ("exists", "lexists", "isfile", "is_file")
_READING = ("open", "read", "load", "parse", "getline", "input", "genfromtxt", "fromfile")
_FILE_RE = re.compile(r"/|\.[a-zA-Z]\w*$")
_MODE_RE = re.compile(r"[wax][bt+]*|[wax]:\w*")
_OUTPUT_OPTION_RE, _REPORT_OPTION_RE = re.compile(OUTPUT_OPTION), re.compile(REPORT_OPTION)
_TAR_CREATES_RE = re.compile(r"tar -?c|.* (?:-c|--create\b)")
_TAR_FILE_RE = re.compile(r"-?\w*f|--file")
_PERCENT_RE = re.compile(r"%[-+ #0-9.]*([a-zA-Z%])")
_FIELD_RE = re.compile(r"\{\{|\}\}|\{([^{}:!]*)(?:!\w)?(?::([^{}]*))?\}")
_KNOWN_START_RE = re.compile(r"[^\0]*/[^/\0]*\w[^/\0]*\0")

Branches = Tuple[Any, ...]


def _dirname(path: str) -> str:
    return os.path.dirname(path) or (UNKNOWN_PART if UNKNOWN_PART in path else "")


_ABSOLUTE = ("abspath", "absolute", "realpath", "resolve")
_PATH_STEPS: Dict[str, Callable[[str], str]] = {
    "normpath": str, "expanduser": os.path.expanduser, "expandvars": os.path.expandvars, "dirname": _dirname,
    "parent": _dirname, "basename": os.path.basename, "name": os.path.basename, "stem": lambda path: Path(path).stem,
    "str": str, "fspath": str, "as_posix": str}
_TEXT_STEPS: Dict[str, Callable[..., str]] = {
    "replace": str.replace, "strip": str.strip, "lstrip": str.lstrip, "rstrip": str.rstrip, "lower": str.lower,
    "upper": str.upper, "with_name": lambda path, name: os.path.join(_dirname(path), name),
    "with_suffix": lambda path, suffix: os.path.splitext(path)[0] + suffix,
    "zfill": lambda text, width: text.zfill(int(width))}


def _at(node: ast.AST, place: ast.AST) -> ast.AST:
    return ast.copy_location(node, place)


def _known(value: Any) -> Any:
    """A string, path or number as a string, a list or dict as it is and a set as a list in one fixed order;
    UNKNOWN_PART for anything else."""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, (set, frozenset)):
        return sorted(value, key=str)
    if isinstance(value, (int, float, os.PathLike)) and not isinstance(value, bool):
        return str(value)
    return dict(value) if isinstance(value, abc.Mapping) else UNKNOWN_PART


def _text(value: Any) -> str:
    return value if isinstance(value, str) else UNKNOWN_PART


class _Environment(Dict[str, str]):
    """The environment variables, which count as no work as there are others in each terminal."""


def _strings(value: Any) -> List[str]:
    if isinstance(value, (list, dict)) and not isinstance(value, _Environment):
        return [text for v in (value.values() if isinstance(value, dict) else value) for text in _strings(v)]
    return [value] if isinstance(value, str) else []


def _size(value: Any) -> int:
    return 20 + len(value) if isinstance(value, str) else 20 + sum(map(_size, _strings(value)))


def _steps(values: Iterable[Any]) -> int:
    """How much work these values are."""
    return 1 + sum(map(_size, values)) // _CHARACTERS_PER_STEP


def _join(*parts: Any) -> str:
    return os.path.join(*(_text(text) for part in parts for text in (part if isinstance(part, list) else [part])))


def _concat(*parts: Any) -> str:
    return "".join(map(_text, parts))


def _formatted(value: Any, spec: str) -> Any:
    """value as a format such as 02d shows it."""
    if not spec or not isinstance(value, str) or UNKNOWN_PART in value + spec:
        return value if not spec else UNKNOWN_PART
    whole = spec[-1] in "bcdoxX" or spec[-1].isdigit() and value.lstrip("-").isdigit()
    try:
        return format(int(value) if whole else float(value) if spec[-1] in "eEfFgG%" else value, spec)
    except ValueError:
        return UNKNOWN_PART


def _percent(template: Any, given: Any) -> str:
    values = iter(given if isinstance(given, list) else [given])

    def field(match: "re.Match[str]") -> str:
        if match.group(1) == "%":
            return "%"
        spec, kind = match.group()[1:-1], "d" if match.group(1) in "iu" else match.group(1)
        value = _text(next(values, None))
        return _formatted(value, spec + kind) if spec and kind in "dxXeEfFgG" else value
    return _PERCENT_RE.sub(field, _text(template))


def _last_name(node: Optional[ast.AST]) -> str:
    return getattr(node, "attr", getattr(node, "id", ""))


def _name_of(function: ast.AST) -> str:
    return getattr(function, "name", "")


def _base(call: ast.Call) -> Optional[ast.expr]:
    return call.func.value if isinstance(call.func, ast.Attribute) else None


class _Set(NamedTuple):
    """One place that sets a name: where it ends, the branches around it, what it gives and the expression for that."""
    end: Tuple[int, int]
    branches: Branches
    values: Callable[[], List[Any]]
    node: Optional[ast.AST]


class _Scope:
    """The names that a function sets, or a module with the fields of its classes."""

    def __init__(self, module: Any, parent: Optional["_Scope"] = None) -> None:
        self.module, self.parent = module, parent
        self.names: Dict[str, List[_Set]] = {}

    def top(self) -> "_Scope":
        return self if self.parent is None else self.parent.top()

    def owner(self, name: str) -> "_Scope":
        return self if name in self.names or self.parent is None else self.parent.owner(name)

    def is_argument(self, name: str) -> bool:
        return self.names[name][0].end == (0, 0)

    def live(self, name: str) -> Any:
        """What a name of the loaded module holds."""
        value = vars(self.module.live or object).get(name)
        return _known(self.module.path if value is None and name == "__file__" else value)


class HookCode:
    """
    The strings that the code of some modules makes from constants, settings, environment variables and paths, with its
    variables, its loops over lists and the arguments of its own functions. A part that only the run knows is
    UNKNOWN_PART. attributes are the values of what a hook asks its tool for, such as run_dir.
    """

    def __init__(self, code: Iterable[Tuple[Any, Iterable[ast.AST]]], lookup: NameLookup,
                 attributes: Mapping[str, List[str]]) -> None:
        self._lookup, self._attributes, code = lookup, attributes, list(code)
        self._here = lookup.folders[0] if lookup.folders else ""
        self._where: Dict[ast.AST, Tuple[_Scope, Branches]] = {}
        self._calls: Dict[str, List[ast.Call]] = {}
        self._functions: Dict[str, List[Any]] = {}
        # The names by which functions are called that have no name of their own, or another one.
        self._called: Dict[ast.AST, str] = {
            function: node.name for module, _ in code if module.tree is not None for node in module.tree.body
            if isinstance(node, ast.ClassDef) for function in node.body if _name_of(function) == "__init__"}
        self._changes: List[Tuple[_Scope, Branches, ast.Name, ast.AST, ast.BinOp]] = []
        self._ends: Dict[int, List[Tuple[int, int]]] = {}
        self._worked_out: Dict[Any, ast.Call] = {}
        self._listed: Set[str] = set()
        self._from_settings: Set[str] = set()
        self._tops: List[_Scope] = []
        self._memo: Dict[Tuple[ast.AST, bool], List[Any]] = {}
        self._open: Set[ast.AST] = set()
        self._left = _MOST_WORK
        self._results: Dict[Any, List[Any]] = {}
        self._globbed: Dict[str, List[str]] = {}
        for module, nodes in code:
            top = _Scope(module)
            self._tops.append(top)
            todo: List[Tuple[ast.AST, _Scope, Branches]] = [(node, top, ()) for node in nodes]
            while todo:
                todo += self._enter(*todo.pop())
        for scope, branches, name, at, changed in self._changes:
            owner = scope.owner(name.id)
            if name.id in owner.names and not owner.is_argument(name.id):
                self._bind(owner, branches, name, at, partial(self._changed, changed), changed)

    def _enter(self, node: ast.AST, scope: _Scope, branches: Branches) -> List[Tuple[ast.AST, _Scope, Branches]]:
        """Note where a node stands and what it sets, and give its children with their places."""
        self._where[node] = (scope, branches)
        if isinstance(node, ast.Call):
            self._calls.setdefault(_last_name(node.func), []).append(node)
            name = _base(node)
            if isinstance(name, ast.Name) and _last_name(node.func) in ("append", "extend") and node.args:
                more = node.args[0] if _last_name(node.func) == "extend" else ast.List(node.args[:1])
                self._changes.append((scope, branches, name, node, ast.BinOp(name, ast.Add(), more)))
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                self._bind(scope, branches, target, node.value, partial(self.values, node.value), node.value)
                if isinstance(node.value, ast.Lambda):
                    self._functions.setdefault(_last_name(target), []).append(node.value)
                    self._called[node.value] = _last_name(target)
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            changed = ast.BinOp(node.target, node.op, node.value)
            self._changes.append((scope, branches, node.target, node, changed))
        elif isinstance(node, (*_LOOPS, ast.comprehension)):
            self._bind(scope, branches, node.target, node.target, partial(self._items, node.iter))
        elif isinstance(node, _FUNCTIONS):
            scope = _Scope(scope.module, scope)
            if not isinstance(node, ast.Lambda):
                for name in {node.name, self._called.get(node, node.name)}:
                    self._functions.setdefault(name, []).append(node)
            names = [a.arg for a in [*node.args.posonlyargs, *node.args.args]]
            for name in [*names, *(a.arg for a in node.args.kwonlyargs)]:
                scope.names[name] = [_Set((0, 0), (), partial(self._argument, node, names, name), None)]
            if node.args.vararg is not None:
                scope.names[node.args.vararg.arg] = [_Set((0, 0), (), partial(self._rest, node, names), None)]
        children = []
        for field, value in ast.iter_fields(node):
            inside = isinstance(node, _BRANCHING) and field in ("body", "orelse", "handlers")
            for child in value if isinstance(value, list) else [value]:
                if isinstance(child, ast.AST):
                    children.append((child, scope, (*branches, (node, field)) if inside else branches))
        return children

    def _bind(self, scope: _Scope, branches: Branches, target: ast.AST, at: Any, values: Callable[[], List[Any]],
              node: Optional[ast.AST] = None) -> None:
        if isinstance(target, (ast.Tuple, ast.List)):
            for i, part in enumerate(target.elts):
                self._bind(scope, branches, part, at, partial(self._part, values, i))
        elif isinstance(target, (ast.Name, ast.Attribute)):
            names = scope.names if isinstance(target, ast.Name) else scope.top().names
            place = _Set((at.end_lineno, at.end_col_offset), branches, values, node)
            names.setdefault(_last_name(target), []).append(place)

    @staticmethod
    def _part(values: Callable[[], List[Any]], i: int) -> List[Any]:
        return [_known(value[i]) if isinstance(value, list) and i < len(value) else UNKNOWN_PART for value in values()]

    def _items(self, node: ast.AST) -> List[Any]:
        return [_known(item) for value in self.values(node) if isinstance(value, (list, dict)) for item in value]

    def _callers(self, function: Any) -> List[ast.Call]:
        """The code's calls of a function, or the one that is being worked out."""
        if function in self._worked_out:
            return [self._worked_out[function]]
        calls = self._calls.get(self._called.get(function, _name_of(function)), [])
        return [call for call in calls if function in self._named(call)]

    def _has_self(self, function: Any, names: List[str], call: ast.Call) -> bool:
        """Whether the first argument of a function is not among those that a call hands to it."""
        return names[:1] in (["self"], ["cls"]) and (_base(call) is not None or _name_of(function) == "__init__")

    def _argument(self, function: Any, names: List[str], name: str) -> List[Any]:
        """What the _callers of a function hand to one of its arguments."""
        defaults = dict(zip(reversed(names), reversed(function.args.defaults)))
        defaults.update(zip((a.arg for a in function.args.kwonlyargs), function.args.kw_defaults))
        found = []
        for call in self._callers(function):
            given = dict(zip(names[self._has_self(function, names, call):], call.args))
            found += self.values({k.arg: k.value for k in call.keywords}.get(name, given.get(name, defaults.get(name))))
        return found or self.values(defaults.get(name))

    def _rest(self, function: Any, names: List[str]) -> List[Any]:
        """The lists that the _callers of a function hand to its *arguments."""
        found = []
        for call in self._callers(function):
            skip = len(names) - self._has_self(function, names, call)
            found += self.values(_at(ast.List(call.args[skip:]), call)) if call.args[skip:] else []
        return found

    def _sets(self, node: ast.Name) -> List[_Set]:
        """The places that may have set a variable last before this use of it."""
        scope, branches = self._where[node]
        places = scope.owner(node.id).names.get(node.id, [])
        if id(places) not in self._ends:
            places.sort(key=lambda p: p.end)
            self._ends[id(places)] = [p.end for p in places]
        before = []
        for i in reversed(range(bisect.bisect_right(self._ends[id(places)], (node.lineno, node.col_offset)))):
            before.append(places[i])
            if branches[:len(places[i].branches)] == places[i].branches:
                break
        return before or places

    def values(self, node: Optional[ast.AST]) -> List[Any]:
        """What an expression may be: strings, and lists and dicts of them. Nothing but a constant is known any more
        once the work for it is too much."""
        if node is None or node in self._open or len(self._open) > _DEEPEST:
            return [UNKNOWN_PART]
        if (node, True) not in self._memo:
            if self._left <= 0 and not isinstance(node, ast.Constant):
                return self._memo.get((node, False), [UNKNOWN_PART])
            self._open.add(node)
            try:
                found = self._values(node) or [UNKNOWN_PART]
            except Exception:
                found = [UNKNOWN_PART]
            finally:
                self._open.discard(node)
            self._left -= _steps(found)
            once = {value if isinstance(value, str) else repr(value): value for value in found[1:] and found}
            found = (list(once.values()) or found)[:_MOST_VALUES]
            # The share of another module may be enough to know more than what is known when this one ends.
            self._memo[node, self._left > 0 or isinstance(node, ast.Constant)] = found
            return found
        return self._memo[node, True]

    def _put(self, parts: Iterable[List[Any]], make: Callable[..., Any]) -> List[Any]:
        """make of each combination of the values that the parts may have, as far as the work for it goes."""
        parts = list(parts)
        found, most = [], min(_MOST_CHARACTERS, _CHARACTERS_PER_STEP * max(self._left, 10))
        left = most
        for values in itertools.islice(itertools.product(*parts), _MOST_VALUES):
            found.append(make(*values))
            left -= _size(found[-1])
            if left < 0:
                self._left -= (most - left) // _CHARACTERS_PER_STEP
                return found[:-1]
        return found

    def _values(self, node: ast.AST) -> List[Any]:
        if isinstance(node, ast.Constant):
            return [_known(node.value)]
        if _last_name(node) == "environ":
            return [_Environment(os.environ)]
        if isinstance(node, ast.Name):
            return self._name(node)
        if isinstance(node, ast.FormattedValue):
            spec = "".join(map(_text, self.values(node.format_spec))) if node.format_spec is not None else ""
            return [_formatted(value, spec) for value in self.values(node.value)]
        if isinstance(node, ast.JoinedStr):
            return self._put(map(self.values, node.values), _concat)
        if isinstance(node, ast.Starred):
            return self.values(node.value)
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return self._put(map(self.values, node.elts), lambda *parts: [
                item for x, part in zip(node.elts, parts)
                for item in (part if isinstance(x, ast.Starred) and isinstance(part, list) else [part])])
        if isinstance(node, ast.Dict):
            size = len(node.keys)
            return self._put(map(self.values, [*node.keys, *node.values]),
                             lambda *parts: dict(zip(map(_text, parts[:size]), parts[size:])))
        if isinstance(node, (ast.IfExp, ast.BoolOp)):
            choices = node.values if isinstance(node, ast.BoolOp) else [node.body, node.orelse]
            return [value for choice in choices for value in self.values(choice)]
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return ["-" + _text(value) for value in self.values(node.operand)]
        if isinstance(node, ast.BinOp):
            return self._operation(node)
        if isinstance(node, ast.Attribute):
            return self._attribute(node)
        if isinstance(node, ast.Subscript):
            return self._item(node)
        if not isinstance(node, ast.Call) or _last_name(node.func) in ("items", "values") and \
                _last_name(_base(node)) == "environ":
            return []
        return self._call(node, _last_name(node.func), _base(node))

    def _absolute(self, path: str) -> str:
        return path if path.startswith(UNKNOWN_PART) else os.path.normpath(os.path.join(self._here, path))

    def _name(self, node: ast.Name) -> List[Any]:
        scope = self._where[node][0].owner(node.id)
        live = scope.live(node.id) if scope.parent is None else UNKNOWN_PART
        places = self._sets(node)
        # The loaded module holds what a loop or a later line of it gave a name last.
        if live != UNKNOWN_PART and (self._where[node][0] is not scope or not places or
                                     places[0] is scope.names[node.id][-1] and all(p.node is not None for p in places)):
            return [live]
        return [value for place in places for value in place.values()] + ([live] if live != UNKNOWN_PART else [])

    def _operation(self, node: ast.BinOp) -> List[Any]:
        if isinstance(node.op, (ast.Div, ast.Mod)):
            return self._put([self.values(node.left), self.values(node.right)],
                             _join if isinstance(node.op, ast.Div) else _percent)
        parts: List[ast.AST] = [node]
        while isinstance(parts[0], ast.BinOp) and isinstance(parts[0].op, ast.Add):
            parts[:1] = [parts[0].left, parts[0].right]
        lists = [value for part in parts for value in self.values(part) if isinstance(value, list)] if parts[1:] else []
        if lists:
            return [list(itertools.islice(itertools.chain(*lists), _MOST_VALUES))]
        return self._put(map(self.values, parts), _concat) if parts[1:] else []

    def _changed(self, node: ast.BinOp) -> List[Any]:
        """What a variable holds after +=, append or extend: one list of all its items, or the end of a long text."""
        return [value[-_LONGEST_NAME:] if isinstance(value, str) else value for value in self._operation(node)]

    def _attribute(self, node: ast.Attribute) -> List[Any]:
        if node.attr in self._attributes:
            return self._attributes[node.attr]
        if node.attr in ("parent", "name", "stem") and self.values(node.value) != [UNKNOWN_PART]:
            return [_PATH_STEPS[node.attr](_text(value)) for value in self.values(node.value)]
        if node.attr == "parents":
            return [list(map(str, Path(_text(value)).parents)) for value in self.values(node.value)]
        top = self._where[node][0].top()
        owner = vars(top.module.live or object).get(_last_name(node.value))
        if isinstance(owner, (ModuleType, type)) and node.attr in vars(owner):
            return [_known(vars(owner)[node.attr])]
        tops = self._tops if _last_name(node.value) in ("self", "cls") else [top]
        return [value for top in tops for place in top.names.get(node.attr, []) for value in place.values()]

    def _item(self, node: ast.Subscript) -> List[Any]:
        return [_known(holder.get(_text(key)) if isinstance(holder, dict) else holder[int(_text(key))])
                for holder in self.values(node.value) if isinstance(holder, (dict, list))
                for key in self.values(node.slice)]

    def _call(self, node: ast.Call, name: str, base: Optional[ast.AST]) -> List[Any]:
        arguments = [self.values(a) for a in node.args]
        if name == "join" and isinstance(base, ast.Constant):
            return [str(base.value).join(map(_text, value)) for value in arguments[0] if isinstance(value, list)]
        if name == "join" or name in _PATHS:
            return self._put(arguments, _join) if arguments else ["."]
        if name == "joinpath":
            return self._put([self.values(base), *arguments], _join)
        if name in ("getcwd", "cwd"):
            return [self._here]
        if name in _ABSOLUTE:
            paths = [self._absolute(_text(value)) for value in (arguments[0] if arguments else self.values(base))]
            real = name in ("realpath", "resolve")
            return [os.path.realpath(p) if real and UNKNOWN_PART not in p else p for p in paths]
        if name in _PATH_STEPS:
            return [_PATH_STEPS[name](_text(value)) for value in (arguments[0] if arguments else self.values(base))]
        if name in _TEXT_STEPS and base is not None:
            return self._put([self.values(base), *arguments], lambda *parts: _TEXT_STEPS[name](*map(_text, parts)))
        if name in ("get_setting", "getenv", "get", "pop", "setdefault") and arguments:
            return self._looked_up(name, base, *arguments[:2])
        if name == "copy" and not arguments:
            return self.values(base)
        if name == "format":
            fields = [str(i) for i in range(len(arguments))] + [str(k.arg) for k in node.keywords]
            given = arguments + [self.values(k.value) for k in node.keywords]
            return self._put([self.values(base), *given], partial(self._format, fields))
        if name in _LISTING:
            return self._list(name, base, arguments)
        if name in ("split", "rsplit") and len(node.args) < 2:
            by = _text(arguments[0][0]) if arguments else None
            return [_text(value).split(by) for value in self.values(base)] if by != UNKNOWN_PART else []
        if name in ("items", "values") and not arguments:
            return [[_known(item) for item in getattr(value, name)()] for value in self.values(base)
                    if isinstance(value, dict)]
        if name == "enumerate":
            return [[[str(i), item] for i, item in enumerate(value)] for value in arguments[0]]
        if name == "zip":
            return self._put(arguments, lambda *lists: list(map(list, zip(*lists))))
        if name == "range":
            return self._put(arguments, lambda *n: list(map(str, itertools.islice(range(*map(int, n)), _MOST_VALUES))))
        if name in ("sorted", "reversed") and arguments and not node.keywords:
            order = partial(sorted, key=str) if name == "sorted" else lambda value: value[::-1]
            return [order(value) if isinstance(value, list) else value for value in arguments[0]]
        return arguments[0] if name in _LISTS and arguments else self._result(node)

    def _named(self, call: ast.Call) -> List[Any]:
        """The code's own functions that a call may mean: those of its module, else those of the others."""
        functions = self._functions.get(_last_name(call.func), [])
        module = self._where[call][0].module
        return [f for f in functions if self._where[f][0].module is module] or functions

    def _result(self, call: ast.Call) -> List[Any]:
        """What the code's own function gives back to a call."""
        found: List[Any] = []
        for function in self._named(call) if len(self._worked_out) < 4 and self._left > 0 else []:
            if function not in self._worked_out:
                given = [self.values(a) for a in call.args] + [[k.arg, self.values(k.value)] for k in call.keywords]
                self._left -= _steps(given)
                same = (function, len(self._worked_out), repr(given))
                # What a function inside another one gives depends on the arguments of that one as well.
                if same in self._results and self._where[function][0].parent is None:
                    found += self._results[same]
                    continue
                returns = [function.body]
                if not isinstance(function, ast.Lambda):
                    own = self._where[function.body[0]][0]
                    returns = [x.value for x in ast.walk(function)
                               if isinstance(x, ast.Return) and self._where[x][0] is own]
                memo, self._memo, self._worked_out[function] = self._memo, {}, call
                result = [value for x in returns for value in self.values(x)]
                if self._left > 0:
                    self._results[same] = result
                found += result
                self._memo = memo
                del self._worked_out[function]
        return found

    @staticmethod
    def _format(fields: List[str], template: Any, *given: Any) -> str:
        values, count = dict(zip(fields, given)), itertools.count()

        def field(match: "re.Match[str]") -> str:
            if match.group(1) is None:
                return match.group()[0]
            return _text(_formatted(values.get(match.group(1) or str(next(count))), match.group(2) or ""))
        return _FIELD_RE.sub(field, _text(template))

    def _looked_up(self, name: str, base: Optional[ast.AST], keys: List[Any], default: Sequence[Any] = ()) -> List[Any]:
        holders = [dict(os.environ)] if name == "getenv" else self.values(base)
        if name == "get_setting":
            holders = [self._lookup.settings]
            self._from_settings.update(text for key in keys for text in _strings(holders[0].get(_text(key))))
        return [value for holder in holders if isinstance(holder, Mapping) for key in keys
                for value in ([_known(holder[_text(key)])] if _text(key) in holder else default)]

    def _of_module(self, base: Optional[ast.AST]) -> bool:
        """Whether a call of this base, such as shutil or os.path, or of none calls a module's function."""
        while isinstance(base, ast.Attribute):
            base = base.value
        return base is None or isinstance(base, ast.Name) and not self._sets(base) \
            and self.values(base) == [UNKNOWN_PART]

    def _list(self, name: str, base: Optional[ast.AST], arguments: List[List[Any]]) -> List[Any]:
        """The files that the code lists in a folder, a whole tree of them only below the folder where the command is
        typed. Those in the build folder come from the stages, and each run writes a log."""
        by_module = self._of_module(base) and arguments
        if name in ("glob", "iglob", "rglob"):
            rest = [] if by_module else [["**" if name == "rglob" else ""], *arguments]
        else:
            rest = [["**"], ["*"]] if name in ("walk", "copytree") else [["*"]]
        given = arguments[0] if by_module else self.values(base)
        found = []
        tops = [glob.escape(_text(value)) for value in given] if rest else given
        for pattern in self._put([[self._here], tops, *rest], _join):
            if pattern not in self._globbed:
                names, top = [], os.path.join(re.split(r"[*?[]", pattern)[0], "")
                if not (UNKNOWN_PART in pattern or self._lookup.is_built(top)
                        or "**" in pattern and not (os.path.realpath(top) + os.sep).startswith(self._here + os.sep)):
                    names = sorted(itertools.islice(glob.iglob(pattern, recursive=True), DIR_WALK_CAP))
                files = [f for f in names
                         if os.path.isfile(f) and not skip_name(os.path.basename(f)) and not f.endswith(".log")]
                self._listed.update(os.path.normpath(f) for f in files if not self._lookup.is_built(f))
                self._globbed[pattern] = files
            files = self._globbed[pattern]
            found.append([os.path.basename(f) for f in files] if name == "listdir" else files)
        return found

    def _program(self, node: ast.AST) -> str:
        """The name of the program that a command, given as a list of words, starts."""
        return os.path.basename(_text(self.values(node.elts[0])[0])) if isinstance(node, ast.List) and node.elts else ""

    def _targets(self, node: ast.AST) -> Sequence[ast.AST]:
        """The expressions for the files that a call or a command, given as a list of words, writes or removes."""
        if isinstance(node, ast.List) and node.elts:
            words = [_text(self.values(word)[0]) for word in node.elts]
            program, files = self._program(node), [i for i, word in enumerate(words) if i and word[:1] != "-"]
            if program in ("tee", "touch", "rm"):
                return [node.elts[i] for i in files]
            tar = program == "tar" and _TAR_CREATES_RE.match(" ".join(["tar", *words[1:]]))
            option_re = _TAR_FILE_RE if tar else _OUTPUT_OPTION_RE
            reports = {i for i, word in enumerate(words[1:], 1)
                       if _REPORT_OPTION_RE.fullmatch(words[i - 1]) and self._lookup.is_report(word)}
            outputs = [node.elts[i + 1] for i, word in enumerate(words[:-1]) if program not in NOT_WRITING
                       and (i == 1 or word[:1] == "-") and (option_re.fullmatch(word) or i + 1 in reports)]
            copies = program in COPYING_PROGRAMS and "-t" not in words and len(files) > 1
            return outputs + ([node.elts[files[-1]]] if copies else [])
        if isinstance(node, ast.Assign) and _last_name(getattr(node.value, "func", None)) in ("mkstemp", "mktemp"):
            return [part for target in node.targets for part in getattr(target, "elts", [target])]
        if not isinstance(node, ast.Call) or self._named(node):
            return []
        name, base, given = _last_name(node.func), _base(node), {k.arg: k.value for k in node.keywords}
        module = self._of_module(base)
        first = node.args[:1] if module or base is None else [base]
        if name in ("open", "ZipFile"):
            modes = [given["mode"]] if "mode" in given else node.args[1:2] if module else node.args[:1]
            return first if modes and all(_MODE_RE.fullmatch(_text(m)) for m in self.values(modes[0])) else []
        if name in _COPYING and (module or name != "replace" or len(node.args) == 1):
            return node.args[1:2] or [given[k] for k in ("dst", "path") if k in given] or ([] if module else node.args)
        if name in ("write_text", "write_bytes", "touch", "unlink") or name in ("remove", "rmtree") and module:
            return first
        if name == "basicConfig":
            return [given["filename"]] if "filename" in given else []
        if name == "write" and isinstance(base, ast.Name):
            made = [_last_name(getattr(place.node, "func", None)).lower() for place in self._sets(base)]
            return [a for a in node.args[:1] if made and all(x and not x.endswith(("open", "file", "io")) for x in made)
                    and not any(re.search(r"\s", _text(value)) for value in self.values(a))]
        if name.startswith(("to_", "save", "write_", "export")) or name.endswith("FileHandler"):
            files = [a for a in [*node.args, *given.values()] if any(map(_FILE_RE.search, map(_text, self.values(a))))]
            return files if len(files) == 1 else []
        return []

    def _handed_on(self, call: ast.Call) -> List[ast.AST]:
        """The words of a list that a call starts a program with, except the program's name and what it writes."""
        command = call.args[0] if call.args else None
        places = self._sets(command) if isinstance(command, ast.Name) else []
        lists = [node for node in [command, *(place.node for place in places)] if isinstance(node, ast.List)]
        lists += [ast.List([ast.Constant(_text(word)) for word in value]) for value in self.values(command)
                  if isinstance(value, list)]
        return [word for words in lists for word in words.elts[1:] if word not in self._targets(words)]

    def _fills_gap(self, node: ast.AST) -> bool:
        """Whether the code gets here only when it does not find a file, such as one that it gives a default."""
        for branch, field in self._where[node][1]:
            test = branch.test if isinstance(branch, ast.If) else None
            missing = isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not)
            asked = getattr(test.operand if missing else test, "func", None)
            if _last_name(asked) in _ASKING and field == ("body" if missing else "orelse"):
                return True
        return False

    def _parts(self, node: ast.AST) -> Sequence[ast.AST]:
        """The expressions that are only a part of the string which a node makes, or of a message."""
        if isinstance(node, ast.JoinedStr):
            return [v.value if isinstance(v, ast.FormattedValue) else v for v in node.values]
        if isinstance(node, ast.BinOp):
            return [node.left, *(node.right.elts if isinstance(node.right, ast.Tuple) else [node.right])]
        if isinstance(node, ast.Call):
            name, base = _last_name(node.func), _base(node)
            if name in ("join", "joinpath", "format", *_PATHS, *_ABSOLUTE, *_PATH_STEPS):
                return [*([base] if base is not None else []), *node.args, *(k.value for k in node.keywords)]
            return node.args if name in _MESSAGES and "file" not in [k.arg for k in node.keywords] else []
        if isinstance(node, ast.Assert):
            return [node.msg] if node.msg is not None else []
        return node.exc.args if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call) else []

    def _work_out(self, nodes: Iterable[ast.AST], left: int) -> int:
        """Work out those of the expressions that take little work, and give the steps that are left."""
        for node in nodes:
            given = self._left = min(left, _MOST_WORK // 200)
            self.values(node)
            left -= given - self._left
        return left

    def _imported(self, names: ast.AST) -> Set[str]:
        """The files of the project's modules that the code imports by a name which it works out."""
        from hammer.vlsi import code_fingerprints
        found = {code_fingerprints._resolve_import(_text(name))[0] for name in self.values(names)}
        return {path for path in found if path and code_fingerprints._analyzable(path, False, False)}

    def _paths(self, node: ast.AST, folders: Sequence[str] = ()) -> List[str]:
        return [self._absolute(os.path.join(folder, value)) for value in map(_text, self.values(node))
                if UNKNOWN_PART not in value for folder in folders or [""]]

    def _names_like(self, path: str) -> Optional["re.Pattern[str]"]:
        """What matches the files of which the code writes another one in each run, such as timing_<time>.rpt."""
        if not _KNOWN_START_RE.match(path) and (path[:1] != "/" or not self._lookup.is_report(path)):
            return None
        folder, name = os.path.split(path.partition(UNKNOWN_PART)[0])
        parts = [os.path.join(os.path.realpath(folder), name), *path.split(UNKNOWN_PART)[1:]]
        return re.compile("[^/]*".join(map(re.escape, parts)))

    def _note(self, node: Any, folders: Mapping[ast.AST, Sequence[str]], parts: Set[ast.AST],
              places: Dict[str, Set[str]]) -> None:
        """Note the parts of what a node makes, and by what it does with them the files that it handles."""
        def note(kind: str, what: Iterable[Optional[ast.AST]]) -> None:
            for x in filter(None, what):
                places[kind].update(self._paths(x, folders.get(x, ())))
                if kind in ("written", "replaced"):
                    places["alike"].update(self._absolute(v) for v in map(_text, self.values(x)) if UNKNOWN_PART in v)

        name = _last_name(node.func) if isinstance(node, ast.Call) else ""
        targets = self._targets(node)
        if targets and self._fills_gap(node):
            targets = []
        parts.update([*self._parts(node), *targets])
        for place in [place for target in targets if isinstance(target, ast.Name) for place in self._sets(target)]:
            parts.update([place.node, *self._parts(place.node)] if place.node is not None else [])
        note("replaced" if name in _REPLACING else "written", targets)
        note("removed", targets if name in ("remove", "unlink") else [])
        if name in _COPYING or not targets and name.startswith(_READING):
            note("read", [*node.args[:1], _base(node)])
        note("handed on", self._handed_on(node) if name in _STARTING else [])
        note("asked for", (node.args or [_base(node)])[:1] if name in _ASKING else [])
        # A touch leaves the content of a file as it is.
        note("asked for", targets if "touch" in (name, self._program(node)) else [])
        if name in ("import_module", "__import__"):
            self._listed.update(*map(self._imported, node.args[:1]))

    def _program_folders(self) -> Dict[ast.AST, List[str]]:
        """The folders in which the code starts a program with cwd=, for each expression that its command is made of."""
        found: Dict[ast.AST, List[str]] = {}
        for call in itertools.chain(*self._calls.values()):
            given = {k.arg: k.value for k in call.keywords}
            folders = self._paths(given["cwd"]) if "cwd" in given else []
            todo = [node for node in [*call.args[:1], given.get("args")] if folders and node is not None]
            seen: Set[ast.AST] = set()
            while todo:
                new = [node for node in ast.walk(todo.pop()) if node not in seen]
                seen.update(new)
                todo += [place.node for node in new if isinstance(node, ast.Name) and node in self._where
                         for place in self._sets(node) if place.node is not None]
            found.update((node, folders) for node in seen)
        return found

    def settings(self) -> Set[str]:
        """The names of the settings that the code asks its tool for."""
        found: Set[str] = set()
        for name in ("get_setting", "get_setting_suffix"):
            for call in self._calls.get(name, []):
                given = dict(zip(("key", "suffix"), call.args), **{str(k.arg): k.value for k in call.keywords})
                keys = set(map(_text, self.values(given.get("key"))))
                ends = self.values(given.get("suffix")) if name == "get_setting_suffix" else []
                found.update(keys, (f"{key}_{_text(end)}" for key in keys for end in ends))
        return found

    def files(self) -> Tuple[Set[str], Set[str], Set[str]]:
        """The files that the code names, from the folders of the lookup and beside its modules, without its modules
        and the files that it writes, or a report that it may write; then the ones that it writes and the ones that it
        reads."""
        parts: Set[ast.AST] = set()
        places: Dict[str, Set[str]] = defaultdict(set)
        folders = self._program_folders()
        modules: Dict[_Scope, List[Any]] = {}
        for node, (scope, _) in self._where.items():
            modules.setdefault(scope.top(), []).append(node)
        naming: List[Any] = []
        left = _MOST_WORK
        # The small modules come first, so that a big one takes nothing of the work from them.
        for i, nodes in enumerate(sorted(modules.values(), key=len)):
            share = max(left, 0) // (len(modules) - i)
            # What takes little work comes first, so that no expression takes it away from all the others.
            quick = [node for node in nodes if isinstance(node, (*_NAMING, ast.Name))]
            self._left = share - share // 2 + self._work_out(quick, share // 2)
            for node in nodes:
                self._note(node, folders, parts, places)
            new = [node for node in nodes if node not in parts and (
                isinstance(node, _NAMING) or isinstance(node, ast.Name) and self._where[node][0].parent is None)]
            for node in new:
                self.values(node)
            naming += new
            left -= share - self._left
        self._left, left = 0, _MOST_WORK
        naming.sort(key=lambda n: (self._where[n][0].module.path, n.lineno, n.col_offset))
        found: Set[str] = set()
        variables: Dict[str, str] = {}
        for node in naming:
            near = [os.path.dirname(self._where[node][0].module.path), *folders.get(node, ())]
            literal = isinstance(node, ast.Constant)
            texts = self.values(node) if literal or left > 0 else []
            left -= _steps(texts)
            for text in map(_text, texts):
                text = re.sub(r"%s|(?<!\$)\{\w*\}", UNKNOWN_PART, text) if literal else text
                names, outputs = self._lookup.names(text, variables)
                places["written"].update(outputs)
                found |= self._lookup.files_of_code(names - (set() if literal else self._from_settings), near)
                places["told"].update(self._lookup.files_of_code(names, near) if names != {text} else ())
        # The file behind a link is an input when the code makes the link, as it does for one in the run folder.
        written = {os.path.realpath(path) for path in places["written"]
                   if not (os.path.islink(path) and path.startswith(self._lookup.own))}
        written |= {os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))
                    for path in places["replaced"]}
        kinds = [places[kind] for kind in ("read", "told", "handed on", "asked for", "removed")]
        opened, told, handed, asked, removed, listed = (set(map(os.path.realpath, k)) for k in (*kinds, self._listed))
        patterns = [pattern for pattern in map(self._names_like, places["alike"]) if pattern is not None]
        written |= {path for path in listed if any(pattern.fullmatch(path) for pattern in patterns)}
        # A program reads what an earlier run wrote only where the code asks whether that is there.
        read = opened | told | (handed & asked) - removed
        found.update(p for p in read if os.path.isfile(p) and not p.endswith(".log") and not self._lookup.is_built(p))
        # A report is an input only where the code itself opens it and nothing may write it, such as a program.
        by_others = written | told | handed | listed
        written_perhaps = {path for path in {*map(os.path.realpath, found), *read, *listed}
                           if self._lookup.is_report(path) and (path not in opened or path in by_others)}
        left_out = written | written_perhaps | {scope.module.path for scope, _ in self._where.values()}
        named = {path for path in found | self._listed if os.path.realpath(path) not in left_out}
        return named, written, read - written_perhaps
