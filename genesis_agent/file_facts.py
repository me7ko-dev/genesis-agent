"""Сбор, средно и граници на числова колона — сметнати от файла, не наум.

Жив qwen3:4b, 2027-01-01: „общата сума на amount в sales.csv“ (30 реда) → изписа
верните събираеми и „= 1524.0“, а са 1965."""
from __future__ import annotations

import ast
import csv
import difflib
import io
import json
import os
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

# Без „няма нужда да се чете“ отваряше файла и смяташе наново: 194 s и 330 вместо 630 (жив qwen3:4b, 2027-01-02).
WHOLE_ANSWER = "Това е целият отговор — предай го точно, файлът няма нужда да се чете."
_STAT = re.compile(r"\b(?:сума\w*|сбор\w*|общо|средн\w*|най-(?:голям|малк|висок|ниск)\w*|максимал\w*|минимал\w*|"
                   r"sum|total|average|mean|max(?:imum)?|min(?:imum)?|highest|lowest|largest|smallest)\b", re.IGNORECASE)
# Условие („за София“, „над 10“) или групиране: сборът на всички редове би подвел.
_PART = re.compile(r"\b(?:за(?!\s+(?:цял|всички))|само|където|при|над|под|между|след|преди|без|всеки|всяк\w+|групир\w*|първ\w*|последн\w*|"
                   r"only|where|for|above|below|over|under|between|after|before|without|each|every|per|by|first|last)\b", re.IGNORECASE)
# „Кой е под нея“ не е условие кои редове да се броят, а въпрос за самите редове.
_SIDE = re.compile(r"\b(?:(?P<low>под|below|under)|(?P<high>над|above|over))\s+(?:нея|него|това|средн\w*|it|that|(?:the\s+)?(?:average|mean))\b", re.IGNORECASE)
_NOT_A_VALUE = re.compile(r"(?:.*[ _])?(?:id|no|nr|№|номер|year|година|date|дата|day|ден|month|месец|week|седмица|phone|телефон|zip|code|код)", re.IGNORECASE)
_EDGE = re.compile(r"\b(?:(?P<low>най-(?:малк|ниск|евтин|слаб|млад)\w*|минимал\w*|min(?:imum)?|lowest|smallest|least|cheapest)"
                   r"|най-(?:голям|висок|скъп|добр|стар|много)\w*|максимал\w*|max(?:imum)?|highest|largest|biggest|most)\b", re.IGNORECASE)
_CHANGE = re.compile(r"\b(?:подреди|сортирай|нареди|sort|order|напиши|направи|добави|създай|запиши|функци\w*|скрипт\w*|програм\w*|колона\s+\w+,\s+ко\w+|"
                     r"write|make|create|add|function|script)\b", re.IGNORECASE)
_FILE = re.compile(r"(?<![\w./\\-])[\w./\\-]*\w\.(?:csv|tsv|json)\b", re.IGNORECASE)

_SPLIT = re.compile(r"\b(?:раздели|разбий|split)\b", re.IGNORECASE)
_NO_HEADER = re.compile(r"\b(?:без|no|without)\b[^.\n]{0,20}(?:заглав\w+|header)", re.IGNORECASE)


def _number(cell: str, comma: bool) -> Decimal | None:
    try:
        value = Decimal(cell.strip().replace(",", ".") if comma else cell.strip())
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _shown(value: Decimal) -> str:
    return f"{value:f}".rstrip("0").rstrip(".") if "." in f"{value:f}" else f"{value:f}"


def _json_rows(text: str) -> list[list[str]]:
    """Списък от еднакви плоски обекти като таблица; друго — празно."""
    try:
        data = json.loads(text, parse_int=str, parse_float=str)
    except RecursionError:
        return []
    if not isinstance(data, list) or not data or not all(isinstance(d, dict) and list(d) == list(data[0]) for d in data):
        return []
    if not all(v is None or isinstance(v, (str, bool)) for d in data for v in d.values()):
        return []
    return [list(data[0]), *(["" if v is None else str(v) for v in d.values()] for d in data)]


def _table(name: str, workspace: Path) -> tuple[str, list[list[str]]]:
    """(разделител, редове) на таблица в проекта; без редове — няма такава или не се чете."""
    from genesis_agent import sandbox
    path = workspace / name
    try:
        if not path.resolve().is_relative_to(workspace.resolve()) or not path.is_file() \
                or path.stat().st_size > 5_000_000 or sandbox.file_secret_reason(path):
            return "", []
        text = path.read_text(encoding="utf-8-sig")
        if path.suffix.lower() == ".json":
            return ",", _json_rows(text)
        head = text.split("\n", 1)[0]
        mark = max((",", ";", "\t"), key=head.count)                # Excel на български пише с „;“ и 12,50
        return mark, [r for r in csv.reader(io.StringIO(text), delimiter=mark) if any(c.strip() for c in r)]
    except (OSError, ValueError, csv.Error):
        return "", []


def header_hint(request: str, workspace: Path) -> list[str]:
    """Жив qwen3:4b, 2027-01-01: „раздели people.csv по град“ → два файла без `name,city`."""
    names = list(dict.fromkeys(_FILE.findall(request)))
    here = [n for n in names if (workspace / n).is_file() and not n.lower().endswith(".json")]
    if len(here) != 1 or not (_SPLIT.search(request) or len(names) > 1) or _NO_HEADER.search(request):
        return []
    mark, rows = _table(here[0], workspace)
    if len(rows) < 2 or len(rows[0]) < 2 or any(_number(c, mark == ";") is not None or not c.strip() for c in rows[0]):
        return []
    # „Ана,София“ може и да е данни: заглавие е, ако е на латиница или под дума стоят числа.
    words = all(re.fullmatch(r"[A-Za-z_][\w .-]*", c.strip()) for c in rows[0])
    numbers = any(all(len(r) > i and _number(r[i], mark == ";") is not None for r in rows[1:]) for i in range(len(rows[0])))
    head = mark.join(rows[0])
    return [f"Във всеки нов .csv файл първият ред е „{head}“."] if (words or numbers) and len(head) <= 200 else []


_BY_MONTH = re.compile(r"\b(?:по\s+месеци|(?:за|на|през)\s+(?:всеки|отделните)\s+месец\w*|(?:by|per|each|every|for\s+(?:each|every))\s+month|monthly)\b", re.IGNORECASE)
_BY_WHAT = re.compile(r"\b(?:по|(?:за|на)\s+(?:всеки|всяка|всяко)|by|per|(?:for\s+)?(?:each|every))\s+(?:отделн\w+\s+)?[`'\"„“]?(?P<w>\w{3,})[`'\"“”]?", re.IGNORECASE)
_ISO_DATE = re.compile(r"(\d{4}-\d{2})-\d{2}(?:[T ].*)?|(\d{1,2})\.(\d{1,2})\.(\d{4})(?:\s.*)?")


def _groups(asked: str, mark: str, rows: list[list[str]]) -> tuple[str, list[str], str]:
    """(как се казва групата, групата на всеки ред, заявката без „по …“); ("", [], asked) — не се групира.

    „Сумата по месеци“ при пет реда модел от 4B я смята вярно, при шейсет — не."""
    if month := _BY_MONTH.search(asked):
        for i in range(len(rows[0])):
            dates = [_ISO_DATE.fullmatch(r[i].strip()) for r in rows[1:]]
            if all(dates):
                keys = [m[1] or f"{m[4]}-{int(m[3]):02d}" for m in dates if m]
                return "месеци", keys, asked[:month.start()] + " " + asked[month.end():]
    from genesis_agent.table_check import _named
    for m in _BY_WHAT.finditer(asked):
        word = m["w"].lower()
        fit = [i for i, h in enumerate(rows[0]) if (name := h.strip().lower()) and (name == word or re.fullmatch(_named(h), word, re.IGNORECASE) or len(name) > 3 and (word.startswith(name) or name.startswith(word)))]
        if len(fit) == 1 and any(_number(r[fit[0]], mark == ";") is None for r in rows[1:]):
            return rows[0][fit[0]].strip(), [r[fit[0]].strip() for r in rows[1:]], asked[:m.start()] + " " + asked[m.end():]
    return "", [], asked


_HOW_MANY = {"два": 2, "двама": 2, "двата": 2, "двете": 2, "двамата": 2, "три": 3, "трима": 3, "трите": 3, "тримата": 3, "четири": 4, "четирите": 4, "четиримата": 4, "пет": 5, "петте": 5,
             "петимата": 5, "десет": 10, "десетте": 10, "two": 2, "three": 3, "four": 4, "five": 5, "ten": 10}
_TOP = re.compile(r"(?<![\w.,])(?:(?P<n>\d{1,2})(?:-?т[ео])?|(?P<w>" + "|".join(sorted(_HOW_MANY, key=len, reverse=True)) + r"))(?![\w.,]*\d)\s+(?!(?:реда?|rows?|lines?)\b)", re.IGNORECASE)


_TIMES = r"[`'\"“”]?\s*(?:\*|×|x|х|по|times)\s*[`'\"„“]?"


def product_hint(request: str, workspace: Path) -> list[str]:
    """„Колко струват общо всички стоки в items.json (price * stock)?“ — 70 събираеми наум, над 200 s
    (жив qwen3:4b, 2027-01-02)."""
    names = list(dict.fromkeys(_FILE.findall(request)))
    asked = _FILE.sub(" ", request)
    if len(names) != 1 or not _STAT.search(asked) or _CHANGE.search(asked):
        return []
    mark, rows = _table(names[0], workspace)
    if len(rows) < 2 or any(len(r) != len(rows[0]) for r in rows):
        return []
    heads = [h.strip() for h in rows[0]]
    for i, a in enumerate(heads):
        for j, b in enumerate(heads):
            found = re.search(rf"(?<!\w){re.escape(a)}{_TIMES}{re.escape(b)}(?!\w)", asked, re.IGNORECASE) if a and b and i != j else None
            if not found or _PART.search(asked[:found.start()] + " " + asked[found.end():]):
                continue
            first, second = ([_number(r[k], mark == ";") for r in rows[1:]] for k in (i, j))
            parts = [x * y for x, y in zip(first, second, strict=True) if x is not None and y is not None]
            if len(parts) != len(rows) - 1:
                return []
            return [(f"Сметнато от Genesis в {names[0]} ({len(parts)} реда): сборът на {a} * {b} е: {_shown(sum(parts, Decimal(0)))}. {WHOLE_ANSWER}")]
    return []


def column_hint(request: str, workspace: Path) -> list[str]:
    """Само при точно една спомената числова колона и без условие кои редове."""
    names = list(dict.fromkeys(_FILE.findall(request)))
    asked = _FILE.sub(" ", request)
    by, keys = "", list[str]()
    if len(names) == 1 and (_BY_MONTH.search(asked) or _BY_WHAT.search(asked)):
        mark, rows = _table(names[0], workspace)
        if len(rows) > 2 and all(len(r) == len(rows[0]) for r in rows):
            by, keys, asked = _groups(asked, mark, rows)
    side = _SIDE.search(asked)
    if len(names) != 1 or not _STAT.search(asked) or _PART.search(_SIDE.sub(" ", asked)) or _CHANGE.search(asked):
        return []
    mark, rows = _table(names[0], workspace)
    if len(rows) < 2 or any(len(r) != len(rows[0]) for r in rows):
        return []
    said = [i for i, name in enumerate(rows[0]) if name.strip()
            and re.search(rf"(?<!\w){re.escape(name.strip())}(?!\w)", asked, re.IGNORECASE)]
    if len(said) > 1:                               # Which day has the lowest sum?
        said = [i for i in said if not _NOT_A_VALUE.fullmatch(rows[0][i].strip())] or said
    if not said:
        # „средната оценка“, а колоната е grade: единствената с числа (жив qwen3:4b, 2027-01-01).
        said = [i for i in range(len(rows[0])) if all(_number(r[i], mark == ";") is not None for r in rows[1:])]
        # day,sum: и двете са числа, но денят не се сумира (жив qwen3:4b, 2027-01-02).
        said = [i for i in said if not _NOT_A_VALUE.fullmatch(rows[0][i].strip())] if len(said) > 1 else said
        if len(said) == 1 and (_NOT_A_VALUE.fullmatch(rows[0][said[0]].strip()) or _number(rows[0][said[0]], mark == ";") is not None):
            return []
    if len(said) != 1:
        return []
    cells = [r[said[0]] for r in rows[1:]]
    values = [v for c in cells if (v := _number(c, mark == ";")) is not None]
    empty = sum(not c.strip() for c in cells)
    if not values or len(values) + empty != len(cells):
        return []
    total = sum(values, Decimal(0))
    mean = round(total / len(values), 4)
    if by:
        sums: dict[str, list[Decimal]] = {}
        for key, c in zip(keys, cells, strict=True):
            sums.setdefault(key, []).extend([v] if (v := _number(c, mark == ";")) is not None else [])
        if len(sums) > 40:
            return []
        mean_too = re.search(r"\b(?:средн\w*|average|mean)\b", asked, re.IGNORECASE)
        said_by = [f"{k or '(празно)'}: {_shown(sum(v, Decimal(0)))}" + (f" (средно {_shown(round(sum(v, Decimal(0)) / len(v), 4))} от {len(v)} реда)" if mean_too and v else "")
                   for k, v in (sorted(sums.items()) if by == "месеци" else sums.items())]
        # С „общо 1830“ накрая отговорът беше само „1830“, без месеците (жив qwen3:4b, 2027-01-02, 3 от 3).
        return [(f"Сметнато от Genesis за {rows[0][said[0]].strip()} в {names[0]} по {by} ({len(values)} реда): {'; '.join(said_by)}. Кажи числото за всяка група, не сбора им. "
                 f"{WHOLE_ANSWER}")]
    near = ""
    if side and said[0] != 0:
        picked = [f"{r[0].strip()} ({r[said[0]].strip()})" for r in rows[1:] if (v := _number(r[said[0]], mark == ";")) is not None
                  and (v * len(values) < total if side["low"] else v * len(values) > total)]
        near = f"; {'под' if side['low'] else 'над'} средното: {', '.join(picked) or 'няма'}" if len(picked) <= 20 else ""
    # „В кой ден е най-голям?“ — стойността не стига: каза ден 37, а бяха 7 и 57 (същата проба).
    edge = ""
    if said[0] != 0 and (most := _EDGE.search(asked)):
        top = min(values) if most["low"] else max(values)
        who = [r[0].strip() for r in rows[1:] if _number(r[said[0]], mark == ";") == top]
        edge = f"; {'най-малкото' if most['low'] else 'най-голямото'} е при {rows[0][0].strip()} {', '.join(who)}" if len(who) <= 10 else ""
        # „Кои са петте клиента с най-голяма sum“ — подреждане на 80 реда наум, 66 s (същият ден).
        many = _TOP.search(asked)
        if many and (count := int(many["n"] or 0) or _HOW_MANY.get((many["w"] or "").lower(), 0)) and 1 < count < len(values) and not empty:
            ranked_rows = sorted(zip(values, (r[0].strip() for r in rows[1:]), strict=True), key=lambda x: x[0], reverse=not most["low"])
            if len({who for _, who in ranked_rows}) == len(ranked_rows):
                rest = [who for v, who in ranked_rows[count:] if v == ranked_rows[count - 1][0]]
                return [(f"Сметнато от Genesis: {count} с {'най-малко' if most['low'] else 'най-голямо'} {rows[0][said[0]].strip()} в {names[0]} са "
                         f"{'; '.join(f'{who}: {_shown(v)}' for v, who in ranked_rows[:count])}." + (f" Със същата стойност като последния са и: {', '.join(rest[:10])}." if rest else "")
                         + f" {WHOLE_ANSWER}")]
    # „Кой клиент е похарчил най-много общо?“ при два реда на клиент: най-големият РЕД беше 20 и
    # точно той стана отговорът, вместо сборът 25 (жив qwen3:4b, 2027-01-02).
    groups: dict[str, Decimal] = {}
    if said[0] != 0 and not all(_number(r[0], mark == ";") is not None for r in rows[1:]):
        for r in rows[1:]:
            groups[r[0].strip()] = groups.get(r[0].strip(), Decimal(0)) + (_number(r[said[0]], mark == ";") or Decimal(0))
    if 1 < len(groups) < len(rows) - 1 and len(groups) <= 20:
        ranked = sorted(groups.items(), key=lambda g: -g[1])
        edge = f"; общо по {rows[0][0].strip()}, от най-много към най-малко: {', '.join(f'{who} {_shown(v)}' for who, v in ranked)}"
        return [(f"Сметнато от Genesis за {rows[0][said[0]].strip()} в {names[0]} ({len(values)} реда): сума {_shown(total)}, "
                f"средно на ред {_shown(mean)}, най-малък ред {_shown(min(values))}, най-голям ред {_shown(max(values))}{edge}.")]
    return [f"Сметнато от Genesis за {rows[0][said[0]].strip()} в {names[0]} ({len(values)} числа"
            + (f", {empty} празни" if empty else "") + f"): сума {_shown(total)}, средно {_shown(mean)}, "
            f"най-малко {_shown(min(values))}, най-голямо {_shown(max(values))}{edge}{near}."]


_MARKS_ASK = re.compile(r"\b(?:кои|какви|колко|къде|намери|изброй|покажи|списък|which|what|where|list|find|show|how\s+many)\b[^\n]{0,40}?(?P<m>\b(?:TODO|FIXME|XXX|HACK)\b)"
                        r"|(?P<m2>\b(?:TODO|FIXME|XXX|HACK)\b)[^\n]{0,40}?\b(?:на\s+ко[ий]\s+ред|which\s+lines?)", re.IGNORECASE)
_CODE_FILE = re.compile(r"(?<![\w./\\-])[\w./\\-]*\w\.\w{1,8}\b")


def marks_hint(request: str, workspace: Path) -> list[str]:
    """„Кои TODO има в w.py и на кои редове?“ Жив qwen3:4b, 2027-01-02: прочете файла и каза
    ред 6 вместо 7 — редовете не ги брои вярно, а са точен факт."""
    from genesis_agent import sandbox
    asked = _MARKS_ASK.search(request)
    names = list(dict.fromkeys(_CODE_FILE.findall(request)))
    if not asked or len(names) != 1:
        return []
    mark, path = (asked["m"] or asked["m2"]).upper(), workspace / names[0]
    try:
        if not path.is_file() or path.stat().st_size > 2_000_000 or sandbox.file_secret_reason(path):
            return []
        rows = path.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return []
    found = [(i, ln[ln.upper().index(mark):].strip()) for i, ln in enumerate(rows, 1) if re.search(rf"\b{mark}\b", ln, re.IGNORECASE)]
    if len(found) > 40:
        return []
    from genesis_agent.notifier import redact
    said = "; ".join(f"ред {i}: {redact(text)[:100]}" for i, text in found) or "няма нито един"
    return [f"{mark} в {names[0]} ({len(found)}): {said}."]


_USES_ASK = re.compile(r"\b(?:къде|where)\b[^\n]{0,30}?\b(?:(?P<calls>вика\w*|извиква\w*|call(?:ed|s)?)|(?:из)?ползва\w*|use[ds]?)\b", re.IGNORECASE)
_NAME = re.compile(r"(?<![\w./\\-])[A-Za-z_]\w*(?![\w./\\-]*\.\w)")


def uses_hint(request: str, workspace: Path) -> list[str]:
    """„Къде се вика load? Кажи файл и ред.“ Жив qwen3:4b, 2027-01-02: прочете и трите файла и каза
    a.py 3 и 4 вместо 5, c.py 2 вместо 3, а самото def в b.py брои за викане."""
    from genesis_agent.notifier import redact
    from genesis_skills import _few_files
    asked = _USES_ASK.search(request)
    if not asked:
        return []
    files = [f for f in _few_files(workspace, 200).split(", ") if f.endswith(".py")]
    trees = {}
    for f in files:
        try:
            if (workspace / f).stat().st_size < 500_000:
                text = (workspace / f).read_text(encoding="utf-8")
                trees[f] = (ast.parse(text), text.splitlines())
        except (OSError, SyntaxError, ValueError, RecursionError):
            return []                       # непълен отговор е по-лош от никакъв
    made = [(f, n.lineno, n.name) for f, (tree, _) in trees.items() for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)]
    names = [x for x in dict.fromkeys(_NAME.findall(request)) if any(x == d[2] for d in made)]
    if len(names) != 1 or sum(d[2] == names[0] for d in made) != 1:
        return []                           # две функции с едно име: коя се вика, не се вижда от името
    name, found = names[0], []
    for f, (tree, rows) in trees.items():
        nodes = [n.func for n in ast.walk(tree) if isinstance(n, ast.Call)] if asked["calls"] else list(ast.walk(tree))
        at = {n.end_lineno or n.lineno for n in nodes if isinstance(n, ast.Name) and n.id == name or isinstance(n, ast.Attribute) and n.attr == name}
        found += [f"{f} ред {i}: {redact(rows[i - 1].strip())[:100]}" for i in sorted(at)]
    if len(found) > 30:
        return []
    where = next(f"{f} ред {i}" for f, i, n in made if n == name)
    return [f"{name} е дефинирана в {where} и се {'вика' if asked['calls'] else 'ползва'} на {len(found)} места: {'; '.join(found)}."
            if found else f"{name} е дефинирана в {where} и не се {'вика' if asked['calls'] else 'ползва'} никъде в .py файловете."]


_CALLERS_ASK = re.compile(r"\b(?:кои|кой|коя|which|what|who)\b[^\n]{0,40}?\b(?:вика\w*|извиква\w*|(?:из)?ползва\w*|call(?:s|ed)?|uses?)\b", re.IGNORECASE)


def callers_hint(request: str, workspace: Path) -> list[str]:
    """„Кои функции в big.py ползват f7?“ — „f10 и f19“ вместо total и report: търсенето дава само
    номер на ред, а чия функция е там, моделът си измисли (жив qwen3:4b, 2027-01-02)."""
    files = [f for f in dict.fromkeys(_CODE_FILE.findall(request)) if f.endswith(".py")]
    asked = _CODE_FILE.sub(" ", request)
    if len(files) != 1 or not _CALLERS_ASK.search(asked) or re.search(r"\b(?:поправи|смени|изтрий|махни|преименувай|добави|напиши|fix|change|delete|remove|rename|add|write|не|not|don't)\b", asked, re.IGNORECASE):
        return []
    try:
        path = workspace / files[0]
        if not path.resolve().is_relative_to(workspace.resolve()) or not path.is_file() or path.stat().st_size > 1_000_000:
            return []
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError, RecursionError):
        return []
    defs = (ast.FunctionDef, ast.AsyncFunctionDef)
    made = [n.name for n in ast.walk(tree) if isinstance(n, (*defs, ast.ClassDef))]
    names = [x for x in dict.fromkeys(_NAME.findall(asked)) if made.count(x) == 1]
    if len(names) != 1:
        return []
    users: dict[str, int] = {}

    def walk(node: ast.AST, inside: str) -> None:
        for n in ast.iter_child_nodes(node):
            if isinstance(n, ast.Name) and n.id == names[0] or isinstance(n, ast.Attribute) and n.attr == names[0]:
                users.setdefault(inside or "кодът извън функции", n.end_lineno or n.lineno)
            walk(n, f"{inside}.{n.name}".strip(".") if isinstance(n, (*defs, ast.ClassDef)) else inside)
    walk(tree, "")
    if len(users) > 30:
        return []
    found = ", ".join(f"{who} (ред {at})" for who, at in users.items())
    # „… и безопасно ли е да го махна?“ → преписа „Това е целият отговор“ и пропусна втората половина (жив qwen3:4b, 2027-01-02).
    enough = "Отговори и на останалото от въпроса." if re.search(r"\b(?:и|and)\b", request, re.IGNORECASE) else WHOLE_ANSWER
    return [f"{names[0]} в {files[0]} се ползва от: {found}. {enough}" if users else f"{names[0]} не се ползва никъде в {files[0]}. {enough}"]


_BIGGEST = frozenset({"max", "min", "sorted", "sort", "nlargest", "nsmallest"})


_REMOVE_ASK = re.compile(r"\s*(?:(?:кой|какво|кои|къде)\s+(?:функции\s+)?(?:се\s+)?(?:(?:из)?ползва\w*|(?:из)?вика\w*)\s+(?P<a>[A-Za-z_]\w*)(?:\(\))?(?:\s+(?:в|във|от)\s+[\w./-]+\.py)?\s*(?:,\s*и|,|и)\s+)?"
                         r"(?:безопасно\s+ли\s+е\s+да|мога\s+ли(?:\s+спокойно)?\s+да|ще\s+(?:се\s+)?(?:счупи|гръмне)\s+ли\s+нещо,?\s+ако)\s+(?:(?:го|я)\s+)?(?:махна|изтрия|премахна)"
                         r"(?:\s+(?:функцията\s+|класа\s+)?[`'\"]?(?P<b>[A-Za-z_]\w*)(?:\(\))?[`'\"]?)?(?:\s+(?:в|във|от)\s+[\w./-]+\.py)?\s*\??\s*", re.IGNORECASE)


def moved_data_hint(request: str, workspace: Path) -> list[str]:
    """„чете от items.json вместо от списъка в кода“, а файла още го няма: форматът е списъкът от кода.

    Жив qwen3:4b, 2027-01-02, 2 от 2: измисли `{"items": [...]}` и четеше data["items"] — истинският
    items.json, който е просто списък, гърмеше с TypeError."""
    names = list(dict.fromkeys(re.findall(r"(?<![\w./\\-])[\w-]+\.(?:py|json)\b", request)))
    code, data = [n for n in names if n.endswith(".py")], [n for n in names if n.endswith(".json")]
    if len(code) != 1 or len(data) != 1 or (workspace / data[0]).exists() \
            or not re.search(r"\b(?:вместо|instead)\b", request, re.IGNORECASE) or not re.search(r"\b(?:чет\w+|зарежда\w*|взима\w*|взема\w*|reads?|loads?)\b", request, re.IGNORECASE):
        return []
    try:
        tree = ast.parse((workspace / code[0]).read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError, RecursionError):
        return []
    found = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.List, ast.Dict)):
            try:
                value = ast.literal_eval(node)
            except (ValueError, TypeError, RecursionError):
                continue
            if value and isinstance(value, list) and all(isinstance(x, dict) for x in value):
                found.append(value)
    if len(found) != 1:
        return []
    try:
        text = json.dumps(found[0], ensure_ascii=False)
    except (TypeError, ValueError):
        return []
    if len(text) > 1500:
        return []
    return [f"{data[0]} още го няма. Запиши го с [WRITE_FILE: {data[0]}] точно така: {text} — самият списък, без ключ около него; в {code[0]} го прочети с json.load(f) направо като списък."]


def text_recipe_hint(request: str, workspace: Path) -> list[str]:
    """Двойни интервали и препинателни знаци в .py: готовият израз.

    Жив qwen3:4b, 2027-01-02: `re.split(r'(\\s{2,})', text)` → words('a  b c') = 2; при „да маха и
    препинателните знаци“ редица от .replace махна и тиретата: „Hello, World!“ → helloworld."""
    names = list(dict.fromkeys(re.findall(r"(?<![\w./\\-])[\w-]+\.py\b", request)))
    if len(names) != 1:
        return []
    try:
        source = (workspace / names[0]).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return []
    said = []
    if re.search(r"\.split\(([\"']) \1\)", source) and re.search(r"(?:двойн|няколко|много|излишн|поредн|повече)\w*\s+(?:\w+\s+)?(?:интервал|шпаци)|(?:double|multiple|extra|consecutive)\s+spaces", request, re.IGNORECASE):
        said.append('Поправката е само `.split()` без аргумент вместо `.split(" ")`: така поредните интервали се броят за един, а празен текст дава 0.')
    if re.search(r"\b(?:маха\w*|махн\w*|премахва\w*|чисти|без|изтрива\w*|remove\w*|strips?|without)\b[^.\n]{0,30}(?:препинателн|пунктуац|punctuation)", request, re.IGNORECASE):
        said.append("Препинателните знаци се махат наведнъж с `re.sub(r\"[^\\w\\s]\", \"\", text)` (с `import re` най-горе) — първо това, после старите замени, за да останат тиретата от тях.")
    return said


def removal_hint(request: str, workspace: Path) -> list[str]:
    """„Безопасно ли е да махна b?“ → „Да, безопасно е“, а a() го вика и гърми (жив qwen3:4b, 2027-01-02)."""
    from genesis_agent.notifier import redact
    from genesis_skills import _few_files
    asked = _REMOVE_ASK.fullmatch(request or "")
    if not asked or not (asked["a"] or asked["b"]) or asked["a"] and asked["b"] and asked["a"] != asked["b"]:
        return []
    name = asked["b"] or asked["a"]
    files = [f for f in _few_files(workspace, 200).split(", ") if f.endswith(".py")]
    made: list[tuple[str, ast.stmt]] = []
    found: list[str] = []
    defs = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    for f in files:
        try:
            if (workspace / f).stat().st_size > 1_000_000:
                return []
            text = (workspace / f).read_text(encoding="utf-8")
            tree = ast.parse(text)
        except (OSError, SyntaxError, ValueError, RecursionError):
            return []                       # непълен отговор е по-лош от никакъв
        rows = text.splitlines()
        own = [n for n in tree.body if isinstance(n, defs) and n.name == name]
        made += [(f, n) for n in own]
        # Рекурсията вътре в самата функция си отива с нея.
        inside = {id(x) for n in own for x in ast.walk(n)}
        at = set()
        for n in ast.walk(tree):
            if id(n) in inside:
                continue
            if isinstance(n, ast.Constant) and n.value == name or isinstance(n, defs) and n.name == name \
                    or isinstance(n, ast.Name) and n.id == name and not isinstance(n.ctx, ast.Load) or isinstance(n, ast.arg) and n.arg == name:
                return []                   # getattr(x, "b"), __all__, метод или променлива със същото име: не се знае
            if isinstance(n, ast.Name) and n.id == name or isinstance(n, ast.Attribute) and n.attr == name or isinstance(n, ast.ImportFrom) and any(a.name == name for a in n.names):
                at.add(n.lineno)
        found += [f"{f} ред {i}: {redact(rows[i - 1].strip())[:100]}" for i in sorted(at)]
    if len(made) != 1 or len(files) >= 200 or made[0][1].decorator_list or re.match(r"test|main$|__", name):  # type: ignore[attr-defined]
        return []
    where = f"{name} ({made[0][0]} ред {made[0][1].lineno})"
    if found:
        more = f" и още {len(found) - 12}" if len(found) > 12 else ""
        return [f"Сметнато от Genesis: не е безопасно: {where} се ползва на {len(found)} {'място' if len(found) == 1 else 'места'} — {'; '.join(found[:12])}{more}. Махне ли се, там ще гръмне; първо смени тези редове. {WHOLE_ANSWER}"]
    return [f"Сметнато от Genesis: по кода е безопасно: {where} не се ползва никъде другаде в {len(files)} .py файла. Ползване извън проекта не се вижда оттук. {WHOLE_ANSWER}"]


def text_numbers_hint(request: str, workspace: Path) -> list[str]:
    """Числа от CSV, сравнени като текст ('90' > '1200').

    Жив qwen3:4b, 2027-01-02, „rep.py казва Ана, а не който има най-голяма сума“: прочете и двата
    файла и 150 s обясняваше, че „кодът не е грешен“; поправката дойде, когато времето свърши."""
    names = [f for f in dict.fromkeys(_CODE_FILE.findall(request)) if f.endswith(".py")]
    if len(names) != 1:
        return []
    try:
        path = workspace / names[0]
        text = path.read_text(encoding="utf-8") if path.is_file() and path.stat().st_size < 500_000 else ""
        tree = ast.parse(text)
    except (OSError, SyntaxError, ValueError, RecursionError):
        return []
    # Едно int()/float() някъде във файла: може вече да са превърнати при четенето.
    if "csv" not in text or any(isinstance(n, ast.Name) and n.id in ("int", "float", "Decimal") for n in ast.walk(tree)):
        return []
    found = []
    for n in ast.walk(tree):
        name = (n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")) if isinstance(n, ast.Call) else ""
        key = next((k.value for k in n.keywords if k.arg == "key"), None) if isinstance(n, ast.Call) and name in _BIGGEST else None
        if isinstance(key, ast.Lambda) and isinstance(key.body, ast.Subscript) and isinstance(key.body.value, ast.Name) \
                and key.body.value.id in {a.arg for a in key.args.args}:
            found.append((key.lineno, ast.unparse(key.body), name))
    column = re.search(r"\['([^']+)'\]", found[0][1]) if len(found) == 1 else None
    if not column or not _all_numbers(workspace, text, column[1]):
        return []
    line, what, name = found[0]
    return [f"В {names[0]}, ред {line}, {name} сравнява {what} като ТЕКСТ (от csv всичко е текст: '90' > '1200'). Трябва float({what})."]


def _all_numbers(workspace: Path, code: str, column: str) -> bool:
    """Колоната е от числа в единствения CSV, който кодът назовава; имена се сравняват като текст с право."""
    files = set(re.findall(r"""['"]([\w./-]+\.csv)['"]""", code))
    if len(files) != 1:
        return False
    rows = _table(files.pop(), workspace)[1]
    if not rows or column not in [c.strip() for c in rows[0]]:
        return False
    at = [c.strip() for c in rows[0]].index(column)
    cells = [r[at].strip() for r in rows[1:] if len(r) > at]
    return bool(cells) and all(re.fullmatch(r"-?\d+(?:\.\d+)?", c) for c in cells)


_DIGITS_ASK = re.compile(r"(?<![\d.,])(?P<n>[1-9]\d?)[\s-]*(?:цифр\w+|digits?)\b[^.\n]{0,40}?\b(?:започва\w*|почва\w*|start\w*|begin\w*)\s+(?:със|с|with)\s+[`'\"„“]?(?P<p>\d+)\b"
                         r"|\b(?:започва\w*|почва\w*|start\w*|begin\w*)\s+(?:със|с|with)\s+[`'\"„“]?(?P<p2>\d+)\b[^.\n]{0,40}?(?<![\d.,])(?P<n2>[1-9]\d?)[\s-]*(?:цифр\w+|digits?)\b", re.IGNORECASE)


def digits_hint(request: str) -> list[str]:
    """„10 цифри, започват с 08“. Жив qwen3:4b, 2027-01-02: `08\\d{7}` (девет цифри), провери го с
    измислени деветцифрени номера и 200 s не разбра защо не е наред."""
    if not (m := _DIGITS_ASK.search(request)):
        return []
    start, many = m["p"] or m["p2"], int(m["n"] or m["n2"])
    rest = many - len(start)
    if rest < 1:
        return []
    return [(f"{many} цифри, започващи с {start}, са {start} и още {rest}: в regex {start}\\d{{{rest}}}; "
            f"в текст — (?<!\\d){start}\\d{{{rest}}}(?!\\d), за да не хване част от по-дълго число.")]


_BROKEN_ASK = re.compile(r"\b(?:не\s+(?:тръгва|работи|се\s+пуска|върви|стартира)|гърми|пада|счупен\w*|оправи|поправи|грешка|fix|broken|crash\w*|fails?|error|"
                         r"(?:doesn'?t|does\s+not|won'?t)\s+(?:work|run|start))\b", re.IGNORECASE)


def imports_hint(request: str, workspace: Path) -> list[str]:
    """„python run.py не тръгва“. Жив qwen3:4b, 2027-01-02: реши, че helper.py го няма, после добави
    втора функция до сгрешената и 200 s не стигнаха. Липсващото име се вижда от двата файла."""
    names = [n for n in dict.fromkeys(_CODE_FILE.findall(request)) if n.endswith(".py")]
    if len(names) != 1 or not _BROKEN_ASK.search(request):
        return []
    path = workspace / names[0]
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError, RecursionError):
        return []
    for node in tree.body:
        if not isinstance(node, ast.ImportFrom) or node.level or not node.module:
            continue
        other = path.parent / (node.module.replace(".", "/") + ".py")
        try:
            made = ast.parse(other.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, ValueError, RecursionError):
            continue
        has = {x.id for x in ast.walk(made) if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store)}
        defs = [x.name for x in made.body if isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
        has |= {x.name for x in ast.walk(made) if isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
        has |= {(a.asname or a.name).split(".")[0] for x in ast.walk(made) if isinstance(x, (ast.Import, ast.ImportFrom)) for a in x.names}
        if "*" in has or "__getattr__" in has or (other.parent / other.stem).is_dir():
            continue
        where = other.relative_to(workspace).as_posix()
        for a in node.names:
            if a.name == "*" or a.name in has:
                continue
            near = difflib.get_close_matches(a.name, defs, 1, 0.6)
            fix = (f"само {near[0]} — едното име е сгрешено. Прочети {where} и преименувай {near[0]} на {a.name}, не добавяй втора функция."
                   if near else f"има само: {', '.join(defs[:10]) or 'нито една функция'}.")
            return [f"{names[0]} внася {a.name} от {where}, а там такова име няма, {fix}"]
    return []


_LEVELS = {"ERROR": r"грешк\w*|ERRORS?", "WARN": r"предупрежден\w*|WARN(?:ING)?S?"}
_LEVEL_ASK = re.compile(r"\b(?:колко|брой|брои|преброй|кои|коя|кой|which|how\s+many|count|most)\b", re.IGNORECASE)
_LEVEL_OTHER = re.compile(r"\b(?:напиши|поправи|оправи|махни|изтрий|запиши|извади|скрипт\w*|функци\w*|програм\w*|между|след|преди|без|освен|първ\w*|последн\w*|реда?|"
                          r"write|fix|remove|delete|save|extract|script|function|between|after|before|without|except|first|last|lines?)\b", re.IGNORECASE)
_LOG_FILE = re.compile(r"(?<![\w./\\-])[\w./\\-]*\w\.(?:log|txt)\b", re.IGNORECASE)
_LOG_BY = re.compile(r"\b(?:(?:в|на|от|in)\s+)?(?:кой|кое|коя|всеки|всяка|which|each|every|по|per|by)\s+(?P<w>[^\W\d]{3,})", re.IGNORECASE)


def log_hint(request: str, workspace: Path) -> list[str]:
    """„Колко грешки (ERROR) има в app.log и в кой модул са най-много?“ Жив qwen3:4b, 2027-01-02, 150 реда:
    „15, по 3 във всеки модул“, а са 38 — разпределението беше измислено, за да излезе равно."""
    from genesis_agent import sandbox
    from genesis_agent.notifier import redact
    names = list(dict.fromkeys(_LOG_FILE.findall(request)))
    asked = _LOG_FILE.sub(" ", request)
    levels = [level for level, rx in _LEVELS.items() if re.search(rf"\b(?:{rx})\b", asked, re.IGNORECASE)]
    if len(names) != 1 or len(levels) != 1 or not _LEVEL_ASK.search(asked) or _LEVEL_OTHER.search(asked) or re.search(r"\d", asked):
        return []
    path = workspace / names[0]
    try:
        if not path.resolve().is_relative_to(workspace.resolve()) or not path.is_file() or path.stat().st_size > 5_000_000 or sandbox.file_secret_reason(path):
            return []
        rows = path.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return []
    mark = re.compile(r"\bERROR\b" if levels[0] == "ERROR" else r"\bWARN(?:ING)?\b")
    found = [ln for ln in rows if mark.search(ln)]
    if not found:
        return []
    level = (mark.search(found[0]) or [""])[0]
    groups: dict[str, int] = {}
    by = ""
    for m in _LOG_BY.finditer(asked):
        word = m["w"].lower()
        if re.fullmatch(_LEVELS[levels[0]], word, re.IGNORECASE):
            keys = [redact(re.sub(r"^[\s:\]|-]+", "", ln[x.end():]).strip())[:80] for ln in found if (x := mark.search(ln))]
        elif re.fullmatch(r"час\w*|hours?", word):
            keys = [f"{x[1]}:00" for ln in found if (x := re.search(r"(?<![\d:])(\d{2}):\d{2}(?::\d{2})?\b", ln))]
        elif re.fullmatch(r"ден\w*|дни\w*|дат\w*|days?|dates?", word):
            keys = [x[0] for ln in found if (x := re.search(r"\b\d{4}-\d{2}-\d{2}\b", ln))]
        else:
            stem = word[:max(4, len(word) - 2)]
            hits = [re.findall(rf"(?<![\w-]){re.escape(stem)}[\w.-]*", ln, re.IGNORECASE) for ln in found]
            keys = [h[0] for h in hits if len(h) == 1]
        if len(keys) == len(found) and 1 <= len(set(keys)) <= 30:
            by = word
            for key in keys:
                groups[key] = groups.get(key, 0) + 1
            break
    if not by:
        return [f"Преброено от Genesis: {len(found)} реда в {names[0]} са с {level}."]
    ranked = sorted(groups.items(), key=lambda g: -g[1])
    top = [k for k, n in ranked if n == ranked[0][1]]
    return [(f"Преброено от Genesis: {len(found)} реда в {names[0]} са с {level}; по {by}: {', '.join(f'{k} — {n}' for k, n in ranked)}. "
            f"Най-много: {', '.join(top)} ({'по ' if len(top) > 1 else ''}{ranked[0][1]}). {WHOLE_ANSWER}")]


_TOOK = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s?(ms|мс|s|sec|сек|с)\b")
_LONGEST_ASK = re.compile(r"\bнай-?\s?(?:(?P<slow>бавн\w*|дълг\w*|продължителн\w*)|бърз\w*|кратк\w*)|\b(?:(?P<slow2>slowest|longest)|fastest|shortest|quickest)\b", re.IGNORECASE)


def slowest_hint(request: str, workspace: Path) -> list[str]:
    """„Коя е най-бавната заявка в web.log?“ — „974 ms, /p2“ вместо 994 ms, /p4 (жив qwen3:4b, 2027-01-02, 150 реда)."""
    from genesis_agent.notifier import redact
    asked = _LOG_FILE.sub(" ", request)
    want = _LONGEST_ASK.search(asked)
    if not want or _LEVEL_OTHER.search(asked) or re.search(r"\d|\b(?:дума|думата|име|word|name|средн\w*|average)\b", asked, re.IGNORECASE) or len(_LONGEST_ASK.findall(asked)) != 1:
        return []
    name, rows = _log_rows(request, workspace)
    took = [(float(m[0][0]), m[0][1], i, ln) for i, ln in enumerate(rows, 1) if len(m := _TOOK.findall(ln)) == 1]
    if len(took) < 2 or len(took) * 2 < len(rows) or len({t[1] for t in took}) != 1:
        return []
    top = (max if want["slow"] or want["slow2"] else min)(t[0] for t in took)
    best = [f"{redact(ln.strip())[:200]} (ред {i})" for n, _, i, ln in took if n == top]      # без номера: „и е първият ред в лога“
    return [(f"Преброено от Genesis: {top:g} {took[0][1]} е {'най-много' if want['slow'] or want['slow2'] else 'най-малко'} в {name}, {'редът е' if len(best) == 1 else f'{len(best)} реда'}: "
             f"{' ┊ '.join(best[:5])}. Кажи и кой ред е, и числото. {WHOLE_ANSWER}")]


def _log_rows(request: str, workspace: Path) -> tuple[str, list[str]]:
    from genesis_agent import sandbox
    names = list(dict.fromkeys(_LOG_FILE.findall(request)))
    path = workspace / names[0] if len(names) == 1 else workspace
    try:
        if not path.resolve().is_relative_to(workspace.resolve()) or not path.is_file() or path.stat().st_size > 5_000_000 or sandbox.file_secret_reason(path):
            return "", []
        return names[0], path.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return "", []


_STATUS_BY = {r"адрес\w*|url\w*|път(?:ища)?|страниц\w*|paths?|pages?|endpoints?|routes?": re.compile(r"(?<=[\s\"])(/[^\s\"?#]*)"),
              r"ip(?:-?та)?": re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])")}


def status_hint(request: str, workspace: Path) -> list[str]:
    """„Колко пъти има 404 в web.log и за кои адреси?“ — 9 адреса, изброени по три пъти (2027-01-02)."""
    from genesis_agent.notifier import redact
    asked = _LOG_FILE.sub(" ", request)
    codes = re.findall(r"(?<![\w.])[1-5]\d\d(?![\w.])", asked)
    by = [rx for words, rx in _STATUS_BY.items() if re.search(rf"\b(?:{words})\b", asked, re.IGNORECASE)]
    if len(codes) != 1 or len(by) != 1 or not _LEVEL_ASK.search(asked) or _LEVEL_OTHER.search(asked) or len(re.findall(r"\d+", asked)) != 1:
        return []
    name, rows = _log_rows(request, workspace)
    found = [ln for ln in rows if re.search(rf"(?<=\s){codes[0]}(?=\s|$)", ln)]
    keys = [redact(h[0])[:100] for ln in found if len(h := by[0].findall(ln)) == 1]
    if not found or len(keys) != len(found) or len(set(keys)) > 40:
        return []
    counts = {k: keys.count(k) for k in dict.fromkeys(keys)}
    return [f"Преброено от Genesis: {len(found)} реда в {name} са с {codes[0]}: {', '.join(f'{k} — {n}' for k, n in sorted(counts.items(), key=lambda g: -g[1]))}. {WHOLE_ANSWER}"]


_SIZE_ASK = re.compile(r"\bна[йи]-?\s?(?:(?P<low>мал\w+)|голе?м\w+|теж\w+)\s+(?:(?P<ext>\.?[A-Za-z0-9]{1,5})\s+)?файл\w*"
                       r"|\bфайл\w*\b[^\n?]{0,40}\b(?:на[йи]-?\s?(?:много\s+(?:място|памет)|голе?м\w+))"
                       r"|\b(?:largest|biggest|heaviest|(?P<low2>smallest))\s+(?:(?P<ext2>\.?[A-Za-z0-9]{1,5})\s+)?files?\b", re.IGNORECASE)
_SIZE_LIMITS = re.compile(r"\b(?:напиши|направи|създай|добави|изтрий|махни|премести|раздели|функци\w*|скрипт\w*|програм\w*|клас\w*|ред(?:а|ове)|"
                          r"write|create|make|add|delete|remove|move|split|function|script|lines?)\b", re.IGNORECASE)
_IN_DIR = re.compile(r"\b(?:в|във|in|under)\s+(?:папка(?:та)?\s+|the\s+)?[`'\"„“]?(?P<d>[\w.-]+(?:/[\w.-]+)*)/?[`'\"“”]?", re.IGNORECASE)


def sizes_hint(request: str, workspace: Path) -> list[str]:
    """„Кой е най-големият файл тук и колко е голям?“ Жив qwen3:4b, 2027-01-02: прочете трите файла
    (100 s) и си измисли размерите — 12000 байта вместо 40000. Размерът се пита от диска, не се чете."""
    from genesis_agent import sandbox
    from genesis_skills import _SKIP_DIRS
    asked = _SIZE_ASK.search(request)
    if not asked or _SIZE_LIMITS.search(request):
        return []
    root, where = workspace, ""
    for m in _IN_DIR.finditer(request):
        if ".." not in m["d"] and (workspace / m["d"]).is_dir() and not (workspace / m["d"]).is_symlink():
            root, where = workspace / m["d"], f" в {m['d']}"
            break
    if where and sandbox.sensitive_path_reason(root.as_posix() + "/"):
        return []
    ext = (asked["ext"] or asked["ext2"] or "").lower().lstrip(".")
    sizes: list[tuple[int, str]] = []
    skipped: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(root):
        at = Path(dirpath)
        skipped.update(d for d in dirnames if d in _SKIP_DIRS)
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and d != "genesis_data" and not sandbox.sensitive_path_reason((at / d).as_posix() + "/")]
        for f in filenames:
            try:
                if (not ext or f.lower().endswith("." + ext)) and not (at / f).is_symlink() and not sandbox.file_secret_reason(at / f):
                    sizes.append(((at / f).stat().st_size, (at / f).relative_to(workspace).as_posix()))
            except OSError:
                continue
        if len(sizes) > 20_000:
            return []
    if not sizes:
        return []
    low = asked["low"] or asked["low2"]
    sizes.sort(key=lambda x: (x[0] if low else -x[0], x[1]))
    said = "; ".join(f"{name} — {size} байта" + (f" ({size / 1024:.1f} KB)" if size >= 1024 else "") for size, name in sizes[:5])
    kind = f" .{ext}" if ext else ""
    return [f"Измерено от Genesis{where}: {'най-малките' if low else 'най-големите'}{kind} файлове са {said}"
            + (f"; без {', '.join(sorted(skipped))}" if skipped else "") + f". {WHOLE_ANSWER}"]


def missing_numbers(hint: str, reply: str) -> str:
    """Сметнатото от Genesis, ако в отговора липсва някое от числата му; "" — предадени са.

    Малкият модел понякога смята наново и наум, въпреки че отговорът е пред него."""
    line = next((ln for ln in hint.splitlines() if WHOLE_ANSWER in ln), "")
    if not line or not reply.strip() or reply.rstrip().endswith("?"):
        return ""
    fact = re.search(r"(?:Сметнато|Преброено) от Genesis[^\n]*?(?=\s*" + re.escape(WHOLE_ANSWER) + ")", line)
    if not fact:
        return ""
    told = re.sub(r"(?<=\d)[ \u00a0\u202f](?=\d{3}\b)", "", reply)
    wanted = re.findall(r": (-?\d+(?:\.\d+)?)(?=;|,|\.(?!\d)|$| \(средно)", fact[0]) if fact[0].startswith("Сметнато") else re.findall(r"Genesis: (\d+(?:\.\d+)?)", fact[0])
    # Изброил е и 17-те стоки, без да каже „17“: това е отговорът на „кои“ (жив qwen3:4b, 2027-01-02).
    listed = fact[0].partition("отговарят на условието: ")[2].rstrip(". ").split(", ")
    if listed != [""] and all(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", reply) for name in listed):
        return ""
    lost = [n for n in wanted if not re.search(rf"(?<![\d.,]){re.escape(n).replace(chr(92) + '.', '[.,]')}(?![\d]|[.,]\d)", told)]
    return fact[0] if lost else ""
