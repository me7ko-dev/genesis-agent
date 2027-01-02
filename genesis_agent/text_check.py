"""Дълъг файл, в който се сменя малко: текст навсякъде, име на функция, една функция.

Жив qwen3:4b, 2027-01-02, код от 420 реда и README от 120: „смени версията навсякъде“, „преименувай
f3“ и „добави функция avg“ не стигнаха за 200 s — моделът пише наново целия файл заради един ред.
Смяната Genesis прави сам; за функция моделът получава само нея, не целия файл."""
from __future__ import annotations

import ast
import os
import re
from pathlib import Path

from genesis_agent.list_check import TEXT_WARNING
from genesis_agent.table_check import (
    TABLE_CHECKS,
    KnownFileCheck,
    _unseen,
    new_row_hint,
)

_LONG = 40
_PLAIN = {".md", ".txt", ".html", ".htm", ".csv", ".rst"}
_NAME = r"[A-Za-z_]\w*"
_WHERE = r"(?:във|в|из|in|inside|within)\s+(?:целия\s+|файла\s+|the\s+file\s+)*[`'\"„“]?(?P<{0}>[\w./-]*\w\.\w{{1,8}})[`'\"“”]?"
_ALL = r"(?:навсякъде|на\s+всички\s+места|everywhere)"
_TERM = r"(?:\"(?P<{0}q>[^\"\n]+)\"|'(?P<{0}s>[^'\n]+)'|`(?P<{0}b>[^`\n]+)`|„(?P<{0}d>[^“”\"\n]+)[“”\"]|(?P<{0}w>[^\s\"'`„“”]+?))"
_REPLACE_ASK = re.compile(
    r"\s*(?:моля\s+|please\s+)?(?:смени|замени|промени|replace|change)\s+(?P<all0>всички\s+|all\s+)?(?P<what>(?:(?!от\s|from\s)[`'\"„“]?[^\W\d][\w-]*[`'\"“”]?\s+){0,2}?)(?:(?:от|from)\s+)?" + _TERM.format("a")
    + r"\s+(?:на|с|със|to|with|by)\s+" + _TERM.format("b") + rf"(?:\s+(?P<all1>{_ALL}))?\s+" + _WHERE.format("f") + rf"(?:\s+(?P<all2>{_ALL}))?\s*[.!]?\s*", re.IGNORECASE)
_RENAME_ASK = re.compile(
    r"\s*(?:моля\s+|please\s+)?(?:преименувай|прекръсти|rename)\s+(?:(?:функцията|класа|променливата|константата|the|function|class|variable|constant)\s+){0,2}"
    rf"[`'\"„“]?(?P<old>{_NAME})(?:\(\))?[`'\"“”]?\s+(?:" + _WHERE.format("f1") + rf"\s+)?(?:на|to)\s+[`'\"„“]?(?P<new>{_NAME})(?:\(\))?[`'\"“”]?"
    rf"(?:\s+{_ALL})?(?:\s+" + _WHERE.format("f2") + rf")?(?:\s+{_ALL})?\s*[.!]?\s*", re.IGNORECASE)


class _TextCheck(KnownFileCheck):
    warn, rows, said, small = TEXT_WARNING, "файла", "е сменено в", _LONG

    def _source(self, name: str) -> str:
        self._path = self._root / name
        try:
            if not self._path.resolve().is_relative_to(self._root.resolve()):
                return ""
        except OSError:
            return ""
        return self._text()

    def wrong(self) -> str:
        """Празните редове и отстъпът тук значат нещо, за разлика от таблица."""
        self._expected = []
        text = self._text() if self.name else ""
        if not self.name or [ln.rstrip() for ln in text.splitlines()] == [ln.rstrip() for ln in self._want] or self._done(text):
            return ""
        self._expected = self._want
        return f"{self.name} — {self._still(text)}"

    def _done(self, text: str) -> bool:
        """Друго е различно, но исканото е направено: чуждата редакция не се връща назад."""
        raise NotImplementedError

    def _still(self, text: str) -> str:
        raise NotImplementedError


class ReplaceCheck(_TextCheck):
    """„Смени версията от 1.2.0 на 1.3.0 навсякъде в README.md“: 30 места, 181 s (2027-01-02)."""

    what = "Мястото за смяна е едно или няколко, точно известни."

    def __init__(self, request: str, root: Path) -> None:
        super().__init__(request, root)
        m = _REPLACE_ASK.fullmatch(request or "")
        if not m or not (text := self._source(m["f"])):
            return
        old, new = (next(m[f"{side}{k}"] for k in "qsbdw" if m[f"{side}{k}"]) for side in "ab")
        everywhere = bool(m["all0"] or m["all1"] or m["all2"])
        # „смени x на 2 в a.py“, „смени DEBUG на False“ — иска се стойността, не самата дума. Без кавички
        # дума се сменя само в текст, при „навсякъде“ и ако е име („Иван“), не „заглавието“.
        if m["aw"] and re.fullmatch(r"[^\W\d][\w-]*", old) and not (everywhere and old[0].isupper() and Path(m["f"]).suffix.lower() in _PLAIN):
            return
        self._old = re.compile(rf"(?<![\w.]){re.escape(old)}(?!\w|\.\d)" if old[0].isalnum() else re.escape(old) + (r"(?!\w)" if old[-1].isalnum() else ""))
        self._word, self._new = old, new
        self._count = len(self._old.findall(text))
        # Без „навсякъде“ няколко места са въпрос кое от тях; 1.2.0 вътре в 11.2.0 не е същото.
        if not self._count or self._count > 1 and not everywhere or self._old.search(new):
            return
        # „Смени timeout от 20 на 60“, а timeout е 30: единственото 20 е на друга настройка.
        about = [w for w in re.findall(r"[\w-]+", m["what"]) if re.search(rf"(?<!\w){re.escape(w)}(?!\w)", text)]
        if about and not all(any(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", ln) for w in about) for ln in text.splitlines() if self._old.search(ln)):
            return
        self.what = f"{old} се среща {self._count} {'път' if self._count == 1 else 'пъти'} в {m['f']}."
        self._was_new = text.count(new)
        self._sources = [m["f"]]
        self._knows(m["f"], self._old.sub(lambda _: new, text).splitlines())

    def _done(self, text: str) -> bool:
        return not self._old.search(text) and text.count(self._new) >= self._was_new + self._count

    def _still(self, text: str) -> str:
        left = len(self._old.findall(text))
        return f"„{self._word}“ още стои на {left} места" if left else f"„{self._new}“ не е на всички места, където беше „{self._word}“"


class RenameHereCheck(_TextCheck):
    """„Преименувай f3 на step3 в big.py“ — името е само в този файл и значи само едно нещо."""

    what = "Името стои само в {source}."

    def __init__(self, request: str, root: Path) -> None:
        from genesis_agent.rename_check import _places
        super().__init__(request, root)
        m = _RENAME_ASK.fullmatch(request or "")
        name = (m["f1"] or m["f2"] or "") if m else ""
        if not m or not name.endswith(".py") or m["old"] == m["new"] or not (text := self._source(name)):
            return
        self._old, self._new = m["old"], m["new"]
        if not self._one_thing(text) or list(_places(self._old, root)) != [Path(name).as_posix()]:
            return
        self._sources = [name]
        self._knows(name, re.sub(rf"\b{re.escape(self._old)}\b", self._new, text).splitlines())

    def _one_thing(self, text: str) -> bool:
        """Старото име е дефинирано веднъж най-горе и никъде другаде не значи друго; новото е свободно."""
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError, RecursionError):
            return False
        if re.search(rf"\b{re.escape(self._new)}\b", text):
            return False
        made = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == self._old]
        made_all = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == self._old]
        if len(made) != 1 or len(made_all) != 1:
            return False
        docs = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and n.body and isinstance(n.body[0], ast.Expr)}
        for n in ast.walk(tree):
            if isinstance(n, ast.arg) and n.arg == self._old or isinstance(n, ast.keyword) and n.arg == self._old \
                    or isinstance(n, ast.Attribute) and n.attr == self._old or isinstance(n, ast.alias) and self._old in (n.name, n.asname) \
                    or isinstance(n, ast.Name) and n.id == self._old and not isinstance(n.ctx, ast.Load) \
                    or isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs and re.search(rf"\b{re.escape(self._old)}\b", n.value):
                return False
        return True

    def _done(self, text: str) -> bool:
        return not re.search(rf"\b{re.escape(self._old)}\b", text) and bool(re.search(rf"\b(?:def|class)\s+{re.escape(self._new)}\b", text))

    def _still(self, text: str) -> str:
        return f"{self._old} още не е преименувано навсякъде на {self._new}"


_DELETE_ASK = re.compile(r"\s*(?:моля\s+|please\s+)?(?:изтрий|махни|премахни|delete|remove|drop)\s+(?:(?:функцията|класа|the|function|class)\s+){1,2}"
                         rf"[`'\"„“]?(?P<n>{_NAME})(?:\(\))?[`'\"“”]?\s+(?:от|from|in|в)\s+[`'\"„“]?(?P<f>[\w./-]*\w\.py)[`'\"“”]?\s*[.!]?\s*", re.IGNORECASE)


class DeleteDefCheck(_TextCheck):
    """„Изтрий функцията f20 от big.py“: „не може да бъде изтрита … операцията е невъзможна“
    (жив qwen3:4b, 2027-01-02). Само ако никой не я ползва."""

    what, said = "Функцията не се ползва никъде другаде.", "е махнато от"

    def __init__(self, request: str, root: Path) -> None:
        from genesis_agent.rename_check import _places
        super().__init__(request, root)
        m = _DELETE_ASK.fullmatch(request or "")
        if not m or not (text := self._source(m["f"])):
            return
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError, RecursionError):
            return
        self._gone = m["n"]
        made = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == self._gone]
        if len(made) != 1 or len(tree.body) < 2 or set(_places(self._gone, root)) != {Path(m["f"]).as_posix()}:
            return
        rows = text.splitlines()
        first, last = min([made[0].lineno, *(d.lineno for d in made[0].decorator_list)]), made[0].end_lineno or 0
        if re.search(rf"\b{re.escape(self._gone)}\b", "\n".join(rows[:first - 1] + rows[last:])):
            return
        before, after = rows[:first - 1], rows[last:]
        while after and not after[0].strip():
            after.pop(0)
        while not after and before and not before[-1].strip():
            before.pop()
        self._sources = [m["f"]]
        self._knows(m["f"], before + after)

    def _done(self, text: str) -> bool:
        return not re.search(rf"\b{re.escape(self._gone)}\b", text)

    def _still(self, text: str) -> str:
        return f"{self._gone} още е там"


_SET_ASK = re.compile(
    r"\s*(?:моля\s+|please\s+)?(?:направи|смени|промени|сложи|задай|set|change|make)\s+(?:(?:настройката|ключа|полето|стойността\s+на|the|setting|key|value\s+of)\s+){0,2}"
    rf"[`'\"„“]?(?P<k>{_NAME})[`'\"“”]?\s+(?:(?:да\s+(?:е|бъде)|на|to|be|=)\s+|(?:от|from)\s+(?P<was>[^\s\"']+)\s+(?:на|to)\s+)?" + _TERM.format("v")
    + r"\s+" + _WHERE.format("f") + r"\s*[.!]?\s*", re.IGNORECASE)
_SCALAR = r"(?P<v>\"(?:[^\"\\\n]|\\.)*\"|'[^'\n]*'|-?\d+(?:\.\d+)?|true|false|True|False)"
_SPOT = {".json": r"(?P<b>\"{k}\"\s*:\s*)" + _SCALAR, ".py": r"(?m:^)(?P<b>{k}\s*(?::\s*\w+\s*)?=\s*)" + _SCALAR + r"(?=[ \t]*(?:#|$))",
         ".yml": r"(?m:^)(?P<b>[ \t]*{k}:[ \t]+)" + _SCALAR + r"(?=[ \t]*(?:#|$))", ".toml": r"(?m:^)(?P<b>{k}\s*=\s*)" + _SCALAR + r"(?=[ \t]*(?:#|$))"}
_SPOT[".yaml"] = _SPOT[".yml"]
_SPOT[".ini"] = _SPOT[".cfg"] = _SPOT[".conf"] = _SPOT[".properties"] = r"(?m:^)(?P<b>[ \t]*{k}[ \t]*[=:][ \t]*)(?P<v>[^\s;#\"'](?:[^;#\n]*[^\s;#])?)(?=[ \t]*(?:[;#]|$))"


def _file_last(request: str) -> str:
    """„Смени port в app.ini на 5433“ → „Смени port на 5433 в app.ini“."""
    m = re.fullmatch(r"(?P<a>.*?)(?:^|\s+)(?:в|във|in)\s+(?P<f>[`'\"„“]?[\w./-]*\w\.\w{1,10}[`'\"“”]?),?\s+(?P<b>\S.*?)\s*[.!]?\s*", request or "", re.IGNORECASE)
    return f"{m['a']} {m['b']} в {m['f']}".strip() if m else ""


class SetValueCheck(_TextCheck):
    """„Направи timeout 60 в config.json“ — 90 реда, преписвани заради един, над 200 s (2027-01-02)."""

    def __init__(self, request: str, root: Path) -> None:
        super().__init__(request, root)
        m = _SET_ASK.fullmatch(request or "") or _SET_ASK.fullmatch(_file_last(request))
        rx = _SPOT.get(Path(m["f"]).suffix.lower()) if m else None
        # Малък файл моделът го прави и сам; с локален Genesis го записва направо.
        if not m or not rx or not (text := self._source(m["f"])) or len(text.splitlines()) <= self.small and os.environ.get("GENESIS_LOCAL_ONLY") != "1":
            return
        self._spot = re.compile(rx.replace("{k}", re.escape(m["k"])), re.MULTILINE)
        found = list(self._spot.finditer(text))
        new = next(m[f"v{k}"] for k in "qsbdw" if m[f"v{k}"])
        if len(found) != 1 or len(re.findall(rf"\b{re.escape(m['k'])}\b", text)) != 1:
            return
        old = found[0]["v"]
        if m["was"] and m["was"] != old.strip("\"'"):
            return
        if old[0] in "\"'":
            if old[0] in new or "\\" in new:
                return
            new = f"{old[0]}{new}{old[0]}"
        elif re.fullmatch(r"-?\d+(?:\.\d+)?", old):
            if not re.fullmatch(r"-?(?:0|[1-9]\d*)(?:\.\d+)?", new):
                return                      # „на 60 секунди“, „на една минута“
        elif old.lower() not in ("true", "false"):      # .ini: низ без кавички
            if re.search(r"[;#\n]", new):
                return
        elif new.lower() not in ("true", "false"):
            return
        else:
            new = new.capitalize() if old[0].isupper() else new.lower()
        self._key, self._new, self._sources = m["k"], new, [m["f"]]
        self.what = f"{m['k']} се сменя от {old} на {new}, само на едно място.".replace("{", "{{").replace("}", "}}")
        self._knows(m["f"], (text[:found[0].start("v")] + new + text[found[0].end("v"):]).splitlines())

    def _done(self, text: str) -> bool:
        return [m["v"] for m in self._spot.finditer(text)] == [self._new]

    def _still(self, text: str) -> str:
        return f"{self._key} още не е {self._new}"


KNOWN_CHECKS: tuple[type[KnownFileCheck], ...] = (*TABLE_CHECKS, ReplaceCheck, RenameHereCheck, DeleteDefCheck, SetValueCheck)


_CODE_FILE = re.compile(r"(?<![\w./\\-])[\w./\\-]*\w\.py\b")
_ADD_DEF = re.compile(rf"\b(?:добави|напиши|сложи|създай|add|write|create)\b[^\n]{{0,60}}?\b(?:функция(?:та)?|function)\s+(?:с\s+име\s+|named\s+|called\s+)?[`'\"„“]?(?P<n>{_NAME})", re.IGNORECASE)
_LONG_CODE = 120


def one_function_hint(request: str, workspace: Path) -> list[str]:
    """При дълъг .py: самата функция от заявката, за да не се чете и пише целият файл."""
    from genesis_agent import sandbox
    from genesis_agent.notifier import redact
    names = list(dict.fromkeys(_CODE_FILE.findall(request)))
    if len(names) != 1:
        return []
    path = workspace / names[0]
    try:
        if not path.resolve().is_relative_to(workspace.resolve()) or not path.is_file() or path.stat().st_size > 1_000_000 or sandbox.file_secret_reason(path):
            return []
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
    except (OSError, ValueError, SyntaxError, RecursionError):
        return []
    rows = text.splitlines()
    if len(rows) < _LONG_CODE:
        return []
    made = {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    methods: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]] = {}
    for c in tree.body:
        for n in c.body if isinstance(c, ast.ClassDef) else []:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                methods.setdefault(n.name, []).append(n)
    # Методът се приема и сам, без класа около него; `__init__` на два класа — не е ясно чий е.
    made = {**{k: v[0] for k, v in methods.items() if len(v) == 1}, **{k: v for k, v in made.items() if k not in methods}}
    asked = _CODE_FILE.sub(" ", request)
    if (new := _ADD_DEF.search(asked)) and new["n"] not in made:
        return [(f"{names[0]} е {len(rows)} реда — не го чети и не го преписвай. Прати само новата функция, Genesis я слага на мястото ѝ:\n"
                f"[EDIT_FILE: {names[0]}]\ndef {new['n']}(…):\n    …\n[END_EDIT]")]
    if re.search(r"\b(?:изтрий|махни|премахни|премести|преименувай|delete|remove|move|rename)\b", asked, re.IGNORECASE):
        return []                           # „прати новия ѝ вид“ тук само пречи
    said = [n for n in made if re.search(rf"(?<![\w.]){re.escape(n)}(?!\w)", asked)]
    if len(said) != 1:
        return []
    node = made[said[0]]
    first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
    body = "\n".join(rows[first - 1:node.end_lineno])
    if (node.end_lineno or first) - first > 80 or redact(body) != body:
        return []
    return [(f"{names[0]} е {len(rows)} реда. Ето {said[0]} от него (ред {first}–{node.end_lineno}), няма нужда да го четеш целия:\n{body}\n"
            f"Ако я сменяш, прати само нея с новия ѝ вид: [EDIT_FILE: {names[0]}], цялата функция, [END_EDIT].")]


def brief_code(request: str, result: str, workspace: Path) -> str:
    """Прочетен въпреки подсказката дълъг .py: имената вместо 420 реда (52 s на процесор). Само първия
    път — поиска ли го пак, значи му трябва."""
    head, _, body = result.partition("\n")
    names = list(dict.fromkeys(_CODE_FILE.findall(request)))
    rows = body.splitlines()
    if head.startswith("[READ_FILE") and "|" not in head and len(rows) > 12 and (row := new_row_hint(request, workspace)):
        # „Не го чети“ не стигна: прочете го и преписа 80 реда заради един (2027-01-02).
        table = next((n for n in re.findall(r"[\w./-]*\w\.[ct]sv\b", request, re.IGNORECASE) if n in head), "")
        if not table:
            return result
        _unseen(workspace, [table])
        return "\n".join([head, *rows[:3], f"… (още {len(rows) - 5} реда)", *rows[-2:], row[0]])
    if not head.startswith("[READ_FILE") or len(names) != 1 or names[0] not in head or "|" in head or len(rows) < _LONG_CODE \
            or not (hint := one_function_hint(request, workspace)):
        return result
    tops = [ln for ln in rows if re.match(r"(?:def|async\s+def|class|import|from)\s", ln)]
    _unseen(workspace, names)
    return "\n".join([head, *tops[:25], *([f"… (още {len(tops) - 25})"] if len(tops) > 25 else []),
                      f"({len(rows)} реда; показани са само имената. За част от него: [READ_FILE: {names[0]} | 1 | 80].)", hint[0]])
