"""Въпроси, чийто отговор Genesis смята от файла: колко записа има, по колко са във всяка група, кое е
най-евтиното — и кога сметнатото се казва направо, без модела.

Жив qwen3:4b, 2027-01-02: 12–21 s само за да повтори числата, които вече са пред него."""
from __future__ import annotations

import re
from collections import Counter
from decimal import Decimal
from pathlib import Path

from genesis_agent.file_facts import WHOLE_ANSWER, _number, _shown, _table
from genesis_agent.table_check import _FILLER, _named

_FILE = re.compile(r"(?<![\w./\\-])[\w./-]*\w\.(?:csv|tsv|json)\b", re.IGNORECASE)
_THINGS = re.compile(r"(?:запис\w*|клиент\w*|продукт\w*|сток\w*|артикул\w*|поръчк\w*|служител\w*|хора|човека|души|потребител\w*|ученик\w*|студент\w*|книг\w*|задач\w*|елемент\w*|неща|имена|"
                     r"records?|customers?|clients?|products?|items?|orders?|employees?|people|users?|students?|books?|tasks?|entries)", re.IGNORECASE)
_COUNT = re.compile(r"\s*(?:колко|how\s+many)\s+(?P<what>[^\W\d]+)\s+(?:общо\s+)?(?:(?:има(?:ме|м)?|са|are(?:\s+there)?)\s+)?(?:общо\s+)?(?P<rest>.*)", re.IGNORECASE | re.DOTALL)
_EACH = re.compile(r"(?:\bвъв?\s+вс(?:еки|яка|яко)|\bза\s+вс(?:еки|яка|яко)|\bот\s+вс(?:еки|яка|яко)|\bпо|\b(?:in|for|per|by)(?:\s+(?:each|every))?)\s+(?P<by>[\w]+)", re.IGNORECASE)
_MOST = {"евтин": ("price", False), "скъп": ("price", True), "млад": ("age", False), "възраст": ("age", True), "стар": ("age", True), "cheap": ("price", False), "expensive": ("price", True), "young": ("age", False), "old": ("age", True)}
_SUPER = re.compile(r"\bнай-(?P<bg>евтин|скъп|млад|възраст|стар)\w*|\b(?P<en>cheap|young|old)est\b|\bmost\s+(?P<en2>expensive)\b", re.IGNORECASE)
_HARD = re.compile(r"\b(?:без|освен|над|под|между|само|различни|уникални|първ\w*|последн\w*|два|две|три|тримата|трите|пет|десет|петте|не|или|without|except|over|under|between|only|unique|distinct|first|last|two|three|five|ten|not|or)\b|\d", re.IGNORECASE)


def _rows(request: str, workspace: Path) -> tuple[str, str, str, list[list[str]]]:
    """(файл, въпросът без него, разделител, редове)."""
    names = list(dict.fromkeys(_FILE.findall(request or "")))
    if len(names) != 1:
        return "", "", "", []
    mark, rows = _table(names[0], workspace)
    if len(rows) < 2 or any(len(r) != len(rows[0]) for r in rows):
        return "", "", "", []
    return names[0], request.replace(names[0], " ").strip().rstrip("?.! "), mark, [[c.strip() for c in r] for r in rows]


def count_hint(request: str, workspace: Path) -> list[str]:
    """„Колко клиента има в c.csv?“ и „по колко са във всеки град“ — броени от файла."""
    name, said, _, rows = _rows(request, workspace)
    asked = _COUNT.fullmatch(said)
    if not asked or not _THINGS.fullmatch(asked["what"]) or _HARD.search(said):
        return []
    rest, total = asked["rest"], len(rows) - 1
    each = _EACH.search(rest)
    by = [i for i, h in enumerate(rows[0]) if each and re.fullmatch(_named(h), each["by"], re.IGNORECASE)]
    if each and len(by) != 1:
        return []
    left = rest[:each.start()] + " " + rest[each.end():] if each else rest
    if any(not _FILLER.fullmatch(w) for w in re.findall(r"[^\W\d][\w-]*", left)):
        return []
    if not by:
        head = " (без заглавния ред)" if not name.lower().endswith(".json") else ""
        return [f"Преброено от Genesis: {total} записа в {name}{head}. {WHOLE_ANSWER}"]
    cells = [r[by[0]] for r in rows[1:]]
    groups = [(k or "(празно)", n) for k, n in Counter(cells).most_common()]
    if len(groups) > 40:
        return []
    return [f"Преброено от Genesis: {total} записа в {name} по {rows[0][by[0]]}: {'; '.join(f'{k}: {n}' for k, n in groups)}. {WHOLE_ANSWER}"]


def most_hint(request: str, workspace: Path) -> list[str]:
    """„Кой е най-евтиният продукт в items.json?“ — колоната не е казана, но се знае."""
    name, said, mark, rows = _rows(request, workspace)
    found = _SUPER.search(said)
    if not found or _HARD.search(said) or not re.match(r"\s*(?:кой|коя|кое|кои|which|what|who)\b", said, re.IGNORECASE):
        return []
    column, top = _MOST[(found["bg"] or found["en"] or found["en2"]).lower()]
    fit = [i for i, h in enumerate(rows[0]) if re.fullmatch(_named(column), h, re.IGNORECASE)]
    left = said[:found.start()] + " " + said[found.end():]
    if len(fit) != 1 or any(not _FILLER.fullmatch(w) and not _THINGS.fullmatch(w) for w in re.findall(r"[^\W\d][\w-]*", left)):
        return []
    values = [_number(r[fit[0]], mark == ";") for r in rows[1:]]
    numbers = [v for v in values if v is not None]
    if len(numbers) != len(values):
        return []
    best: Decimal = max(numbers) if top else min(numbers)
    who = [r for r, v in zip(rows[1:], values, strict=True) if v == best]
    if len(who) > 20:
        return []
    label = _label(rows, fit[0])
    said_who = ", ".join(r[label] for r in who)
    return [f"Сметнато от Genesis: {found[0]} в {name} {'са' if len(who) > 1 else 'е'} {said_who} ({rows[0][fit[0]]}: {_shown(best)}). {WHOLE_ANSWER}"]


_STATS = ((re.compile(r"\b(?:обща\w*\s+сума|сума\w*|сбор\w*|общо|sum|total)\b", re.IGNORECASE), "сума"), (re.compile(r"\b(?:средн\w*|average|mean)\b", re.IGNORECASE), "средно"),
          (re.compile(r"\bнай-(?:голям|висок)\w*|\b(?:highest|largest|maximum|max)\b", re.IGNORECASE), "най-много"), (re.compile(r"\bнай-(?:малк|малък|ниск|нисък)\w*|\b(?:lowest|smallest|minimum|min)\b", re.IGNORECASE), "най-малко"))


def stat_hint(request: str, workspace: Path) -> list[str]:
    """Точно едно число: „каква е общата сума на sum“, „кой клиент има най-голяма sum“."""
    name, said, mark, rows = _rows(request, workspace)
    if not name or _HARD.search(said) or not re.match(r"\s*(?:колко|кой|коя|кое|кои|каква|какъв|какво|which|what|who|how\s+much)\b", said, re.IGNORECASE):
        return []
    columns = [i for i in range(len(rows[0])) if all(_number(r[i], mark == ";") is not None for r in rows[1:])]
    # „общата сума на sum“: името на колоната е казано отделно от това, което се иска за нея.
    exact = [i for i in columns if re.search(rf"(?<!\w){re.escape(rows[0][i])}(?!\w)", said, re.IGNORECASE)]
    fit = exact or [i for i in columns if re.search(_named(rows[0][i]), said, re.IGNORECASE)]
    if len(fit) != 1:
        return []
    head = rows[0][fit[0]]
    left = re.sub(rf"(?<!\w){re.escape(head)}(?!\w)", " ", said, count=1, flags=re.IGNORECASE) if exact else said
    kinds = [(rx, k) for rx, k in _STATS if rx.search(left)]
    if len(kinds) != 1:
        return []
    rx, kind = kinds[0]
    left = re.sub(_named(head), " ", rx.sub(" ", left), flags=re.IGNORECASE)
    if any(not _FILLER.fullmatch(w) and not _THINGS.fullmatch(w) for w in re.findall(r"[^\W\d][\w-]*", left)):
        return []
    values = [v for r in rows[1:] if (v := _number(r[fit[0]], mark == ";")) is not None]
    if kind in ("сума", "средно"):
        if not re.match(r"\s*(?:колко|каква|какъв|какво|what|how)\b", said, re.IGNORECASE):
            return []
        number = sum(values, Decimal(0)) / (1 if kind == "сума" else len(values))
        return [f"Сметнато от Genesis: {'сумата' if kind == 'сума' else 'средното'} на {head} в {name} е {_shown(number)} ({len(values)} реда). {WHOLE_ANSWER}"]
    best = max(values) if kind == "най-много" else min(values)
    who = [r for r, v in zip(rows[1:], values, strict=True) if v == best]
    label = _label(rows, fit[0])
    if len(who) > 20:
        return []
    return [f"Сметнато от Genesis: {'най-голямото' if kind == 'най-много' else 'най-малкото'} {head} в {name} е {_shown(best)} — {', '.join(r[label] for r in who)}. {WHOLE_ANSWER}"]


def _label(rows: list[list[str]], other: int) -> int:
    """Колоната, с която се назовава редът."""
    named = next((i for i, h in enumerate(rows[0]) if re.fullmatch(r"(?:name|title|име|заглавие|product|продукт)", h, re.IGNORECASE)), None)
    return named if named is not None else next((i for i in range(len(rows[0])) if i != other), 0)


_ALSO_ASKED = re.compile(r"[.!?;]\s+\S|(?:,|\b(?:и|а|като)\b)\s+(?:(?:ми|ги|го|на|за)\s+)?(?:защо|как\w*|кажи|обясни|колко|кой|коя|кое|кои|кога|къде|дали|после|ако)\b"
                         r"|\b(?:защо|обясни|опиши|напиши|запиши|направи|създай|скрипт\w*|функция\w*|програм\w*|команд\w*|sql|как\s+да|провери)\b", re.IGNORECASE)


def whole_answer(hint: str, request: str) -> str:
    """Сметнатото като отговор, когато въпросът е един и то го изчерпва; "" — отговаря моделът."""
    plain = hint.strip()
    if not plain.startswith("(") or not plain.endswith(f"{WHOLE_ANSWER})") or plain.count(WHOLE_ANSWER) != 1 or "\n" in plain:
        return ""
    for n in _FILE.findall(request or ""):
        request = request.replace(n, " ")
    if not re.search(r"[а-я]", request, re.IGNORECASE) or _ALSO_ASKED.search(request.strip().rstrip("?.! ")):
        return ""
    fact = plain[1:-1].removesuffix(WHOLE_ANSWER).strip()
    fact = re.sub(r"\s*Кажи [^.]*\.", "", re.sub(r"^(?:Сметнато|Преброено) от Genesis:?\s*", "", fact)).strip()
    fact = re.sub(r": (-?\d+(?:\.\d+)?) \(средно (-?\d+(?:\.\d+)?) от (\d+) реда\)", r": сума \1, средно \2 от \3 реда", fact)
    head, mark, groups = fact.partition("): ") if re.match(r"за [^:]* по ", fact) else fact.partition(" полета: ") if " полета: " in fact else fact.partition(" по ")
    listed = groups.rstrip(".").split("; ")
    if mark and len(listed) > 2:
        if mark == " по ":
            column, _, first = listed[0].partition(": ")
            head, mark, listed = f"{head} по {column}", ":", [first, *listed[1:]]
        fact = head + (" полета:" if "полета" in mark else mark.strip()) + "\n" + "\n".join(f"- {g}" for g in listed)
    return fact[:1].upper() + fact[1:] if re.match(r"[а-я]", fact) else fact        # „b в util.py“ е име
