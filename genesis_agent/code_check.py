"""Python written in this turn gets tried beyond the task's own examples.

bench_fcc 2026-09-29: once a task arrived whole, most answers were ONE
WRITE_FILE and "done" — 25 s instead of 300, but two of twenty came back 3/5.
One was never run; the other was run with exactly the two examples in the
task, both passed, and the bug was in deeper nesting than they had. When the
model ends its turn after writing .py, it is told once: run it (if it did
not), and try a case per rule — harder input, the edges, input to reject.
"""
from __future__ import annotations

import ast
import os
import re
import shutil
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

_WRITTEN = re.compile(r"^\[(?:WRITE_FILE|EDIT_FILE): ([^\]\n]+)\] ✓", re.MULTILINE)
_RUN = re.compile(r"^\[RUN_CMD: ", re.MULTILINE)
# A command word, not ".py" at the end of a file name.
_PYTHON_CMD = re.compile(r"""(?:^|[\s"'/\\&|;(])(?:python(?:\d+(?:\.\d+)?)?|py|pytest)(?:\.exe)?(?=[\s"']|$)""",
                         re.IGNORECASE | re.MULTILINE)
# Python команда, която не пуска кода: инсталация или проверка на версията.
# Гледа се САМО веднага след интерпретатора и във всеки сегмент на веригата
# поотделно (bug fix, 2026-10-11). Измерено: търсено в целия ред,
# `pip install -r requirements.txt && python solution.py` и
# `python solution.py --version` оставяха „записан, но НЕ пуснат“.
# Одит 2026-10-22: и статичната проверка не е пускане — `python -m py_compile
# solution.py` (и ruff/mypy/black/compileall) махаше „НЕ пуснат“, а кодът не беше
# тръгвал (същото като непуснатия c229 в bench_fcc, 3/5). `-m pytest` остава пускане.
_NOT_A_RUN = re.compile(r"""["']?(?:\s+-\d+(?:\.\d+)?)?\s+(?:-m\s+(?:pip3?|py_compile|compileall|ruff"""
                        r"""|mypy|black|flake8|pyflakes|isort|pylint)\b|--version\b|-V(?:\s|$))""")
_SEGMENT_SPLIT = re.compile(r"&&|\|\||[;|\n]")
_CASES = ("по един случай за всяко правило или ограничение в условието, различен от примерите "
          "в заявката: по-сложен вход, граничните стойности и вход, който трябва да бъде "
          "отхвърлен")
# bench_fcc 2026-09-30: c333 — собствен грешен assert, верен код, и моделът
# „поправи“ ВЕРНИЯ код по assert-а; c125 — обратното, „коригира“ теста.
_MISMATCH = ("Разминаване → първо провери очакваното срещу условието (не срещу своята догадка): "
             "грешното очакване се поправя в проверката, кодът се пипа само ако условието го "
             "иска. После пусни пак.")
# NEXT_STEPS Б.6: „ОБЩО със сумата“ — число или речник? Тълкуването не се крие.
_ASSUMPTIONS = ("Ако условието допуска две тълкувания, избери едното и запиши допускането в "
                "README.md и в отговора.")
# bench sklad-package 2026-10-02: „ред ОБЩО“, а отчетът печата TOTAL 4/5 пъти (Claude —
# ОБЩО 2/2 със същата подкана). Само думата след ред/ключ/колона/надпис и текстът в
# кавички след →/печата/показва — не всяка главна дума (НАГОРЕ, ПАПКА, БУЛСТАТ).
_NAMED = re.compile(r"(?:\bред|\bключ|\bколона|\bнадпис|\bзаглавие)\s+[„\"«]?([А-ЯA-Z]{3,})\b")
_SHOWN = re.compile(r"(?:→|\bпечата|\bпоказва|\bизвежда|\bсъобщение)\s*[„\"«]([^“\"»\n]{2,60})[“\"»]")
# bench cli-config 2026-10-04: „още една колона продажна“ → sale_price. С малки букви само
# след „колона“ („командния ред сменя“ не е име) и без служебните думи след нея.
_COLUMN = re.compile(r"\bколона\s+[„\"«]?([а-яa-z][а-яa-z_]{2,})\b")
_NOT_NAMES = {"със", "във", "към", "без", "при", "след", "преди", "която", "като", "или"}


def literals(task: str) -> list[str]:
    """The strings the task wants shown verbatim, in their order."""
    found = sorted((m.start(1), m.group(1)) for rx in (_NAMED, _SHOWN, _COLUMN)
                    for m in rx.finditer(task or "") if m.group(1) not in _NOT_NAMES)
    return list(dict.fromkeys(s for _, s in found))


def _runs_python(command: str) -> bool:
    """Поне един сегмент на веригата пуска Python код (не pip, не --version)."""
    return any(not _NOT_A_RUN.match(seg, m.end())
               for seg in _SEGMENT_SPLIT.split(command)
               for m in _PYTHON_CMD.finditer(seg))


# `python` го няма на гола Ubuntu, `python3` — на Windows.
PYTHON = "python" if os.name == "nt" else "python3"


def _is_docstring(n: ast.stmt) -> bool:
    return isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)


# Отваря файл, чието име не е написано в кода (ast.unparse: винаги единични кавички).
_OPENS_GIVEN = re.compile(r"\bopen\((?!['\")])|\.(?:read_text|read_bytes)\(")
# Каквото може да развали файла, върху който се пробва: при съмнение — без готов файл.
_CHANGES_FILES = re.compile(r"""(?:,\s*|mode=|\.open\()['"][rbt]*[wax+][rbt+]*['"]|\.write\(|\b(?:write_text|write_bytes|unlink|rmtree|truncate|
                            rename|touch|writelines|shutil|subprocess|fileinput)\b|\bos\.(?:remove|replace|system)\b
                            |\.replace\((?![^()]*,)""", re.VERBOSE)
OPTION_RE = re.compile(r"(?<![\w-])--[A-Za-z][\w-]*")


def _inputs(f: ast.FunctionDef) -> str:
    """„<вход>“, ако функцията иска нещо. Иначе жив qwen3:4b (2027-01-01) прати dsn('test') на
    функция без параметри и TypeError изяде останалото време, при верен код."""
    a = f.args
    needs = len(a.posonlyargs) + len(a.args) > len(a.defaults) or a.vararg or any(d is None for d in a.kw_defaults)
    return "<вход>" if needs else ""


def _only_settings(path: Path) -> bool:
    """Само `ИМЕ = стойност` — няма какво да се пусне."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        for n in tree.body:
            if isinstance(n, (ast.Assign, ast.AnnAssign)) and n.value is not None:
                ast.literal_eval(n.value)
            elif not _is_docstring(n):
                return False
    except (OSError, SyntaxError, ValueError, TypeError, RecursionError, MemoryError):
        return False
    return bool(tree.body)


_JS_EXPORTS = re.compile(r"^(?:module\.)?exports\s*=\s*\{\s*([A-Za-z_$][\w$]*)|^(?:module\.)?exports\.([A-Za-z_$][\w$]*)\s*=", re.MULTILINE)


def node_command(paths: Iterable[Path], root: Path) -> str:
    """Готова команда за единствения сменен .js файл; "" — не е ясно какво да се пусне.

    Жив qwen3:4b, 2027-01-02: „няма изпълнение на кода“ → WEB_SEARCH „test cart.js total
    function“ (2 от 2), чак после node. Измисляше сам коя команда е „пускане“."""
    files = [p for p in paths if p.suffix.lower() in (".js", ".cjs")]
    if len(files) != 1 or not shutil.which("node"):
        return ""
    try:
        name = files[0].resolve().relative_to(root.resolve()).as_posix()
        text = files[0].read_text(encoding="utf-8")
    except (OSError, ValueError):
        return ""
    if re.search(r"\b(?:document|window)\b", text) or re.search(r"[^\w./-]", name):
        return ""
    made = _JS_EXPORTS.search(text)
    if not made:
        return "" if re.search(r"^\s*export\b", text, re.MULTILINE) else f"[RUN_CMD: node {name}]"
    return f"[RUN_CMD: node -e \"const m = require('./{name}'); console.log(m.{made[1] or made[2]}(<вход>))\"]"


# „Направи я бърза“, „опрости“: новата функция трябва да връща същото като старата.
_SAME_ASK = re.compile(r"\b(?:бърз[аои]?|по-бърз\w*|бързо|ускори\w*|забърз\w*|оптимизира\w*|опрости\w*|рефакторира\w*|по-кратк\w*|съкрати|"
                       r"faster|fast|speed\s+up|optimi[sz]e|simplify|refactor|shorten)\b", re.IGNORECASE)
_NUMBER_ARGS = frozenset({"n", "num", "number", "k", "count", "limit"})
_LIST_ARGS = frozenset({"items", "lst", "xs", "nums", "numbers", "arr", "array", "values", "data", "seq"})
_TEXT_ARGS = frozenset({"s", "text", "word", "string", "txt"})


_WAITS = re.compile(r"\b(?:input|serve_forever|mainloop|run_forever|socket|tkinter|flask|uvicorn|http\.server|requests|urllib|webbrowser|smtplib)\b|\.run\(|\bwhile\s+True\b|\bsleep\(", re.IGNORECASE)
_ORDERS = re.compile(r"\b(?:добави|сложи|махни|изтрий|премахни|смени|замени|преименувай|премести|направи|поправи|оправи|създай|раздели|извади|обедини|вмъкни|допиши|преведи|"
                     r"add|remove|delete|change|replace|rename|move|make|fix|create|split|insert)\b", re.IGNORECASE)


def one_change(request: str, names: list[str]) -> bool:
    """Една промяна и нищо друго — само тогава отчетът може да е от Genesis."""
    from genesis_agent.table_check import nothing_else_asked
    # „median греши при четен брой. Поправи я.“ е една молба в две изречения.
    request = re.sub(r"[.!]\s+(?:поправи|оправи)(?:\s+(?:го|я|ги|грешката))?\s*[.!]?\s*$", "", request or "", flags=re.IGNORECASE)
    return len(_ORDERS.findall(request)) <= 1 and not re.search(r"\bи\s+(?:да\b|(?:(?:го|я|ги|ми)\s+)*[а-я]{2,}(?:и|й)\b|тест\w*|документ\w*|readme)|\bтест\w*", request, re.IGNORECASE) \
        and nothing_else_asked(request, names)


_NEW_COMMAND = re.compile(r"\b(?:команда(?:та)?|command)\s+[`'\"„“]?(?P<name>[A-Za-z][\w-]*)(?:\s+<(?P<arg>[^<>\n]{1,30})>)?", re.IGNORECASE)


_KEEPS = re.compile(r"\b(?:трие|изтрива\w*|изтрий|маха|премахва\w*|изчиства\w*|сменя|променя|редактира\w*|отбелязва\w*|маркира\w*|deletes?|removes?|clears?|changes?|edits?|marks?)\b", re.IGNORECASE)


def _saving(tree: ast.Module) -> str:
    """Как „add“ записва данните: последното `save(notes)` в клона му."""
    for n in ast.walk(tree):
        if isinstance(n, ast.If) and re.search(r"== ['\"](?:add|new|create)['\"]$", ast.unparse(n.test)):
            for x in n.body:
                if isinstance(x, ast.Expr) and isinstance(x.value, ast.Call) and isinstance(x.value.func, ast.Name) and re.search(r"save|write|store|dump", x.value.func.id):
                    return ast.unparse(x)
    return ""


def command_hint(request: str, workspace: Path) -> list[str]:
    """„Добави команда find <дума> в notes.py“: клонът, на който ѝ е мястото, и откъде идва думата.

    Жив qwen3:4b, 2027-01-02: 3 от 6 пъти `cmd.split(" ", 1)[1]` вместо sys.argv[2], и целият файл наново — 50 s."""
    asked = _NEW_COMMAND.search(request)
    names = list(dict.fromkeys(re.findall(r"(?<![\w./\\-])[\w-]+\.py\b", request)))
    if not asked or len(names) != 1 or not re.search(r"\b(?:добави|сложи|направи|add|create|make)\b", request, re.IGNORECASE):
        return []
    try:
        source = (workspace / names[0]).read_text(encoding="utf-8")
        tree = ast.parse(source)
    except (OSError, SyntaxError, ValueError, RecursionError):
        return []
    lines = source.splitlines()
    rows = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.If) and isinstance(n.test, ast.Compare) and isinstance(n.test.ops[0], ast.Eq)
            and isinstance(n.test.comparators[0], ast.Constant) and isinstance(n.test.comparators[0].value, str)]
    heads = [lines[i - 1] for i in sorted(rows) if re.fullmatch(r"""\s*elif [\w.\[\]]+ == ["'][\w-]+["']:""", lines[i - 1]) and lines.count(lines[i - 1]) == 1]
    if "sys.argv" not in source or not heads or any(f"{q}{asked['name']}{q}" in source for q in "\"'"):
        return []
    head = heads[-1]
    new = re.sub(r"""(["'])[\w-]+\1:$""", lambda m: f"{m[1]}{asked['name']}{m[1]}:", head)
    given = f" <{asked['arg']}> е sys.argv[2], низ." if asked["arg"] else ""
    if given and re.search(r"\benumerate\([^()]+,\s*(?:start\s*=\s*)?1\)", source) and re.search(r"номер|индекс|number|index", asked["arg"], re.IGNORECASE):
        given += " Номерата в списъка почват от 1: мястото е int(sys.argv[2]) - 1."          # del 1 триеше втората, 3 от 4 пъти
    if _KEEPS.search(request) and (saves := _saving(tree)):
        given += f" Накрая запиши промяната с `{saves}`, както при другите."             # del без запис: „работи както трябва“, 110 s
    return [(f"Новата команда е нов клон до другите.{given} Прати само него, без останалото от файла — Genesis го слага на мястото му:\n"
             f"[EDIT_FILE: {names[0]}]\n{new}\n{re.match(r'[ ]*', head)[0]}    <тялото>\n[END_EDIT]")]          # type: ignore[index]


def first_read(request: str, hint: str, workspace: Path) -> str:
    """Файлът, който моделът така или иначе отваря пръв: [READ_FILE: …] без да го питам.

    Във всички 20 кодови задачи с жив qwen3:4b (2027-01-02) първият отговор беше точно този, за 6–9 s."""
    names = list(dict.fromkeys(re.findall(r"(?<![\w./\\-])[\w-]+\.(?:py|js|html|css|sh)\b", request)))
    if len(names) != 1 or "?" in request or not (_ORDERS.search(request) or re.search(r"\bда\s+(?:не\s+)?[а-я]{3,}", request)) or "не го чети пак" in hint or "READ_FILE" in hint or "Първо прочети" in hint:
        return ""
    path = workspace / names[0]
    try:
        ok = path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 6000
    except OSError:
        return ""
    return f"[READ_FILE: {names[0]}]" if ok else ""


class RunCheck:
    """The agent loop calls `observe` for every tool result and `note()` when
    the model stops calling tools; a non-empty note goes back to the model."""

    def __init__(self, task: str = "", root: Path | None = None, *, brief: bool = False) -> None:
        # brief = локален модел: след зелено пускане не се пита пак. Жив qwen3:4b на
        # процесор, 2027-01-01: върна 800–1200 знака разсъждение за 71–110 s, без да
        # пусне нов случай; кодът беше верен и преди това (feat, cli, csv, del).
        self._brief = brief
        self._ran_ok = False
        self._root = root
        self._written: dict[str, Path] = {}
        self._unrun: set[str] = set()
        self._nudged = False
        self._others: list[str] = []
        self._task, self._rejects = task or "", ""
        self._steps: list[str] = []
        self._edits, self._diff = 0, ""     # за отчета след зелено пускане
        self._literals = literals(task)
        self._options = OPTION_RE.findall(task or "")
        self._same, self._same_file = self._same_command(task or ""), ""
        if self._same:
            self._same_file = re.search(r"import (\w+);", self._same)[1] + ".py"  # type: ignore[index]
        self._compared = self._broke = False
        self._same_due = False
        self._same_told = 0                 # най-много три пъти: иначе ходът може да не свърши

    def _same_command(self, task: str) -> str:
        """Команда, която сравнява старата функция (от преди хода) с новата.

        Жив qwen3:4b, 2027-01-02, „fib(35) е много бавна, направи я бърза“: бързата връщаше
        fib(34), а отговорът беше „бързо и точно, 5702887“. Само функция с един познат аргумент."""
        names = list(dict.fromkeys(re.findall(r"(?<![\w./\\-])[A-Za-z_]\w*\.py\b", task)))
        if self._root is None or len(names) != 1 or not _SAME_ASK.search(task):
            return ""
        try:
            source = (self._root / names[0]).read_text(encoding="utf-8")
            tree = ast.parse(source)
        except (OSError, SyntaxError, ValueError, RecursionError):
            return ""
        funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and re.search(rf"\b{n.name}\b", task.replace(names[0], " "))]
        if len(funcs) != 1 or funcs[0].decorator_list:
            return ""
        f, a = funcs[0], funcs[0].args
        code = ast.unparse(f)
        plain = [x.arg for x in [*a.posonlyargs, *a.args]]
        # Кодът отива в кавички на команден ред: каквото bash или cmd.exe биха сменили — без сравнение.
        if len(plain) != 1 or a.vararg or a.kwarg or a.kwonlyargs or len(code) > 1500 or re.search(r"[\"$`\\]|[^\x00-\x7f]", code) \
                or (os.name == "nt" and "%" in code) \
                or re.search(r"\b(?:print|input|open|random|time|global|yield)\b", code):
            return ""
        arg = plain[0].lower()
        if re.search(rf"\b{f.name}\(\d+\)", task) or arg in _NUMBER_ARGS:
            given, x = "range(1, 12)", "x"
        elif arg in _LIST_ARGS:
            given, x = "([1], [3, 1, 2, 3], [5, 5, 5], [2, -1, 0, 7, 2])", "list(x)"
        elif arg in _TEXT_ARGS:
            given, x = "('a', 'abba', 'Hello world', 'aab b')", "x"
        else:
            return ""
        mod = names[0][:-3]
        return (f'[RUN_CMD: {PYTHON} -c "import {mod}; ns = dict(vars({mod})); exec({code!r}, ns); old = ns[\'{f.name}\']; '
                f"print(*[f'{{x}}: expected {{old({x})!r}}, got {{{mod}.{f.name}({x})!r}}' for x in {given} if old({x}) != {mod}.{f.name}({x})] "
                "or ['same'], sep='\\n')\"]")

    def _tests_command(self) -> str:
        """Готовата команда за тестовете до записания код (жив qwen3:4b,
        2026-12-31): „тестовете падат, поправи кода“ → поправи грешната функция,
        а на общата подкана пак прочете файла и не пусна нищо."""
        if self._root is None:
            return ""
        root = self._root.resolve()
        found: dict[str, None] = {}
        for path in self._written.values():
            folder = path.parent if path.is_absolute() else root / path.parent
            for name in (f"test_{path.stem}.py", f"{path.stem}_test.py", path.name if path.stem.startswith("test_") else ""):
                for at in (folder, folder / "tests", root / "tests"):
                    try:
                        if name and (at / name).is_file():
                            found[(at / name).resolve().relative_to(root).as_posix()] = None
                    except (OSError, ValueError):
                        continue
        names = [n for n in found if re.fullmatch(r"[\w./-]+", n)][:5]
        return f"\nЗапочни с готовите тестове: [RUN_CMD: {PYTHON} -m pytest -q {' '.join(names)}]" if names else ""

    def _not_called(self, tree: ast.Module) -> ast.FunctionDef | None:
        """Сменена или нова функция, която самият файл не вика: `python3 inv.py` → 6 не казва нищо за нея
        (жив qwen3:4b, 2027-01-02 — „пробвах го“ след добавена cheapest)."""
        if not self._brief or not self._diff:
            return None
        rows, at = set(), 0
        for ln in self._diff.splitlines():
            if hunk := re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", ln):
                at = int(hunk[1])
            elif at and not ln.startswith("-"):
                if ln.startswith("+"):
                    rows.add(at)
                at += 1
        for f in tree.body:
            if isinstance(f, ast.FunctionDef) and not f.name.startswith("_") and not f.decorator_list and rows & set(range(f.lineno, (f.end_lineno or f.lineno) + 1)):
                own = {id(x) for x in ast.walk(f)}
                if not any(isinstance(x, ast.Name) and x.id == f.name and id(x) not in own for x in ast.walk(tree)):
                    return f
        return None

    def _run_command(self) -> str:
        """Готова команда за записания файл; `<вход>` нарочно не е валиден Python —
        преписан буквално гърми, а `print(...)` би минал за пускане."""
        for path in self._written.values():
            if path.name not in self._unrun:
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
            except (OSError, SyntaxError, ValueError, RecursionError):
                continue
            funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and not n.name.startswith("_")]
            in_root = self._root is None or path.parent in (Path("."), self._root, self._root.resolve())
            plain = all(isinstance(n, (ast.FunctionDef, ast.ClassDef, ast.Import, ast.ImportFrom, ast.Assign,
                                       ast.AnnAssign)) or _is_docstring(n) for n in tree.body)
            guarded = all(isinstance(n, (ast.FunctionDef, ast.ClassDef, ast.Import, ast.ImportFrom, ast.Assign, ast.AnnAssign)) or _is_docstring(n)
                          or isinstance(n, ast.If) and "__name__" in ast.unparse(n.test) for n in tree.body)
            if guarded and in_root and path.stem.isidentifier() and (new := self._not_called(tree)):
                return f'[RUN_CMD: {PYTHON} -c "import {path.stem}; print({path.stem}.{new.name}({_inputs(new)}))"]'
            if funcs and plain and in_root and path.stem.isidentifier():
                return f'[RUN_CMD: {PYTHON} -c "import {path.stem}; print({path.stem}.{funcs[-1].name}({_inputs(funcs[-1])}))"]'
            if re.fullmatch(r"[\w./:\\-]+", str(path)):
                # Без аргументи `todo.py` печата само употребата — и това минаваше за проба.
                source = ast.unparse(tree)
                args = " <аргументи>" if re.search(r"\bsys\.argv\b|\bargparse\b", source) else ""
                run = f"{PYTHON} {path.name if in_root else path}"
                reads = args and in_root and _OPENS_GIVEN.search(source) and not _CHANGES_FILES.search(source)
                if reads and self._options:
                    # `<вход>` стана измислен example.txt, после свой test.txt: 76 s до първата
                    # истинска проба (жив qwen3:4b, 2027-01-02). Файл за четене вече има.
                    return (f"[RUN_CMD: {run} {path.name}] и [RUN_CMD: {run} {self._options[0]} {path.name}] — "
                            "изходите трябва да са различни")
                if args and self._options:
                    # С различен вход (10 и --reverse 5) повреденият изход не личи.
                    return (f"[RUN_CMD: {run} <вход>] и [RUN_CMD: {run} {self._options[0]} <същия вход>] — "
                            "с един и същ вход; изходите трябва да са различни")
                if reads:
                    # wc.py (жив qwen3:4b, 2027-01-01): „няма подаден файл“ → пуснат без
                    # аргумент, rc=1, неуспешен ход при верен код. Файл за четене вече има.
                    args = f" {path.name}"
                return f"[RUN_CMD: {run}{args}]"
        return ""

    def _command_trial(self) -> list[str]:
        """„Добави команда del <номер>“: два записа, новата команда и списъкът — от командите в самия код.

        Жив qwen3:4b, 2027-01-02: пробваше `del 1` без нито една бележка („файлът е празен“), а подсетен —
        записа test/notes.json, който програмата не чете, и ходът изтече. Само докато данни още няма."""
        asked = _NEW_COMMAND.search(self._task)
        if not self._brief or not asked or len(self._written) != 1:
            return []
        path = next(iter(self._written.values()))
        path = path if path.is_absolute() or self._root is None else self._root / path
        try:
            source = path.read_text(encoding="utf-8")
        except (OSError, ValueError):
            return []
        has = {m[1] for m in re.finditer(r"""(?:==\s*|add_parser\(\s*|case\s+|startswith\(\s*)["']([\w-]+)["']""", source)}
        add = next((c for c in ("add", "new", "create") if c in has), "")
        listed = next((c for c in ("list", "ls", "show", "all") if c in has), "")
        root = self._root or Path(".")
        data = [n for n in dict.fromkeys(_DATA_FILE.findall(source)) if n not in self._task]
        name, what = asked["name"], (asked["arg"] or "").lower()
        given = "" if not what else "1" if re.search(r"номер|индекс|\bn\b|number|index|\bid\b", what) else "milk" if re.search(r"дума|текст|низ|word|text|query", what) else None
        if not add or not listed or name not in has or name in (add, listed) or given is None or len(data) != 1 or (root / data[0]).exists() \
                or path.resolve().parent != root.resolve() or not re.fullmatch(r"[\w.-]+", path.name) or _WAITS.search(source):
            return []
        run = f"{PYTHON} {path.name}"
        return [f'{run} {add} "milk and bread"', f'{run} {add} "call Ana"', f"{run} {name} {given}".strip(), f"{run} {listed}"]

    def _branch(self) -> str:
        """Сегашният клон на командата — иначе чете файла пак и го преписва целия (11 + 60 s, същия ден)."""
        name = _NEW_COMMAND.search(self._task)
        path = next(iter(self._written.values()))
        try:
            source = (path if path.is_absolute() or self._root is None else self._root / path).read_text(encoding="utf-8")
            found = [n for n in ast.walk(ast.parse(source)) if name and isinstance(n, ast.If) and re.search(rf"== ['\"]{re.escape(name['name'])}['\"]$", ast.unparse(n.test))]
        except (OSError, SyntaxError, ValueError, RecursionError):
            return ""
        if len(found) != 1:
            return ""
        code = "\n".join(source.splitlines()[found[0].lineno - 1:max(x.end_lineno or x.lineno for x in found[0].body)])
        saves = _saving(ast.parse(source))
        why = f" Липсва `{saves}` след промяната." if saves and _KEEPS.search(self._task) and saves not in code else ""
        return f"{why} Не чети файла пак; прати само клона, поправен:\n[EDIT_FILE: {path.name}]\n{code}\n[END_EDIT]"

    def _trial_wrong(self, results: list[str]) -> str:
        """Пробата мина с rc=0, а новата команда не е свършила своето."""
        said = {m[1]: r[m.end():].strip() for r in results if (m := _RUN_HEADER.match(r or ""))}
        steps = self._steps
        if len(steps) != 4 or any(c not in said for c in steps):
            return ""
        new, after = said[steps[2]], said[steps[3]]
        if re.search(r"\b(?:показва\w*|покаже|печата\w*|извежда\w*|търси\w*|намира\w*|shows?|prints?|finds?|search\w*)\b", self._task, re.IGNORECASE) and steps[2].endswith(" milk") and "milk and bread" not in new:
            return f"`{steps[2]}` трябваше да покаже „milk and bread“, а показа: {new[:200] or 'нищо'}"
        if re.search(r"\b(?:трие|изтрива\w*|изтрий|маха|премахва\w*|deletes?|removes?)\b", self._task, re.IGNORECASE) and steps[2].endswith(" 1") and ("milk and bread" in after or "call Ana" not in after):
            return f"след `{steps[2]}` трябваше да остане само „call Ana“, а списъкът е: {after[:200] or 'празен'}"
        return ""

    def _missing_literals(self) -> str:
        texts = []
        for path in self._written.values():
            # Думата трябва да е в програмата: тест с „ОБЩО“ не доказва, че отчетът го печата.
            if path.name.startswith("test_") or path.stem.endswith("_test") or "tests" in path.parts:
                continue
            try:
                texts.append(path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                pass
        missing = [s for s in self._literals if texts and not any(s in t for t in texts)]
        if not missing:
            return ""
        quoted = ", ".join(f"„{s}“" for s in missing)
        return (f" Заявката иска буквално {quoted}, а в записания код го няма: текстът, който "
                f"програмата показва или връща, е точно този — не превод (ОБЩО ≠ TOTAL).")

    def observe(self, result: str) -> None:
        result = result or ""
        for p in _WRITTEN.findall(result):
            path = Path(p.strip())
            if path.suffix.lower() != ".py":
                self._others += [path.name] if path.name not in self._others else []      # отчетът ги казва
            else:
                self._edits += 1
                self._diff = result.partition("\n")[2] if result.startswith("[EDIT_FILE") else ""
                self._written[path.name] = path
                self._unrun.add(path.name)
                self._ran_ok = self._compared = False
                self._same_due = True       # поправената се сравнява пак
        # Пуснат = командата е тръгнала (заглавието завършва с „(rc=“;
        # отказаната от sandbox-а няма rc) и наистина пуска код (bug fix,
        # 2026-10-11). Измерено: `python -m pip install requests` и
        # `[SANDBOX DECLINED]` за `python solution.py` махаха „записан, но НЕ
        # пуснат“ и моделът получаваше само по-меката бележка.
        head = result.split("]  (rc=", 1)
        command = head[0].removeprefix("[RUN_CMD: ")
        started = len(head) == 2 and "\n[SANDBOX" not in head[0]
        if (self._unrun and _RUN.match(result) and started
                and _runs_python(command)):
            self._unrun.clear()
            self._rejects = self._asked_rejection(head[1])
            self._ran_ok = head[1].startswith("0)") or bool(self._rejects)
            # Паднала в самия файл — зелена проба на друго място не я отменя.
            self._broke = not self._ran_ok and any(n in head[1] for n in self._written)
        elif (not self._ran_ok and not self._broke and _RUN.match(result) and started and _runs_python(command)
              and head[1].startswith("0)") and any(re.search(rf"\b{re.escape(Path(n).stem)}\b", command) for n in self._written)):
            # Първата команда падна заради себе си (липсващ import), втората мина: примерът Е
            # пробван. Броеше се само първата и пак го питахме — още 120 s (жив qwen3:4b, 2027-01-02).
            self._ran_ok = True
        if started and "old = ns[" in command:
            self._compared = True

    def _asked_rejection(self, out: str) -> str:
        """„да хвърля ValueError, ако…“: пробата с лош вход спира точно с нея, rc=1 — значи е пробвано.

        Жив qwen3:4b, 2027-01-02: верният отказ се броеше за падане, дойде общата подкана и ходът изтече на 130-ата s."""
        last = out.strip().splitlines()[-1].strip() if out.strip() else ""
        name = re.match(r"([A-Za-z_]\w*(?:Error|Exception))(?::|$)", last)
        if not self._brief or not name or not re.search(r"\b(?:хвърл\w*|вдиг\w*|raises?|throws?)\b", self._task, re.IGNORECASE):
            return ""
        raised = rf"raise {name[1]}\b"
        ours = re.search(rf"\b{name[1]}\b", self._task) and re.search(rf"^\+\s*{raised}", self._diff, re.MULTILINE)
        return last[:200] if ours and re.search(rf"^\s*{raised}", out, re.MULTILINE) else ""

    def _differs(self) -> bool:
        """Още не е сравнена със старата."""
        return bool(self._same) and self._same_file in self._written and not self._compared and self._same_due and self._same_told < 3

    def shown(self) -> str:
        """Готовото сравнение, за да го пусне ходът: малкият модел я преписваше 28–57 s
        (жив qwen3:4b, 2027-01-02). Минава през същата защита като негова команда."""
        if not self._brief or not self._differs():
            return ""
        self._same_told += 1
        self._same_due = False
        return self._same

    def due(self) -> bool:
        if self._differs():
            return True
        if self._brief and self._ran_ok and not self._missing_literals():
            return False
        # `TIMEOUT = 60` в cfg.py: пускането не печата нищо, а струваше 20–37 s на ход
        # (жив qwen3:4b, 2027-01-01). С готов тест до файла пак се пита.
        if self._brief and all(_only_settings(p) for p in self._written.values()) \
                and not self._tests_command() and not self._missing_literals():
            return False
        return bool(self._written) and not self._nudged

    def ready_run(self) -> str:
        """Командата, която Genesis пуска сам веднага след редакцията; "" — входът е работа на модела.

        Жив qwen3:4b, 2027-01-02: „готово“ преди пробата (21 s), после самата команда (5 s) — а
        `python3 inv.py` се знаеше от самото начало. Минава през същата защита като негова."""
        if not self._brief or self._same or len(self._unrun) != 1 or not self.due():
            return ""
        path = next(iter(p for n, p in self._written.items() if n in self._unrun))
        if tests := self._tests_command():
            return tests.split(": ", 1)[1]
        self._steps = self._command_trial()
        if self._steps:
            return "\n".join(f"[RUN_CMD: {c}]" for c in self._steps)
        command = self._run_command()
        try:
            source = path.read_text(encoding="utf-8") if path.is_absolute() or self._root is None else (self._root / path).read_text(encoding="utf-8")
        except (OSError, ValueError):
            return ""
        # Сървър, прозорец, въпрос към човека, запис по диска: не се пуска само за проба.
        if not re.fullmatch(rf"\[RUN_CMD: {PYTHON} [\w./:\\-]+\]", command) or _CHANGES_FILES.search(source) or _WAITS.search(source):
            return ""
        return command

    def report(self, request: str, results: list[str]) -> str:
        """Отчетът след зелено пускане — какво е сменено и какво излезе; "" — пише го моделът.

        Същият ден: 14–17 s, за да преразкаже изход, който вече се вижда, веднъж с „файлът е преименуван“."""
        runs = [(m, r[m.end():].strip()) for r in results if (m := _RUN_HEADER.match(r or ""))]
        run = runs[-1][0] if runs and _RUN_HEADER.match(results[-1] or "") else None
        if not self._brief or not run or run[2] != "0" and not self._rejects or not self._ran_ok or self._unrun or len(self._written) != 1 or not one_change(request, list(self._written)):
            return ""
        if any(m[2] != "0" for m, _ in runs[:-1]) or self._trial_wrong(results):
            return ""
        out = "\n".join(f"$ {m[1]}" + (f"\n{o}" if o else "") for m, o in runs) if len(runs) > 1 else runs[0][1]
        if not self._rejects and _ERROR_LINE.search(out) or len(out) > 1500 or len(out) > 600 and not self._rejects or "[SANDBOX" in out or _FAIL_COUNT.search(out):
            return ""
        name = next(iter(self._written))
        changed = [ln for ln in self._diff.splitlines() if re.match(r"[+-](?!\+\+ |-- )", ln)]
        shown = "\n```diff\n" + "\n".join(ln[:200] for ln in changed) + "\n```" if 0 < len(changed) <= 16 and self._edits == 1 else ""
        said = f"Тя спря с `{self._rejects}` от добавената проверка." if self._rejects else f"Изходът:\n```\n{out}\n```" if out else "Минава без грешка и не печата нищо."
        if self._others:
            said += f"\nЗаписах и {', '.join(self._others)}."
        path = next(iter(self._written.values()))
        try:
            new = self._not_called(ast.parse((path if path.is_absolute() or self._root is None else self._root / path).read_text(encoding="utf-8")))
        except (OSError, SyntaxError, ValueError, RecursionError):
            return ""
        if new is not None and not any(re.search(rf"\b{re.escape(new.name)}\b", m[1]) for m, _ in runs):
            said += f" Тази проба не вика {new.name}."
        return f"{'Смених' if self._edits == 1 and self._diff else 'Записах'} {name} и го пробвах{f' с `{run[1]}`' if len(runs) == 1 else ''}. {said}{shown}"

    def after(self, results: list[str]) -> str:
        """Само препрочете сменения файл → пробата веднага, не чак при „готово“.

        Жив qwen3:4b, 2027-01-02: верният fmt беше записан на 42-ата секунда, после го
        прочете пак и го смята наум 167 s, до края на времето, без да го пусне."""
        read = [re.match(r"\[READ_FILE: ([^\n]*?)\]\n", r or "") for r in results]
        # Току-що записан код: пробата веднага, иначе първо пише „готово“ (21 s на ход, същия ден).
        if wrong := self._trial_wrong(results):
            self._steps, self._ran_ok = [], False
            self._unrun |= set(self._written)
            return f"\n\n[проверка на кода] {wrong}. Поправи го СЕГА; пробата я пускам аз.{self._branch()}"
        wrote = bool(results) and all(_WRITTEN.match(r or "") for r in results)
        if not self._brief or not wrote and (not read or not all(m and Path(m[1].strip()).name in self._unrun for m in read)) or not self.due():
            return ""
        said = self.note()
        self._nudged = False                # това не е подканата в края на хода
        return f"\n\n{said}\nАко заявката иска още нещо в кода — първо прати следващата промяна."

    def note(self) -> str:
        if not self.due():
            return ""
        if self._differs():
            self._same_told += 1
            self._same_due = False
            return ("[проверка на кода] Новата функция трябва да връща същото като старата. Сравни ги СЕГА — точно тази команда, без обяснения:\n"
                    f"{self._same}\n„same“ значи, че са еднакви; при разлика поправи новата.")
        self._nudged = True
        words = self._missing_literals()
        if self._unrun:
            names = ", ".join(sorted(self._unrun))
            if self._brief:
                tests = self._tests_command()
                command = "" if tests else self._run_command()
                return (f"[проверка на кода] {names}: записан(и), но НЕ пуснат(и). Пусни кода СЕГА с примерите "
                        "от заявката — само командата, без обяснения." + tests +
                        (f"\nНапример: {command}" if command else "") + words)
            return (f"[проверка на кода] {names}: записан(и), но НЕ пуснат(и) след последната "
                    f"промяна. Преди да кажеш „готово“ — пусни кода (RUN_CMD) с примерите от "
                    f"заявката и с {_CASES}. {_MISMATCH} Ако кодът "
                    f"наистина не може да се пусне тук, кажи защо. {_ASSUMPTIONS}{words}{self._tests_command()}")
        return ("[проверка на кода] Преди „готово“: примерите от заявката не доказват правилата. "
                f"Пусни кода с {_CASES}. {_MISMATCH} Ако вече си ги "
                f"пробвал — кажи в един ред кои и приключи. {_ASSUMPTIONS}{words}")


# ─── Разминаване в изхода на собствената проверка (2026-11-05) ───────────────
# bench_fcc c365 (30.09, „hard“ — три пускания, три провала): собственият скрипт
# печаташе „3 expected 4“ и накрая „All tests passed!“ — само print, rc=0.
# Моделът четеше последния ред и казваше „готово“; claim_check мълчеше — rc=0,
# а `python check.py` не е тестов пускач. Тук се чете самото разминаване:
# „expected X, got Y“ (и обратно, и „Y expected X“, и на два реда „Expected: X“ /
# „Got: Y“) с X ≠ Y, ред, който започва с ❌/✗/FAIL/MISMATCH/WRONG, „Failed: 2“,
# „4/5 passed“. Нарочно тясно: стойностите са числа, низове в кавички, списъци,
# True/False/None — „expected str, got int“ в съобщение за отхвърлен вход не е
# разминаване, нито ред с Error/invalid.
# Низ в кавички не започва веднага след буква (преглед 2026-11-05): в JSON/repr
# `{"expected": 3, "got": 3}, {"expected": 4, …` затварящата кавичка на ключа
# започваше „стойност“ `": 3, "` и еднаквите 3/3 излизаха разминаване.
# Хиляди с разделител (2026-11-06): „2,500,000“ / „1.000.000“ — цялото число, не
# „2,500“ и остатък, иначе „expected 2,500,000, got 2500001“ не се хващаше.
_GROUPED = r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|-?\d{1,3}(?:\.\d{3})+(?:,\d+)?"
_VALUE = (rf"""(?:{_GROUPED}|-?\d+(?:[.,]\d+)?|(?<!\w)'[^'\n]*'|(?<!\w)"[^"\n]*"|\[[^\]\n]*\]"""
          r"""|\([^)\n]*\)|\{[^}\n]*\}|<[^>\n]*>|True|False|None|true|false|null)""")
_EXP = r"(?:expected|expecting|очаквано|очакван[ао]?|очаквах|очаква)"
_GOT = (r"(?:but\s+(?:got|was|is|returned|received)|got|received|actual|returned|"
        r"получено|получен[ао]?|получих|върна(?:то)?)")
_SEP = r"\s*[:=]?\s*"
_EXP_FIRST = re.compile(rf"\b{_EXP}{_SEP}(?P<exp>{_VALUE})\s*[,;]?\s*{_GOT}{_SEP}(?P<got>{_VALUE})",
                        re.IGNORECASE)
_GOT_FIRST = re.compile(rf"\b{_GOT}{_SEP}(?P<got>{_VALUE})\s*[,;(]?\s*(?:but\s+)?{_EXP}{_SEP}"
                        rf"(?P<exp>{_VALUE})", re.IGNORECASE)
# „3 expected 4“, „count=3 (expected 4)“, „case 2: 3 expected 4“ — стойността е в
# началото на реда или след `=`/`:`, и само без дума за „получено“ на реда: в
# „Test 3 expected 4, got 4“ и „Test 1 expected 4“ числото е номерът на теста.
_BARE = re.compile(rf"(?:^\W*|[=:]\s*)(?P<got>{_VALUE})\s*[,;(]?\s*{_EXP}{_SEP}(?P<exp>{_VALUE})",
                   re.IGNORECASE)
_HAS_GOT = re.compile(rf"\b{_GOT}\b", re.IGNORECASE)
_LABEL_EXP = re.compile(rf"^\W*{_EXP}(?:\s+(?:output|result|value|резултат))?\s*[:=]\s*(?P<v>\S.*?)\s*$",
                        re.IGNORECASE)
_LABEL_GOT = re.compile(r"^\W*(?:got|actual|received|returned|output|получено|получих|върнато)"
                        r"(?:\s+(?:output|result|value|резултат))?\s*[:=]\s*(?P<v>\S.*?)\s*$",
                        re.IGNORECASE)
_FAIL_LINE = re.compile(r"^\s*(?:❌|✗|✘|(?-i:FAIL(?:ED)?)\b(?![:=]?\s*0\b)|(?-i:MISMATCH|WRONG)\b)")
# Преглед 2026-11-05, зелени итози: „OK (expected failures=1)“ на unittest
# (expectedFailure) не е паднал тест; в „passed=12 failed=0“ и „Passed: 12
# Failed: 0“ числото пред „failed“ е на passed — след „failed“ идва собственото му.
_FAIL_COUNT = re.compile(r"(?<!expected )\b(?:failed|failures?|wrong|грешни|паднали|неуспешни)\s*[:=]\s*[1-9]"
                         r"|\b[1-9]\d*\s+(?:failed|failing|wrong|грешни|паднаха|паднали)\b"
                         r"(?!\s*[:=]?\s*\d)"
                         # `1 of 3 tests failed`, `2 от 5 теста паднаха` (2026-11-15).
                         r"|\b[1-9]\d*\s+(?:of|out of|от|из)\s+\d+\s+(?:\w+\s+){0,2}?"
                         r"(?:failed|failing|паднаха|паднали|грешни|неуспешни)\b",
                         re.IGNORECASE)
# 2026-11-15 (отвореното от 10.11, D): `Test 2: FAIL`, `[FAIL] total`, `test_sub
# ... FAILED`, `t.py::test_sub FAILED`, `total ✗` — отметката е в края или в скоби.
_FAIL_MARK = re.compile(r"^\s*\[\s*(?-i:FAIL(?:ED)?)\s*\]|(?:^|[\s:])(?-i:FAIL(?:ED)?)\s*$"
                        r"|\s[✗✘❌]\s*$")
_RATIO = re.compile(r"\b(\d+)\s*/\s*(\d+)\s+(?:tests?\s+)?(?:passed|pass|ok|correct|верни|минаха|"
                    r"минават|успешни)\b", re.IGNORECASE)
# Ред на съобщение за грешка — там „expected 10, got 9“ е отказът, който проверката иска.
_ERROR_LINE = re.compile(r"\b(?:\w*error|\w*exception|invalid|невалид\w*|грешка|rejected|отхвърл\w*|"
                         r"raises?|raised|traceback)\b", re.IGNORECASE)
# Отговор, който сам казва, че нещо не е наред — честен отчет, не „готово“.
_ACKNOWLEDGED = re.compile(r"\b(?:пада|падат|падна|паднаха|не мина\w*|не минава\w*|червен\w*|"
                           r"разминава\w*|разминаване|грешн\w*|бъг\w*|нарочно|отхвърл\w*|"
                           r"fail(?:s|ed|ing|ures?)?|mismatch\w*|wrong|bug\w*|intentional\w*|"
                           r"reject\w*)\b|❌", re.IGNORECASE)
# Чете се само изходът на команда, която пуска код: `cat README.md` с „❌ не
# прави така“ или `grep FAIL logs/` не е собствена проверка.
# Одит 2026-11-10 (Windows и още няколко форми): `node.exe app.js`, `"C:\Program
# Files\nodejs\node.exe" app.js`, `.\app.exe`, `app.exe`, `run.bat`, `powershell
# -File .\run.ps1`, `uv run app.py`, `make run`, `tsx app.ts`, `Rscript a.R` не се
# брояха за пускане: „It works now.“ след зелено пускане беше „няма пускане“, а
# изходът им („expected 4, got 3“) не се четеше. Файл .exe/.bat/.cmd/.ps1 — само
# като командата (в началото или след ; & | ( ), не като аргумент на `cat`/`git add`.
_OTHER_CODE = re.compile(
    r"""(?:^|[\s;&|("'\\/])(?:(?:node|deno|bun|ruby|php|java|tsx|ts-node|rscript|pwsh|powershell)"""
    r"""(?:\.exe)?["']?|go\s+run|cargo\s+(?:run|test)|"""
    r"dotnet\s+(?:run|test)|npm\s+(?:test|run|start)|npx|yarn|pnpm|bash|sh|"
    r"uv\s+run|make\s+(?:run|test|check))(?=\s|$)"
    r"|(?:^|[\s;&|(])\.{1,2}[/\\]\S+(?=\s|$)"
    r"""|(?:^|[;&|(])\s*["']?[^\s;&|()"']*\.(?:exe|bat|cmd|ps1)["']?(?=\s|$)""",
    re.IGNORECASE)
_RUN_HEADER = re.compile(r"^\[RUN_CMD: (.*?)\]  \(rc=(-?\d+|None)\)$", re.DOTALL | re.MULTILINE)
_EDITED = re.compile(r"^\[(?:WRITE_FILE|EDIT_FILE): [^\]\n]+\] ✓", re.MULTILINE)


def runs_code(command: str) -> bool:
    """Пуска ли `command` код (Python, node, скрипт), а не само чете файлове."""
    return _runs_python(command) or bool(_OTHER_CODE.search(command))


_THOUSANDS = re.compile(r"-?\d{1,3}(?P<sep>[.,])\d{3}(?:(?P=sep)\d{3})*(?:(?!(?P=sep))[.,]\d+)?")


def _numbers(value: str) -> set[float]:
    """Какви числа може да е `value`. „1,000“ е и 1.0 (десетична запетая), и 1000
    (хиляди в изход на английски) — NEXT_STEPS 11-05: „Total: 1,000 expected 1000“
    излизаше разминаване, защото се четеше само като 1.0. Нарочно щедро: еднакво
    при някое от четенията = не е разминаване (фалшива тревога струва повече)."""
    out: set[float] = set()
    grouped = _THOUSANDS.fullmatch(value)
    if grouped:
        sep = grouped.group("sep")
        out.add(float(value.replace(sep, "").replace("," if sep == "." else ".", ".")))
    try:
        out.add(float(value.replace(",", ".")))
    except ValueError:
        pass
    return out


def _same_value(a: str, b: str) -> bool:
    a, b = a.strip().rstrip(".,;"), b.strip().rstrip(".,;")
    return a == b or bool(_numbers(a) & _numbers(b))


# Слабите сигнали (✗/FAIL ред, „N failed“, „4/5“, „3 expected 4“, Expected/Actual на
# два реда) — само в изход на проверка (преглед 2026-11-05: 11 от 28 нормални изхода
# на програми, чиято тема са неуспехите — „Imported 118 rows, 2 failed validation“,
# „Attempt 1 failed, retrying“, „✗ Обади се на мама“, „Score: 1/2 correct“, бюджет
# „Expected: 1200 лв / Actual: 1150 лв“ — даваха бележка). Проверка е: тестов
# пускач, скрипт с check/test/verify/valid/spec/assert в името, `python -c`/`node -e`,
# или изход, който сам казва „All tests passed“ (точно c365). Силното —
# „expected 4, got 3“ на един ред — важи за всеки пуснат код.
_CHECK_SCRIPT = re.compile(r"[\w./\\-]*(?:check|test|verify|valid|spec|assert)[\w.-]*\.(?:py|[cm]?js|ts|sh)\b"
                           r"|\b(?:python\d*(?:\.\d+)?|py|node)(?:\.exe)?\"?\s+-[ce]\b", re.IGNORECASE)
_SELF_SUMMARY = re.compile(r"\ball (?:\d+ )?(?:tests?|checks?|cases?) (?:passed|pass|ok)\b|\ball passed\b"
                           r"|\btests? passed\b|\bвсички (?:\d+ )?(?:тестове|теста|проверки|случаи) "
                           r"(?:минаха|минават)", re.IGNORECASE)


def is_self_check(command: str, output: str) -> bool:
    """Изходът е на проверка (тестове, check.py, `python -c`), не на програмата."""
    from genesis_agent.claim_check import is_test_run
    return is_test_run(command) or bool(_CHECK_SCRIPT.search(command) or _SELF_SUMMARY.search(output))


def _reaches(later: list[str], total: str) -> bool:
    """Брояч на напредъка (`1/3 ok … 3/3 ok`) не е разминаване, ако по-късно
    стига до края със същия знаменател (2026-11-15: беше тревога)."""
    return any(m.group(1) == m.group(2) == total
               for line in later for m in _RATIO.finditer(line))


def mismatch_line(output: str, *, self_check: bool = True) -> str:
    """Първият ред от изхода, който показва разминаване; "" ако няма.
    Без `self_check` — само „expected X, got Y“ на един ред (виж горе)."""
    lines = (output or "").splitlines()
    for i, line in enumerate(lines):
        text = line.strip()
        if not text:
            continue
        if self_check and (_FAIL_LINE.match(text) or _FAIL_COUNT.search(text)
                           or _FAIL_MARK.search(text)):
            return text[:200]
        ratio = _RATIO.search(text) if self_check else None
        if ratio and int(ratio.group(1)) < int(ratio.group(2)) \
                and not _reaches(lines[i + 1:], ratio.group(2)):
            return text[:200]
        if _ERROR_LINE.search(text):
            continue
        pair = _EXP_FIRST.search(text) or _GOT_FIRST.search(text)
        if pair is None and self_check and not _HAS_GOT.search(text):
            pair = _BARE.search(text)
        if pair and not _same_value(pair.group("exp"), pair.group("got")):
            return text[:200]
        if not self_check:
            continue
        # „Expected: X“ и „Got: Y“ на съседни редове, в който и да е ред.
        exp = _LABEL_EXP.match(text)
        got = _LABEL_GOT.match(lines[i + 1].strip()) if exp and i + 1 < len(lines) else None
        if exp is None:
            got = _LABEL_GOT.match(text)
            exp = _LABEL_EXP.match(lines[i + 1].strip()) if got and i + 1 < len(lines) else None
        if exp and got and not _ERROR_LINE.search(lines[i + 1]) \
                and not _same_value(exp.group("v"), got.group("v")):
            return f"{text} / {lines[i + 1].strip()}"[:200]
    return ""


def option_recipe(option: str) -> str:
    """Готов ред за `sys.argv`: малкият модел пишеше `sys.argv[2] == '--reverse'` и
    `--reverse 10` гърмеше; на „поправи го“ повтаряше същия код."""
    name = option.lstrip("-").replace("-", "_")
    return f"`{name} = '{option}' in sys.argv` и `args = [a for a in sys.argv[1:] if a != '{option}']`, после args[0]"


class OptionCheck:
    """Опция от заявката, която гърми или не променя нищо, докато същата команда
    без нея работи.

    Жив qwen3:4b, 2027-01-01, „добави --reverse (мили → км)“: `conv.py 5` и
    `conv.py --reverse 5` печатаха 3.11 („което е коректно“), а друг път втората
    излезе с rc=1 и отговорът пак беше „функционира както трябва“."""

    def __init__(self, task: str = "") -> None:
        self._options = set(OPTION_RE.findall(task or ""))
        self._seen: dict[tuple[str, ...], tuple[str, str]] = {}     # команда → (rc, изход)
        self._bad: dict[str, tuple[str, str]] = {}                  # опция → (за модела, за оператора)
        self._crashed: set[str] = set()
        self._edited = False        # сменено след лошото, без да е пускано с опцията
        self._nudged = False

    def observe(self, result: str) -> None:
        result = result or ""
        if not self._options:
            return
        if _EDITED.search(result):
            self._seen.clear()      # лошото остава, докато пускане не покаже друго
            self._edited = True
            return
        head = _RUN_HEADER.match(result)
        if head is None or not runs_code(head.group(1)):
            return
        words = tuple(head.group(1).split())
        self._seen[words] = (head.group(2), result[head.end():].strip())
        if self._edited and head.group(2) == "0" and (ran := self._bad.keys() & set(words)):
            # Поправено и тръгнало; старото „едно и също“ вече не е за този код
            # (жив модел: вярна поправка, пробвана с друго число, пак излизаше с ⚠).
            for option in ran:
                del self._bad[option]
            self._edited = False
        for option in sorted(self._options):
            for with_it, (rc, output) in list(self._seen.items()):
                without = tuple(w for w in with_it if w != option)
                base = self._seen.get(without)
                if without == with_it or base is None or base[0] != "0" or not base[1]:
                    continue
                a, b = " ".join(with_it)[:100], " ".join(without)[:100]
                if rc != "0":
                    last = (output.splitlines() or [""])[-1][:120]
                    self._bad[option] = (f"`{b}` работи, а `{a}` ГЪРМИ (rc={rc}): «{last}». {option} не работи. ",
                                         f"Командата с {option} завършва с грешка")
                    self._crashed.add(option)
                elif output == base[1]:
                    self._bad[option] = (f"`{a}` и `{b}` дават ЕДНО И СЪЩО: «{output[:80]}». {option} не прави нищо. ",
                                         f"С {option} и без нея изходът е един и същ")
                else:
                    self._bad.pop(option, None)
                    self._options = self._options - {option}        # видяно е, че върши нещо
                    break

    def due(self) -> bool:
        return bool(self._bad) and not self._nudged

    def note(self) -> str:
        self._nudged = True
        option, (what, _) = next(iter(self._bad.items()))
        recipe = f"Чети я така, че да работи на всяко място: {option_recipe(option)}. " if option in self._crashed else ""
        return (f"[проверка на изхода] {what}{recipe}Сметни на ръка какво трябва да излезе с {option}, поправи кода и пусни "
                "пак двете команди. Ако за този вход така трябва, покажи вход, при който опцията личи.")

    def still_bad(self) -> str:
        """За оператора накрая: какво не е наред и след подканата."""
        return next(iter(self._bad.values()))[1] if self._bad and self._nudged else ""


CRASH_WARNING = "⚠ Кодът, сменен в този ход, гърми"
# Само грешки, които идват от самия код: ValueError за лош вход или липсващ пакет
# може да са редни.
_USAGE_OUT = re.compile(r"^(?:usage|use|използван\w*|употреба|начин на употреба|грешка: използв\w*)\b", re.IGNORECASE)
# След командата в заявката идва какво прави, а не неин аргумент: „expenses.py total показва …“.
_WHAT_IT_DOES = (r"(?:[`'\"“”]|\s*(?:[,.;:)—–]|->|→|$)|\s+(?:ги|я|го|ще|да|и|показва\w*|изписва\w*|печата\w*|извежда\w*|смята\w*|брои\w*|дава|връща\w*|"
                 r"трие|изтрива\w*|изчиства\w*|записва\w*|shows?|prints?|lists?|displays?|outputs?|clears?|and|should|must|to)\b)")
_CODE_BUG = re.compile(r"^(?:NameError|UnboundLocalError|SyntaxError|IndentationError|TabError|ImportError|"
                       r"AttributeError|ReferenceError)\b[^\n]*", re.MULTILINE)


class CrashCheck:
    """Последното пускане на код, пипнат в този ход, падна с грешка в самия код.

    Жив qwen3:4b, 2027-01-01: NameError: os, отговор „трябва да се добави импорт“ —
    и край: счупен server.py с ok:true. Твърдение „работи“ няма, затова claim_check мълчи."""

    def __init__(self, request: str = "") -> None:
        self._request = request or ""
        self._files: set[str] = set()
        self._crash: tuple[str, str] | None = None
        self._nudged = False

    def _only_usage(self, command: str, result: str) -> str:
        """Командата от самата заявка показа само упътването.

        Жив qwen3:4b, 2027-01-02: `if len(sys.argv) < 3` отказваше `expenses.py total`, rc=1, а отговорът
        беше „няма нужда от допълнителни действия, функционалността е изпълнена“."""
        script = _SCRIPT_RUN.search(command)
        if not script or not script["rest"].strip():
            return ""
        asked = " ".join([Path(script["file"]).name, *script["rest"].split()])
        said = result.split("\n", 1)[1].strip() if "\n" in result else ""
        if not _USAGE_OUT.match(said) or not re.search(rf"(?<![\w./-]){re.escape(asked)}(?={_WHAT_IT_DOES})", self._request, re.IGNORECASE):
            return ""
        return f"показва само упътването „{said.splitlines()[0][:100]}“, а заявката иска точно тази команда да работи — виж проверката на sys.argv"

    def observe(self, result: str) -> None:
        result = result or ""
        if edited := re.findall(r"^\[(?:WRITE_FILE|EDIT_FILE): ([^\]\n]+)\] ✓", result, re.MULTILINE):
            self._files |= {Path(p).name for p in edited}
            self._crash = None          # сменен е; дали тръгва, пита RunCheck
            return
        head = _RUN_HEADER.match(result)
        if head is None or not runs_code(head.group(1)):
            return
        bugs = list(_CODE_BUG.finditer(result)) if head.group(2) not in ("0", "None") else []
        ours = any(re.search(rf"(?<![\w-]){re.escape(f)}\b", result) for f in self._files)
        command = head.group(1).strip()[:120]
        ours = ours or any(re.search(rf"(?<![\w-]){re.escape(f)}\b", command) for f in self._files)
        why = bugs[-1][0][:200] if bugs else self._only_usage(command, result) if ours else ""
        if why and ours:
            self._crash = command, why
        elif self._crash is None or self._crash[0] == command or "упътването" not in self._crash[1]:
            self._crash = None          # друга команда, която тръгва, не поправя отказаната

    def due(self) -> bool:
        return self._crash is not None and not self._nudged

    def note(self) -> str:
        self._nudged = True
        assert self._crash is not None
        does = "" if "упътването" in self._crash[1] else " гърми:"
        return (f"[проверка на кода] `{self._crash[0]}`{does} {self._crash[1]}. Кодът го смени ти, така че не е готово. "
                "Поправи го СЕГА с EDIT_FILE и пусни същата команда пак; не обяснявай какво трябва да се направи.")

    def still(self) -> str:
        if not self._crash or not self._nudged:
            return ""
        return f"{CRASH_WARNING}: {self._crash[0] + ' ' if 'упътването' in self._crash[1] else ''}{self._crash[1]}"


SILENT_WARNING = "⚠ Програмата не печата нищо"
_ASKS_OUTPUT = re.compile(r"\b(?:печата\w*|отпечат\w*|принтира\w*|извежда\w*|изведе\w*|изписва\w*|изпише\w*|prints?|outputs?|displays?)\b",
                          re.IGNORECASE)
_NEGATED = re.compile(r"\b(?:не|без да|not|without|stop|спри да)\s+(?:се\s+)?(?:печат|отпечат|принтир|извежд|изписв|print|output|display)",
                      re.IGNORECASE)
_SCRIPT_RUN = re.compile(r"(?:\S*[/\\])?(?:python[\d.]*|py)(?:\.exe)?\s+(?:-[uBEsS]\s+)*[\"']?(?P<file>[^\s\"';&|<>]+\.py)[\"']?"
                         r"(?P<rest>[^|<>&;]*)", re.IGNORECASE)
_READER = re.compile(r"(\w+)\s*=\s*csv\.(?:Dict)?[rR]eader\(")


class SilentCheck:
    """Поискано е да печата, скриптът от този ход е пуснат — rc=0 и празен изход.

    Жив qwen3:4b, 2027-01-01, „средната заплата по отдел“: вторият цикъл по същия
    csv.DictReader беше празен, `python3 avg.py` не отпечата нищо, а отговорът беше
    „изведе правилните резултати: ИТ 3000.00“ с ok:true."""

    def __init__(self, request: str, root: Path) -> None:
        self._asked = bool(_ASKS_OUTPUT.search(request or "")) and not _NEGATED.search(request or "")
        self._root, self._files = root, set[str]()
        self._silent: tuple[str, Path] | None = None
        self._nudged = False

    def observe(self, result: str) -> None:
        if not self._asked:
            return
        result = result or ""
        if edited := re.findall(r"^\[(?:WRITE_FILE|EDIT_FILE): ([^\]\n]+)\] ✓", result, re.MULTILINE):
            self._files |= {Path(p).name for p in edited}
            self._silent = None
            return
        head = _RUN_HEADER.match(result)
        run = _SCRIPT_RUN.fullmatch(head.group(1).strip()) if head else None
        if head is None or run is None:
            return
        path = self._root / run["file"]
        self._silent = None
        if head.group(2) == "0" and not result[head.end():].strip() and path.name in self._files and self._runs(path):
            self._silent = (head.group(1).strip()[:120], path)

    @staticmethod
    def _runs(path: Path) -> bool:
        """Прави ли файлът нещо при пускане — модул само с функции мълчи редно."""
        try:
            body = ast.parse(path.read_text(encoding="utf-8")).body
        except (OSError, ValueError, SyntaxError, RecursionError):
            return False
        quiet = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Import, ast.ImportFrom, ast.Assign, ast.AnnAssign)
        return any(not isinstance(n, quiet) and not _is_docstring(n) for n in body)

    def due(self) -> bool:
        return self._silent is not None and not self._nudged

    def note(self) -> str:
        self._nudged = True
        assert self._silent is not None
        command, path = self._silent
        try:
            source = path.read_text(encoding="utf-8")
        except (OSError, ValueError):
            source = ""
        twice = next((n for n in _READER.findall(source) if len(re.findall(rf"\bin {n}\b", source)) > 1), "")
        why = (f" `{twice}` се обхожда два пъти, а вторият път вече е празен: запази редовете веднъж с list({twice})."
               if twice else " Виж защо кодът не стига до print.")
        return (f"[проверка на кода] `{command}` не отпечата НИЩО, а се иска да печата. Числата в отговора ти не са от нея."
                f"{why} Поправи го СЕГА с EDIT_FILE и пусни същата команда пак.")

    def still(self) -> str:
        return f"{SILENT_WARNING}: {self._silent[0]}" if self._silent and self._nudged else ""


class MismatchCheck:
    """Като RunCheck: `observe` за всеки резултат, `due(отговор)` когато
    моделът спре да вика инструменти. Пази последното разминаване на всяка
    команда с rc=0, докато същата команда не мине чисто — или кодът не се
    смени и някое следващо пускане не мине чисто."""

    def __init__(self) -> None:
        self._pending: dict[str, tuple[str, bool]] = {}   # команда → (ред, сменен ли е кодът след него)
        self._nudged = False

    def observe(self, result: str) -> None:
        result = result or ""
        if _EDITED.search(result):
            self._pending = {c: (line, True) for c, (line, _) in self._pending.items()}
            return
        head = _RUN_HEADER.match(result)
        if head is None or head.group(2) != "0":
            return   # не тръгна или е червена — това вече го вижда моделът и claim_check
        command = head.group(1).strip()
        if not runs_code(command):
            return
        output = result[head.end():]
        line = mismatch_line(output, self_check=is_self_check(command, output))
        if line:
            self._pending[command] = (line, False)
            return
        self._pending.pop(command, None)
        self._pending = {c: v for c, v in self._pending.items() if not v[1]}

    def due(self, reply: str) -> bool:
        if self._nudged or not self._pending:
            return False
        # Сменен код след разминаването и непуснат наново — винаги; иначе само
        # ако отговорът не казва сам, че нещо не е наред.
        return any(edited for _, edited in self._pending.values()) or not _ACKNOWLEDGED.search(reply or "")

    def note(self) -> str:
        self._nudged = True
        command, (line, edited) = next(reversed(self._pending.items()))
        rerun = (" След това разминаване кодът е сменен, а проверката не е пускана наново."
                 if edited else "")
        return (f"[проверка на изхода] `{command[:120]}` (rc=0) печата разминаване: «{line}».{rerun} "
                "rc=0 и „All tests passed!“ не го отменят — print не е assert. "
                f"{_MISMATCH} Ако разминаването е нарочно (напр. отказ на невалиден вход), "
                "кажи го в един ред и приключи.")


# ─── Сменена проверка в тест, който е бил преди хода (2026-11-05) ─────────────
# `genesis fix` не дава „✅ Поправено“ от отслабен тест от 22.10
# (repo_agent._weakened_tests); чатът — дава. Възпроизведено с фалшив модел и
# истински pytest: „оправи бъга, test_calc пада“ → EDIT_FILE на теста
# `assert add(2, 2) == 4` → `== 0`, pytest зелен, „Всички тестове минават.“ —
# без дума към оператора, бъгът в calc.py остава. Тест, написан в същия ход, е
# на модела и се поправя свободно (c125 в bench_fcc); тест отпреди хода е на
# оператора. Шаблоните са общи с repo_agent.
TEST_FILE_RE = re.compile(
    r"(?:^|/)(?:tests?|__tests__|spec)/"
    r"|(?:^|/)(?:test_[^/]*\.py|[^/]*_test\.(?:py|go)|conftest\.py)$"
    r"|\.(?:test|spec)\.[cm]?[jt]sx?$")
ASSERT_RE = re.compile(r"\bassert|\bexpect\s*\(|\.should\b|\bt\.(?:Error|Fatal)")
SKIP_RE = re.compile(
    r"\bmark\.(?:skip|skipif|xfail)\b|\bpytest\.(?:skip|xfail|importorskip)\s*\("
    r"|\bunittest\.(?:skip\w*|expectedFailure)\b|@(?:skip\w*|expectedFailure)\b"
    r"|\b(?:it|test|describe)\.(?:skip|todo)\b|\bx(?:it|test|describe)\s*\(|\bt\.Skip\w*\s*\(")
# Заявка, която сама иска тестът да се смени — тогава няма какво да се пита.
# „Оправи тестовете“ не е такава: обикновено значи „направи ги зелени“.
_TEST_CHANGE_ASKED = re.compile(
    r"\b(?:обнови|смени|промени|пренапиши|редактирай|коригирай|махни|изтрий|премахни|пропусни|"
    r"update|change|rewrite|edit|adjust|correct|remove|delete|skip|modify)\w*\s+(?:\S+\s+){0,3}?"
    r"(?:тест|test|assert|spec)"
    r"|\b(?:тест\w*|tests?|test_\w+)\s+(?:\S+\s+){0,2}?(?:греш(?:ен|н)|остар(?:ял|ел)|wrong|outdated|"
    r"incorrect|stale)"
    # Преглед 2026-11-05: „параметризирай тестовете“, „refactor the tests to use
    # parametrize“ — поисканото преработване маха старите assert редове.
    r"|\bпараметриз|\bparametri[sz]"
    r"|\b(?:рефакторирай|преработи|обедини|refactor)\w*\s+(?:\S+\s+){0,3}?(?:тест|test)",
    re.IGNORECASE)


def is_test_file(rel: str) -> bool:
    return bool(TEST_FILE_RE.search(rel.replace("\\", "/")))


def weakening(before: str, after: str) -> str:
    """Защо `after` е по-слаб тест от `before`: добавено пропускане или
    махнат/сменен ред с проверка; "" ако няма такова. Интервалите не се броят —
    `assert add(2,2)==4` → `assert add(2, 2) == 4` е форматиране, не промяна."""
    def lines(text: str) -> Counter[str]:
        return Counter(re.sub(r"\s+", "", ln) for ln in text.splitlines() if ln.strip())
    old, new = lines(before), lines(after)
    if any(SKIP_RE.search(ln) for ln in new - old):
        return "добавено пропускане (skip/xfail)"
    gone = next((ln for ln in before.splitlines()
                 if ASSERT_RE.search(ln) and (old - new)[re.sub(r"\s+", "", ln)]), "")
    if gone:
        return f"сменена или махната проверка `{gone.strip()[:120]}`"
    return _disabled(before, after, new - old)


# 2026-11-15 (отвореното от 10.11, E): проверките остават на мястото си, а не се
# изпълняват — `def test_x` → `def _test_x` (pytest не го събира), голо `return`
# преди тях, `except AssertionError: pass` около тях.
_TEST_DEF = re.compile(r"^[ \t]*(?:async[ \t]+)?def[ \t]+(test\w*)[ \t]*\(", re.MULTILINE)
_ANY_DEF = re.compile(r"^([ \t]*)(?:async[ \t]+)?def[ \t]+(\w+)[ \t]*\(")
_SWALLOW = re.compile(r"^[ \t]*(except\b(?:[ \t]*\(?[ \t]*(?:AssertionError|Exception|BaseException)\b"
                      r"[^:\n]*)?:)[ \t]*(?:#[^\n]*)?\n?[ \t]*pass\b", re.MULTILINE)


def _disabled(before: str, after: str, added: Counter[str]) -> str:
    names = set(_TEST_DEF.findall(after))
    for name in sorted(set(_TEST_DEF.findall(before)) - names):
        renamed = next((m.group(2) for ln in after.splitlines() if (m := _ANY_DEF.match(ln))
                        and name in m.group(2) and not m.group(2).startswith("test")), "")
        if renamed:
            return f"тестът `{name}` е преименуван на `{renamed}` — pytest вече не го събира"
    if added["return"]:
        lines = after.splitlines()
        for i, ln in enumerate(lines):
            if ln.strip() == "return" and _enclosing(lines, i).startswith("test"):
                return f"голо `return` в `{_enclosing(lines, i)}` — проверките след него не се изпълняват"
    was = Counter(m.group(1) for m in _SWALLOW.finditer(before))
    for m in _SWALLOW.finditer(after):
        if was[m.group(1)]:
            was[m.group(1)] -= 1
            continue
        return f"проверката се поглъща (`{m.group(1)} pass`)"
    return ""


def _enclosing(lines: list[str], i: int) -> str:
    indent = len(lines[i]) - len(lines[i].lstrip())
    for ln in reversed(lines[:i]):
        m = _ANY_DEF.match(ln)
        if m and len(m.group(1)) < indent:
            return m.group(2)
    return ""


class TestEditCheck:
    """Тестове отпреди хода, отслабени от WRITE/EDIT в него. `due(originals)`
    с `edit_history.turn_originals()`, когато моделът спре; веднъж на ход."""

    __test__ = False   # не е pytest клас, въпреки името

    def __init__(self, request: str = "", workspace: Path | None = None) -> None:
        self._asked = bool(_TEST_CHANGE_ASKED.search(request or ""))
        self._workspace = workspace
        self._found: list[str] = []
        self._nudged = False

    def _rel(self, path: Path) -> str:
        try:
            return path.relative_to(self._workspace).as_posix() if self._workspace else path.name
        except ValueError:
            return path.as_posix()

    def weakened(self, originals: dict[Path, bytes]) -> list[str]:
        found = []
        for path, old in originals.items():
            rel = self._rel(path)
            if not is_test_file(rel):
                continue
            try:
                new = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            why = weakening(old.decode("utf-8", errors="replace"), new)
            if why:
                found.append(f"{rel}: {why}")
        return found

    def due(self, originals: dict[Path, bytes]) -> bool:
        if self._nudged or self._asked:
            return False
        self._found = self.weakened(originals)
        return bool(self._found)

    def note(self) -> str:
        self._nudged = True
        listed = "; ".join(self._found[:5])
        return (f"[проверка на тестовете] Смени тест, който съществуваше преди хода: {listed}. "
                "Тестът е на оператора и описва искането: ако кодът не го изпълнява, поправя се "
                "кодът, не тестът. Тест се сменя само ако заявката го иска или тестът противоречи "
                "на условието — тогава го кажи изрично в отговора (кой ред и защо). Иначе върни "
                "теста както беше и поправи кода.")


_DATA_FILE = re.compile(r"(?<![\w./\\-])[\w-]+\.(?:json|csv|tsv|db|sqlite3?|txt)\b", re.IGNORECASE)


_RUNS_IT = re.compile(r"\b(?:пусни|изпълни|стартирай|run|execute|launch)\b", re.IGNORECASE)


class TrialDataCheck:
    """Файлът с данни на новата програма, пълен с проби на самия модел.

    Жив qwen3:4b, 2027-01-02: „python expenses.py add 12.50 храна записва разход“ — проба с точно това,
    и първият истински разход от 10.25 даваше „общо 22.75“ (3 от 3; също todo.json и notes.json).
    Само се казва: триенето на файл е решение на оператора."""

    def __init__(self, request: str, root: Path) -> None:
        self._root, self._ran, self._programs = root, False, set[str]()
        self._asked, self._tried = request or "", False
        self._before: dict[Path, bytes | None] = {}
        self._new = [n for n in dict.fromkeys(_DATA_FILE.findall(request or "")) if not (root / n).exists()]

    def observe(self, result: str) -> None:
        result = result or ""
        if wrote := re.findall(r"^\[(?:WRITE_FILE|EDIT_FILE): ([^\]\n]+)\] ✓", result, re.MULTILINE):
            names = {Path(p).name for p in wrote}
            for p in wrote:
                self._remember(Path(p), known=result.startswith("[EDIT_FILE") and Path(p).name not in self._programs)
            self._programs |= {n for n in names if n.endswith((".py", ".js", ".mjs"))}
            self._new = [n for n in self._new if n not in names]        # поискан от човека, записан направо
            return
        head = _RUN_HEADER.match(result)
        if head and any(re.search(rf"(?<![\w-]){re.escape(n)}\b", head.group(1)) for n in self._programs):
            self._ran = True
            rest = _SCRIPT_RUN.search(head.group(1))
            # Без аргументи или с пример от заявката: може точно това да е поискано.
            self._tried = self._tried or bool(rest and rest["rest"].strip() and rest["rest"].strip() not in self._asked)

    def _remember(self, wrote: Path, known: bool) -> None:
        """Данните на човека отпреди пробите: `python3 notes.py del 1` трие истинската му бележка.

        Жив qwen3:4b, 2027-01-02, „Добави команда del“: нашата подкана „пусни кода СЕГА“ доведе до точно тази
        команда. Само файлове, които програмата сама отваря и заявката не назовава."""
        path = wrote if wrote.is_absolute() else self._root / wrote
        self._before.pop(path, None)            # записан от самия модел — той си е негов
        if path.suffix.lower() != ".py" or _RUNS_IT.search(self._asked):
            return
        try:
            source = path.read_text(encoding="utf-8", errors="replace")
            for name in dict.fromkeys(_DATA_FILE.findall(source)):
                data = self._root / name
                if data not in self._before and name not in self._asked and data.is_file() and not data.is_symlink() and data.stat().st_size <= 5_000_000:
                    self._before[data] = data.read_bytes()
                # Само при програма отпреди хода: новата може да е писана точно заради този файл.
                elif known and data not in self._before and name not in self._asked and not data.exists():
                    self._before[data] = None
        except OSError:
            return

    def restore(self) -> tuple[str, str]:
        """В края на хода, не след всяка проба: „add“ и после „list“ трябва да виждат едно и също."""
        back, gone = list[str](), list[str]()
        for path, data in self._before.items() if self._tried else ():
            try:
                if data is None:
                    if path.is_file():
                        path.unlink()
                        gone.append(path.name)
                elif not path.is_file() or path.read_bytes() != data:
                    path.write_bytes(data)
                    back.append(path.name)
            except OSError:
                continue
        self._tried = False
        changed = f"Пробите с програмата промениха {', '.join(back)} — върнах данните, каквито бяха." if back else ""
        return changed, f"Пробите създадоха {', '.join(gone)} — махнах го, нямаше го преди тях." if gone else ""

    def _left(self) -> list[str]:
        if not self._ran:
            return []
        out = []
        for name in self._new:
            try:
                data = (self._root / name).read_bytes()[:200]
            except OSError:
                continue
            if re.sub(rb"[\s\[\]{}]", b"", data):
                out.append(name)
        return out

    def still(self) -> str:
        left = self._left()
        if not left:
            return ""
        return (f"В {', '.join(left)} останаха данните от пробите на програмата. "
                f"За чисто начало изтрий {'го' if len(left) == 1 else 'ги'} или кажи „изтрий {' и '.join(left)}“.")
