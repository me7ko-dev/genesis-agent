"""„Защо words('a  b') връща 3?“ — извикването, сметнато стъпка по стъпка от кода във файла.

Жив qwen3:4b, 2027-01-02: „split(" ") дава ['a', 'b'], значи функцията връща 2, а не 3… вероятно има
грешка в изпитването“ — и така 125 s, до края на времето. Стойността на всеки израз се знае точно.
Кодът не се изпълнява: разбира се само малка, безопасна част от езика, при друго няма подсказка.
"""
from __future__ import annotations

import ast
import operator
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

_ASKS = re.compile(r"\b(?:защо|какво|колко|как|обясни|why|what|how|explain)\b", re.IGNORECASE)
_BUILTINS: dict[str, Callable[..., Any]] = {f.__name__: f for f in (
    len, sum, min, max, sorted, abs, round, int, float, str, list, set, tuple, dict, enumerate, range, zip, reversed, any, all, bool)}
_METHODS = frozenset(["split", "strip", "lstrip", "rstrip", "lower", "upper", "title", "capitalize", "replace", "join", "splitlines", "startswith", "endswith", "find", "index", "count", "isdigit", "isalpha", "isalnum", "isspace", "sort", "append", "extend", "insert", "pop", "remove", "reverse", "copy", "keys", "values", "items", "get", "add"])
_BIN: dict[type, Callable[[Any, Any], Any]] = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod}
_CMP: dict[type, Callable[[Any, Any], Any]] = {
    ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
    ast.Is: operator.is_, ast.IsNot: operator.is_not, ast.In: lambda a, b: a in b, ast.NotIn: lambda a, b: a not in b}
_DATA: tuple[type, ...] = (str, int, float, bool, list, tuple, set, dict, type(None), range, enumerate, zip, type({}.keys()), type({}.values()), type({}.items()), type(reversed([])))
_MAX_STEPS, _MAX_SIZE, _SHOWN = 3000, 3000, 7


class _Unknown(Exception):
    """Извън частта, която се смята — тогава няма подсказка, не догадка."""


class _Raised(Exception):
    """Самият код на човека гърми с тази грешка."""


class _Return(Exception):
    def __init__(self, value: Any) -> None:
        super().__init__()
        self.value = value


class _Call:
    def __init__(self, names: dict[str, Any], own: frozenset[str] = frozenset()) -> None:
        self._own = own                         # `sum`, предефинирано в самия файл, не е вграденото
        self.names, self.steps, self._left, self._depth = names, list[str](), _MAX_STEPS, 0

    def _ok(self, value: Any) -> Any:
        big = len(value) > _MAX_SIZE if hasattr(value, "__len__") else isinstance(value, int) and value.bit_length() > 300
        if big or not isinstance(value, _DATA):
            raise _Unknown
        return value

    def _do(self, f: Callable[..., Any], *args: Any, **kw: Any) -> Any:
        try:
            return self._ok(f(*args, **kw))
        except _Unknown:
            raise
        except Exception as e:
            raise _Raised(f"{type(e).__name__}: {e}") from e

    def _note(self, node: ast.AST, value: Any) -> None:
        if value is None:
            return
        said = f"{ast.unparse(node)} → {value!r}"
        if not self._depth and not isinstance(node, (ast.Constant, ast.Name)) and isinstance(value, (str, int, float, list, tuple, set, dict, type(None))) \
                and len(said) <= 160 and said not in self.steps:
            self.steps.append(said)

    def value(self, node: ast.expr) -> Any:
        self._left -= 1
        if self._left < 0:
            raise _Unknown
        out = self._value(node)
        if isinstance(node, (ast.Call, ast.BinOp, ast.Compare, ast.Subscript, ast.BoolOp, ast.ListComp)):
            self._note(node, out)
        return out

    def _value(self, node: ast.expr) -> Any:
        if isinstance(node, ast.Constant) and isinstance(node.value, _DATA):
            return self._ok(node.value)
        if isinstance(node, ast.Name) and node.id in self.names:
            return self.names[node.id]
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)) and not any(isinstance(x, ast.Starred) for x in node.elts):
            made: Callable[..., Any] = {ast.List: list, ast.Tuple: tuple, ast.Set: set}[type(node)]
            return self._do(made, [self.value(x) for x in node.elts])
        if isinstance(node, ast.Dict) and all(node.keys):
            return self._do(dict, [(self.value(k), self.value(v)) for k, v in zip(node.keys, node.values) if k is not None])
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.Not)):
            return self._do(operator.neg if isinstance(node.op, ast.USub) else operator.not_, self.value(node.operand))
        if isinstance(node, ast.BinOp) and type(node.op) in _BIN:
            a, b = self.value(node.left), self.value(node.right)
            size = [len(x) for x in (a, b) if hasattr(x, "__len__")]
            if isinstance(node.op, ast.Mod) and isinstance(a, str) or isinstance(node.op, ast.Mult) and size and size[0] * max(x for x in (a, b, 0) if isinstance(x, int)) > _MAX_SIZE:
                raise _Unknown                  # '%999999999d' и 'a' * 10**9
            return self._do(_BIN[type(node.op)], a, b)
        if isinstance(node, ast.BoolOp):
            out = None
            for part in node.values:
                out = self.value(part)
                if bool(out) is isinstance(node.op, ast.Or):
                    break
            return out
        if isinstance(node, ast.Compare) and all(type(op) in _CMP for op in node.ops):
            left = self.value(node.left)
            for op, right_node in zip(node.ops, node.comparators):
                right = self.value(right_node)
                if not self._do(_CMP[type(op)], left, right):
                    return False
                left = right
            return True
        if isinstance(node, ast.IfExp):
            return self.value(node.body if self.value(node.test) else node.orelse)
        if isinstance(node, ast.Subscript):
            return self._do(operator.getitem, self.value(node.value), self._index(node.slice))
        if isinstance(node, (ast.ListComp, ast.GeneratorExp, ast.SetComp)) and len(node.generators) == 1 and not node.generators[0].is_async:
            return self._comprehension(node, node.generators[0])
        if isinstance(node, ast.Call):
            return self._called(node)
        raise _Unknown

    def _index(self, node: ast.expr) -> Any:
        if isinstance(node, ast.Slice):
            return slice(*(self.value(x) if x is not None else None for x in (node.lower, node.upper, node.step)))
        return self.value(node)

    def _comprehension(self, node: ast.ListComp | ast.GeneratorExp | ast.SetComp, gen: ast.comprehension) -> Any:
        rows, out, before = list(self._each(gen.iter)), [], dict(self.names)
        self._depth += 1
        for item in rows:
            self._assign(gen.target, item)
            if all(self.value(test) for test in gen.ifs):
                out.append(self.value(node.elt))
        self._depth -= 1
        self.names = before
        return self._do(set if isinstance(node, ast.SetComp) else list, out)

    def _each(self, node: ast.expr) -> list[Any]:
        value = self.value(node)
        if isinstance(value, set) and len(value) > 1 or isinstance(value, range) and len(value) > _MAX_STEPS:
            raise _Unknown
        return self._do(list, value)

    def _called(self, node: ast.Call) -> Any:
        if any(isinstance(a, ast.Starred) for a in node.args) or any(k.arg not in ("reverse", "start", "default") for k in node.keywords):
            raise _Unknown
        f = node.func
        if isinstance(f, ast.Name) and f.id in _BUILTINS and f.id not in self.names and f.id not in self._own:
            call: Callable[..., Any] = _BUILTINS[f.id]
        elif isinstance(f, ast.Attribute) and f.attr in _METHODS:
            owner = self.value(f.value)
            if not isinstance(owner, (str, list, dict, set)) or not hasattr(owner, f.attr):
                raise _Unknown
            call = getattr(owner, f.attr)
        else:
            raise _Unknown
        args = [self.value(a) for a in node.args]
        name = f.id if isinstance(f, ast.Name) else f.attr
        # Редът в множество е случаен, а генераторът тук е списък: там „точно“ не би било вярно.
        if any(isinstance(a, set) and len(a) > 1 for a in args) and name not in ("len", "sum", "min", "max", "sorted", "any", "all", "bool", "set") \
                or any(isinstance(a, ast.GeneratorExp) for a in node.args) and name not in ("sum", "min", "max", "sorted", "any", "all", "list", "set", "tuple", "join"):
            raise _Unknown
        return self._do(call, *args, **{str(k.arg): self.value(k.value) for k in node.keywords})

    def _assign(self, target: ast.expr, value: Any) -> None:
        if isinstance(target, ast.Name):
            self.names[target.id] = value
        elif isinstance(target, ast.Tuple) and isinstance(value, (tuple, list)) and len(value) == len(target.elts):
            for t, v in zip(target.elts, value):
                self._assign(t, v)
        elif isinstance(target, ast.Subscript):
            owner = self.value(target.value)
            if not isinstance(owner, (list, dict)):
                raise _Unknown
            self._do(operator.setitem, owner, self._index(target.slice), value)
        else:
            raise _Unknown

    def run(self, body: list[ast.stmt]) -> None:
        for s in body:
            if isinstance(s, ast.Return):
                raise _Return(self.value(s.value) if s.value else None)
            if isinstance(s, ast.Assign) and len(s.targets) == 1:
                self._assign(s.targets[0], self.value(s.value))
            elif isinstance(s, ast.AugAssign) and isinstance(s.target, (ast.Name, ast.Subscript)):
                same = ast.parse(ast.unparse(s.target), mode="eval").body
                self._depth += 1
                value = self.value(ast.BinOp(same, s.op, s.value))
                self._depth -= 1
                self._assign(s.target, value)
            elif isinstance(s, ast.Expr):
                self.value(s.value)
                owner = s.value.func.value if isinstance(s.value, ast.Call) and isinstance(s.value.func, ast.Attribute) else None
                if not self._depth and isinstance(owner, ast.Name) and owner.id in self.names and len(repr(self.names[owner.id])) <= 120:
                    self.steps.append(f"след {ast.unparse(s.value)} {owner.id} = {self.names[owner.id]!r}")
            elif isinstance(s, ast.If):
                self.run(s.body if self.value(s.test) else s.orelse)
            elif isinstance(s, ast.For) and not s.orelse and not any(isinstance(x, (ast.Break, ast.Continue)) for x in ast.walk(s)):
                rows = self._each(s.iter)
                self._depth += 1
                for item in rows:
                    self._assign(s.target, item)
                    self.run(s.body)
                self._depth -= 1
                for name in sorted({x.id for x in ast.walk(s) if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store)} - {x.id for x in ast.walk(s.target) if isinstance(x, ast.Name)}):
                    if name in self.names and len(repr(self.names[name])) <= 120:
                        self.steps.append(f"след цикъла {name} = {self.names[name]!r}")
            elif not isinstance(s, ast.Pass):
                raise _Unknown


def traced(f: ast.FunctionDef, call: ast.Call, own: frozenset[str] = frozenset()) -> tuple[str, list[str]] | None:
    """(резултатът, стъпките) на f с тези аргументи; None — не се смята тук."""
    a = f.args
    params = [x.arg for x in [*a.posonlyargs, *a.args]]
    if f.decorator_list or a.vararg or a.kwarg or a.kwonlyargs or len(call.args) > len(params):
        return None
    try:
        names = dict(zip(params[len(params) - len(a.defaults):], (ast.literal_eval(d) for d in a.defaults)))
        names.update(zip(params, (ast.literal_eval(x) for x in call.args)))
        names.update({str(k.arg): ast.literal_eval(k.value) for k in call.keywords})
    except (ValueError, TypeError, SyntaxError, RecursionError):
        return None
    # Списък по подразбиране помни предишните извиквания.
    if set(names) != set(params) or any(isinstance(d, (ast.List, ast.Dict, ast.Set)) for d in a.defaults):
        return None
    run = _Call(names, own)
    try:
        run.run(f.body)
        said = "None"
    except _Return as r:
        said = repr(r.value)
    except _Raised as e:
        said = f"грешка {e}"
    except (_Unknown, RecursionError):
        return None
    return (said, run.steps) if len(said) <= 300 else None


def _calls(request: str) -> list[ast.Call]:
    out = []
    for m in re.finditer(r"(?<![\w.])[A-Za-z_]\w*\(", request):
        for end in (i for i, ch in enumerate(request[m.end():m.end() + 300], m.end() + 1) if ch == ")"):
            try:
                node = ast.parse(request[m.start():end], mode="eval").body
            except (SyntaxError, ValueError):
                continue
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                out.append(node)
            break
    return out


def call_hint(request: str, workspace: Path) -> list[str]:
    """Въпрос за `f(<готови стойности>)` от посочен .py файл."""
    names = list(dict.fromkeys(re.findall(r"(?<![\w./\\-])[\w-]+\.py\b", request)))
    calls = _calls(request) if len(names) == 1 and _ASKS.search(request) else []
    if len(calls) != 1:
        return []
    call, name = calls[0], calls[0].func.id                 # type: ignore[attr-defined]
    try:
        source = (workspace / names[0]).read_text(encoding="utf-8")
        tree = ast.parse(source)
        own = frozenset({n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
                        | {x.id for x in ast.walk(tree) if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store)}
                        | {(x.asname or x.name).split(".")[0] for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) for x in n.names})
        found = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name]
    except (OSError, SyntaxError, ValueError, RecursionError):
        return []
    done = traced(found[0], call, own) if len(found) == 1 else None
    code = ast.get_source_segment(source, found[0]) if found else None
    if done is None or not code or len(code) > 1500:
        return []
    said, steps = done
    way = "; ".join(steps[-_SHOWN:])
    return [f"Ето {name} от {names[0]} (не го чети пак):\n{code}\nСметнато от Genesis, точно: {ast.unparse(call)} → {said}."
            + (f" Стъпките: {way}." if way else "") + " Обясни го с тези стойности, накратко; те са верни, не ги смятай сам."]
