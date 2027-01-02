"""Дълъг файл, в който се сменя малко: текст навсякъде, име на функция, една функция.

Жив qwen3:4b, 2027-01-02, код от 420 реда и README от 120: „смени версията навсякъде“, „преименувай
f3“ и „добави функция avg“ не стигнаха за 200 s — моделът пише наново целия файл заради един ред.
Смяната Genesis прави сам; за функция моделът получава само нея, не целия файл."""
from __future__ import annotations

import ast
import re
from pathlib import Path

from genesis_agent.list_check import TEXT_WARNING
from genesis_agent.table_check import TABLE_CHECKS, KnownFileCheck, _unseen

_LONG = 40
_PLAIN = {".md", ".txt", ".html", ".htm", ".csv", ".rst"}
_NAME = r"[A-Za-z_]\w*"
_WHERE = r"(?:във|в|из|in|inside|within)\s+(?:целия\s+|файла\s+|the\s+file\s+)*[`'\"„“]?(?P<{0}>[\w./-]*\w\.\w{{1,8}})[`'\"“”]?"
_ALL = r"(?:навсякъде|на\s+всички\s+места|everywhere)"
_TERM = r"(?:\"(?P<{0}q>[^\"\n]+)\"|'(?P<{0}s>[^'\n]+)'|`(?P<{0}b>[^`\n]+)`|„(?P<{0}d>[^“”\"\n]+)[“”\"]|(?P<{0}w>[^\s\"'`„“”]+?))"
_REPLACE_ASK = re.compile(
    r"\s*(?:моля\s+|please\s+)?(?:смени|замени|промени|replace|change)\s+(?P<all0>всички\s+|all\s+)?(?:(?!от\s|from\s)[^\W\d]+\s+){0,2}?(?:(?:от|from)\s+)?" + _TERM.format("a")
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


KNOWN_CHECKS: tuple[type[KnownFileCheck], ...] = (*TABLE_CHECKS, ReplaceCheck, RenameHereCheck)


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
    asked = _CODE_FILE.sub(" ", request)
    if (new := _ADD_DEF.search(asked)) and new["n"] not in made:
        return [(f"{names[0]} е {len(rows)} реда — не го чети и не го преписвай. Прати само новата функция, Genesis я слага на мястото ѝ:\n"
                f"[EDIT_FILE: {names[0]}]\ndef {new['n']}(…):\n    …\n[END_EDIT]")]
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
    if not head.startswith("[READ_FILE") or len(names) != 1 or names[0] not in head or "|" in head or len(rows) < _LONG_CODE \
            or not (hint := one_function_hint(request, workspace)):
        return result
    tops = [ln for ln in rows if re.match(r"(?:def|async\s+def|class|import|from)\s", ln)]
    _unseen(workspace, names)
    return "\n".join([head, *tops[:25], *([f"… (още {len(tops) - 25})"] if len(tops) > 25 else []),
                      f"({len(rows)} реда; показани са само имената. За част от него: [READ_FILE: {names[0]} | 1 | 80].)", hint[0]])
