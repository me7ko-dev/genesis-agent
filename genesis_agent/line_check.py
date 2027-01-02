"""Един ред, раздел или функция в дълъг файл (жив qwen3:4b, 2027-01-02: 1 от 5 за под 200 s).

„Отметни задача 17“, „смени цената на Стока 25“, „изтрий раздел „Част 12““ — моделът преписваше 60–150
реда. Тези Genesis ги прави сам; при JavaScript моделът вижда и праща само функцията от заявката."""
from __future__ import annotations

import difflib
import re
from pathlib import Path

from genesis_agent.list_check import PERCENT_WARNING, PercentCheck, StepCheck
from genesis_agent.table_check import _SET_CELL, KnownFileCheck, _named, _unseen
from genesis_agent.text_check import _LONG_CODE, _NAME, _TextCheck

_ANY_FILE = re.compile(r"(?<![\w./\\-])[\w./-]*\w\.(?:md|txt|html?)\b", re.IGNORECASE)


def _one_file(request: str, kinds: tuple[str, ...]) -> tuple[str, str]:
    """(файлът, заявката без него); "" — не е точно един такъв."""
    names = list(dict.fromkeys(_ANY_FILE.findall(request or "")))
    if len(names) != 1 or Path(names[0]).suffix.lower() not in kinds:
        return "", ""
    return names[0], request.replace(names[0], " ")


def _whole_word(text: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![\w.]){re.escape(text.strip().strip(chr(96) + chr(39) + chr(34) + '„“”').strip())}(?![\w]|[.,]\d)", re.IGNORECASE)


_DONE = r"(?:като|as)\s+(?:вече\s+)?(?:готов\w*|изпълнен\w*|свършен\w*|направен\w*|завършен\w*|приключен\w*|done|completed?|finished)"
_TICK = re.compile(rf"\s*(?:моля\s+|please\s+)?(?:(?:отметни|чекни|tick|check\s+off)\s+(?P<a>\S.*?)(?:\s+{_DONE})?|(?:маркирай|отбележи|mark)\s+(?P<b>\S.*?)\s+{_DONE})\s*(?:\s(?:в|във|in))?\s*[.!]?\s*", re.IGNORECASE)
_OPEN_BOX = re.compile(r"(\s*(?:[-*+]|\d+[.)])\s+\[) (\]\s+)(\S.*)")


class TickCheck(_TextCheck):
    """„Отметни задача 17 като готова в todo.md“: 60 реда, преписвани два пъти, над 200 s."""

    what, said = "Задачата е намерена и е точно една.", "е отметнато в"

    def __init__(self, request: str, root: Path) -> None:
        super().__init__(request, root)
        name, said = _one_file(request, (".md", ".txt"))
        m = _TICK.fullmatch(said) if name else None
        if not m or not (who := _whole_word(m["a"] or m["b"])).pattern:
            return
        rows = self._source(name).splitlines()
        found = [(i, box) for i, ln in enumerate(rows) if (box := _OPEN_BOX.fullmatch(ln)) and who.search(box[3])]
        if len(found) != 1:
            return
        at, box = found[0]
        self._row = f"{box[1]}x{box[2]}{box[3]}"
        rows[at] = self._row
        self._sources = [name]
        self._knows(name, rows)

    def _done(self, text: str) -> bool:
        return self._row.lower() in (ln.rstrip().lower() for ln in text.splitlines())

    def _still(self, text: str) -> str:
        return "задачата още не е отметната"


_MONEY = re.compile(r"(?P<pre>[$€£]\s?)?(?<![\w.,])(?P<n>\d+(?:[.,]\d{1,2})?)(?P<post>\s*(?:лв\b\.?|лева\b|€|евро\b|eur\b|bgn\b|usd\b|\$|£))?", re.IGNORECASE)
_KIND = {"лв": "лв", "лева": "лв", "bgn": "лв", "€": "€", "евро": "€", "eur": "€", "$": "$", "usd": "$", "£": "£"}


def _currency(m: re.Match[str]) -> str:
    return _KIND.get((m["pre"] or m["post"] or "").strip().rstrip(".").lower(), "")


class PriceCheck(_TextCheck):
    """„Смени цената на Стока 25 на 99 лв. в index.html“: 70 реда наново, над 200 s."""

    what, said = "Цената е намерена и е точно една.", "е сменено в"

    def __init__(self, request: str, root: Path) -> None:
        super().__init__(request, root)
        name, said = _one_file(request, (".html", ".htm", ".md", ".txt"))
        m = _SET_CELL.fullmatch(said) if name else None
        asked = re.fullmatch(rf"(?:the\s+)?{_named('price')}\s+(?:на|of|for)\s+(?P<who>\S.*?)\s+(?:(?:от|from)\s+(?P<was>.+?)\s+)?(?:на|да\s+(?:е|бъде|стане)|to)\s+(?P<v>[$€£]?\s?\d[\d.,]*(?:\s*[^\W\d]+|\s*[$€£])?)\.?", m["rest"], re.IGNORECASE) if m else None
        value = _MONEY.fullmatch(asked["v"].strip().rstrip(".")) if asked else None
        if not asked or not value:
            return
        rows = self._source(name).splitlines()
        who = _whole_word(asked["who"])
        here = [i for i, ln in enumerate(rows) if who.search(ln)]
        # Името и цената са на един ред и цената на него е една: иначе би се сменила чужда.
        prices = [p for p in _MONEY.finditer(rows[here[0]]) if _currency(p)] if len(here) == 1 else []
        if len(prices) != 1 or _currency(value) not in ("", _currency(prices[0])):
            return
        old, new = prices[0]["n"], value["n"]
        was = _MONEY.fullmatch(asked["was"].strip().rstrip(".")) if asked["was"] else None
        if asked["was"] and (not was or was["n"].replace(",", ".") != old.replace(",", ".")):
            return
        mark = next((c for c in ",." if c in old), "." if "." in new else ",")
        new = new.replace(",", ".").replace(".", mark)
        if re.search(r"[.,]\d\d$", old) and not re.search(r"[.,]\d", new):
            new += mark + "00"                  # „75.00 лв.“ → „99.00 лв.“, както са другите
        row = rows[here[0]]
        self._row = row[:prices[0].start("n")] + new + row[prices[0].end("n"):]
        if self._row == row:
            return
        rows[here[0]] = self._row
        self._new, self._sources = new, [name]
        self.what = f"Цената на {asked['who'].strip()} се сменя от {old} на {new}.".replace("{", "(").replace("}", ")")
        self._knows(name, rows)

    def _done(self, text: str) -> bool:
        return self._row.strip() in (ln.strip() for ln in text.splitlines())

    def _still(self, text: str) -> str:
        return f"цената още не е {self._new}"


_DELETE_PART = re.compile(r"\s*(?:моля\s+|please\s+)?(?:изтрий|махни|премахни|delete|remove)\s+(?:the\s+)?(?:раздел(?:а|ът)?|секция(?:та)?|глава(?:та)?|section)\s+(?P<who>\S.*?)\s*(?:\s(?:от|from|in|в))?\s*[.!]?\s*", re.IGNORECASE)


class DeleteSectionCheck(_TextCheck):
    """„Изтрий раздел „Част 12“ от README.md“: 120 реда наново, над 200 s."""

    what, said = "Разделът е намерен и е точно един.", "е махнато от"

    def __init__(self, request: str, root: Path) -> None:
        super().__init__(request, root)
        name, said = _one_file(request, (".md",))
        m = _DELETE_PART.fullmatch(said) if name else None
        if not m:
            return
        who = m["who"].strip().strip("`'\"„“”").strip()
        rows = self._source(name).splitlines()
        heads, fenced = list[tuple[int, int, str]](), False
        for i, ln in enumerate(rows):
            if ln.lstrip().startswith(("```", "~~~")):
                fenced = not fenced                 # „# коментар“ в пример с код не е заглавие
            elif not fenced and (h := re.fullmatch(r"(#{1,6})\s+(.*?)\s*#*\s*", ln)):
                heads.append((i, len(h[1]), h[2].strip()))
        found = [h for h in heads if h[2].casefold() == who.casefold()]
        if len(found) != 1 or found[0][1] == 1 or fenced:
            return
        first, level, self._head = found[0]
        last = next((i for i, lv, _ in heads if i > first and lv <= level), len(rows))
        left = rows[:first] + rows[last:]
        while last == len(rows) and left and not left[-1].strip():
            left.pop()
        self._sources = [name]
        self._knows(name, left)

    def _done(self, text: str) -> bool:
        return not any(re.fullmatch(rf"#{{1,6}}\s+{re.escape(self._head)}\s*#*\s*", ln) for ln in text.splitlines())

    def _still(self, text: str) -> str:
        return f"разделът „{self._head}“ още е там"


class NumbersCheck(KnownFileCheck):
    """Процентът и „с 5“ върху колона се знаят отначало: четене и преписване на 80 реда бяха 80–96 s
    (жив qwen3:4b, 2027-01-02), макар че накрая записа пак Genesis."""

    warn, rows, said = PERCENT_WARNING, "стойностите", "е сменено в"

    def __init__(self, request: str, root: Path) -> None:
        super().__init__(request, root)
        for kind in (PercentCheck, StepCheck):
            made = kind(request, root)
            if made.name and made.wrong():
                pairs = [(was, now) for (_, _, was), now in zip(made._spots_was, made._want, strict=True) if was != now]
                self._sources = [made.name]
                self.what = f"Сменят се {len(pairs)} от {len(made._want)} стойности на {made._field}; първата е от {pairs[0][0]:f} на {pairs[0][1]:f}."
                self._knows(made.name, made._full)
                return

    def _fine(self, now: list[str], want: list[str]) -> bool:
        return now == want


LINE_CHECKS: tuple[type[KnownFileCheck], ...] = (TickCheck, PriceCheck, DeleteSectionCheck, NumbersCheck)


def one_line_changed(body: str, source: str, asked: str) -> tuple[str, str] | None:
    """Блок от файла с един сменен ред, пратен без стария си вид: `[db] / host / port = 5433` беше
    отказан и моделът преписа целия файл, 117 s (жив qwen3:4b, 2027-01-02)."""
    from genesis_agent.tool_schemas import _WHOLE_FENCE_RE
    fenced = _WHOLE_FENCE_RE.fullmatch(body)
    now = [ln.rstrip() for ln in (fenced[1] if fenced else body).replace("\r\n", "\n").strip("\n").split("\n")]
    lines = source.split("\n")
    was = [ln.rstrip() for ln in lines]
    if any("…" in ln or ln.strip() == "..." for ln in now) or re.match(r"\s*(?:моля\s+|please\s+)?(?:добави|сложи|впиши|допиши|вмъкни|add|append|insert)\b", asked, re.IGNORECASE):
        return None
    if len(now) == 1:
        # `- [x] Задача 17`: редът се познава по текста си.
        box = re.fullmatch(r"(\s*(?:[-*+]|\d+[.)])\s+\[)[xX ](\]\s+\S.*)", now[0])
        same = [i for i, ln in enumerate(was) if box and re.fullmatch(re.escape(box[1]) + "[xX ]" + re.escape(box[2]), ln)]
        if len(same) != 1 or was[same[0]] == now[0]:
            return None
        return source, "\n".join([*lines[:same[0]], now[0], *lines[same[0] + 1:]])
    found = []
    for at in range(len(was) - len(now) + 1):
        off = [i for i, ln in enumerate(now) if ln != was[at + i]]
        if len(off) == 1:
            found.append((at, off[0]))
        elif not off:
            return None
    if len(now) < 3 or len(found) != 1 or sum(bool(ln.strip()) for ln in now) < 3:
        return None
    at, off1 = found[0]
    new, old = now[off1], was[at + off1]
    if not new.strip() or difflib.SequenceMatcher(None, old, new).ratio() < 0.5:
        return None
    return source, "\n".join([*lines[:at], *now, *lines[at + len(now):]])


_JS_FILE = re.compile(r"(?<![\w./\\-])[\w./\\-]*\w\.(?:[cm]?js|ts|jsx|tsx)\b")
_JS_DEF = re.compile(rf"^(?P<x>export[ \t]+(?:default[ \t]+)?)?(?:(?:async[ \t]+)?function[ \t]*\*?[ \t]*(?P<f>{_NAME})[ \t]*[(<]|(?:const|let|var)[ \t]+(?P<c>{_NAME})\b[^=\n]*=[ \t]*(?:async\b[ \t]*)?(?:function\b|\(|{_NAME}[ \t]*=>))", re.MULTILINE)


def _js_end(text: str, at: int) -> int:
    """Къде свършва блокът след `at`: първата `}` на най-горното ниво. -1 — не се чете сигурно."""
    depth, last, i = 0, "", at
    while i < len(text):
        c = text[i]
        if c in "'\"`":
            i += 1
            while i < len(text) and text[i] != c:
                if text[i] == "\n" and c != "`" or c == "`" and text.startswith("${", i):
                    return -1                       # шаблон със сметка вътре или апостроф в JSX текст
                i += 2 if text[i] == "\\" else 1
        elif text.startswith("//", i):
            i = text.find("\n", i)
            if i < 0:
                return -1
            continue
        elif text.startswith("/*", i):
            i = text.find("*/", i) + 1
            if i <= 0:
                return -1
        elif c == "/" and (not last or last in "(=,:[!&|?{};" or re.search(r"\b(?:return|typeof|case|of|in)\s*$", text[max(0, i - 12):i])):
            return -1                               # регулярен израз: скобите му не са блокове
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if depth < 0:
                return -1
            if c == "}" and not depth:
                return i + 1
        elif c == ";" and not depth:
            return -1                               # `const f = x => x + 1;`
        if not c.isspace():
            last = c
        i += 1
    return -1


def _js_functions(text: str) -> dict[str, tuple[int, int, str]]:
    """име → (начало, край, `export `) на функциите от най-горното ниво; с две еднакви имена — без него."""
    found: dict[str, list[tuple[int, int, str]]] = {}
    for m in _JS_DEF.finditer(text):
        end = _js_end(text, m.start())
        if end < 0 or text[end:].lstrip(" \t").startswith("{"):
            continue
        if m["c"] and text.startswith(";", end):
            end += 1
        found.setdefault(m["f"] or m["c"], []).append((m.start(), end, m["x"] or ""))
    return {k: v[0] for k, v in found.items() if len(v) == 1}


def js_function(body: str, source: str) -> tuple[str, str] | None:
    """EDIT_FILE само с новия вид на една функция, която файлът вече има."""
    from genesis_agent.tool_schemas import _WHOLE_FENCE_RE
    fenced = _WHOLE_FENCE_RE.fullmatch(body)
    new = (fenced[1] if fenced else body).replace("\r\n", "\n").strip()
    mine = _js_functions(new)
    if len(mine) != 1 or re.search(r"…|^\s*(?://\s*)?\.\.\.\s*$", new, re.MULTILINE):
        return None
    (name, (first, last, export)), = mine.items()
    old = _js_functions(source).get(name)
    if first or last != len(new) or not old or source[old[0]:old[1]].strip() == new:
        return None
    if old[2] and not export:
        new = old[2] + new
    return source, source[:old[0]] + new + source[old[1]:]


def _js_asked(request: str, workspace: Path) -> tuple[str, str, str]:
    """(файл, текстът му, функцията от заявката)."""
    from genesis_agent import sandbox
    names = list(dict.fromkeys(_JS_FILE.findall(request or "")))
    path = workspace / names[0] if len(names) == 1 else workspace
    try:
        if not path.resolve().is_relative_to(workspace.resolve()) or not path.is_file() or path.stat().st_size > 1_000_000 or sandbox.file_secret_reason(path):
            return "", "", ""
        text = path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return "", "", ""
    asked = _JS_FILE.sub(" ", request)
    if len(text.splitlines()) < _LONG_CODE or re.search(r"\b(?:изтрий|махни|премахни|премести|преименувай|добави\s+(?:\S+\s+)?функци\w*|delete|remove|move|rename|add\s+(?:a\s+)?(?:new\s+)?function)\b", asked, re.IGNORECASE):
        return "", "", ""
    said = [n for n in _js_functions(text) if re.search(rf"(?<![\w.$]){re.escape(n)}(?![\w$])", asked)]
    return (names[0], text, said[0]) if len(said) == 1 else ("", "", "")


def js_hint(request: str, workspace: Path) -> list[str]:
    """„total в shop.js връща грешна сума“: 160 реда, преписвани заради един, над 200 s (2027-01-02)."""
    from genesis_agent.notifier import redact
    name, text, said = _js_asked(request, workspace)
    if not name:
        return []
    first, last, _ = _js_functions(text)[said]
    body = text[first:last]
    if body.count("\n") > 80 or redact(body) != body:
        return []
    return [(f"{name} е {len(text.splitlines())} реда. Ето {said} от него (ред {text[:first].count(chr(10)) + 1}–{text[:last].count(chr(10)) + 1}), няма нужда да го четеш целия:\n{body}\n"
             f"Ако я сменяш, прати само нея с новия ѝ вид: [EDIT_FILE: {name}], цялата функция, [END_EDIT].")]


def brief_js(request: str, result: str, workspace: Path) -> str:
    """Прочетен въпреки подсказката: имената и самата функция. Поиска ли го пак, получава го целия."""
    head, _, _ = result.partition("\n")
    name, text, _ = _js_asked(request, workspace) if head.startswith("[READ_FILE") and "|" not in head else ("", "", "")
    if not name or name not in head or not (hint := js_hint(request, workspace)):
        return result
    _unseen(workspace, [name])
    tops = [m[0].rstrip(" (<=") for m in _JS_DEF.finditer(text)]
    return "\n".join([head, *tops[:25], *([f"… (още {len(tops) - 25})"] if len(tops) > 25 else []), f"(показани са само имената. За част от него: [READ_FILE: {name} | 1 | 80].)", hint[0]])
