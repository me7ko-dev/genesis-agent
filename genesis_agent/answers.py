"""Въпроси, чийто отговор Genesis смята от таблица: колко записа има, по колко са във всяка група, кое е
най-евтиното, каква е сумата само за Русе — и кога сметнатото се казва направо, без модела.

Жив qwen3:4b, 2027-01-02: 12–21 s само за да повтори числата, които вече са пред него, а „кой е най-евтиният
и колко струва“ — 47 s четене. Правилото навсякъде е едно: остане ли във въпроса и една неразбрана дума,
отговаря моделът — половин отговор, казан уверено, е по-лош от бавен („обща и средна“ → само средната)."""
from __future__ import annotations

import re
from collections import Counter
from decimal import Decimal
from pathlib import Path

from genesis_agent.file_facts import (
    _BY_MONTH,
    _BY_WHAT,
    _HOW_MANY,
    _TOP,
    WHOLE_ANSWER,
    _number,
    _shown,
    _table,
)
from genesis_agent.notifier import redact
from genesis_agent.table_check import _FILLER, _named, _Table, _tests

_FILE = re.compile(r"(?<![\w./\\-])[\w./-]*\w\.(?:csv|tsv|json)\b", re.IGNORECASE)
_THINGS = re.compile(r"(?:запис\w*|клиент\w*|продукт\w*|сток\w*|артикул\w*|поръчк\w*|служител\w*|хора|човека|души|потребител\w*|ученик\w*|студент\w*|книг\w*|задач\w*|елемент\w*|неща|имена|"
                     r"records?|customers?|clients?|products?|items?|orders?|employees?|people|users?|students?|books?|tasks?|entries)", re.IGNORECASE)
_START = re.compile(r"\s*(?:(?:от|в|на|за|с|in|from)\s+)?(?:колко|кой|коя|кое|кои|каква|какви|какъв|какво|which|what|who|how\s+(?:much|many))\b", re.IGNORECASE)
_COUNT = re.compile(r"\s*(?:колко|how\s+many)\s+(?P<what>[^\W\d]+)\s+(?:общо\s+)?(?:(?:има(?:ме|м)?|са|are(?:\s+there)?)\s+)?(?:общо\s+)?(?P<rest>.*)", re.IGNORECASE | re.DOTALL)
_EACH = re.compile(r"(?:\bвъв?\s+вс(?:еки|яка|яко)|\bза\s+вс(?:еки|яка|яко)|\bот\s+вс(?:еки|яка|яко)|\bпо|\b(?:in|for|per|by)(?:\s+(?:each|every))?)\s+(?P<by>[\w]+)", re.IGNORECASE)
_MOST = {"евтин": ("price", False), "скъп": ("price", True), "млад": ("age", False), "възраст": ("age", True), "стар": ("age", True), "cheap": ("price", False), "expensive": ("price", True), "young": ("age", False), "old": ("age", True)}
_SUPER = re.compile(r"\bнай-(?P<bg>евтин|скъп|млад|възраст|стар)\w*|\b(?P<en>cheap|young|old)est\b|\bmost\s+(?P<en2>expensive)\b", re.IGNORECASE)
_HARD = re.compile(r"\b(?:без|освен|над|под|поне|между|само|различни|уникални|първ\w*|последн\w*|два|две|три|тримата|трите|пет|десет|петте|не|или|по-\w+|повече|without|except|over|under|between|only|unique|distinct|first|last|two|three|five|ten|not|or|more|less|than)\b|\d", re.IGNORECASE)
_KINDS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:обща\w*|сума\w*|сбор\w*|общо|sum|total)\b", re.IGNORECASE), "сума"), (re.compile(r"\b(?:средн\w*|average|mean)\b", re.IGNORECASE), "средно"),
    (re.compile(r"\bнай-(?:голям|висок|много)\w*|\b(?:highest|largest|maximum|max)\b", re.IGNORECASE), "най-голямо"), (re.compile(r"\bнай-(?:малк|малък|ниск|нисък)\w*|\b(?:lowest|smallest|minimum|min)\b", re.IGNORECASE), "най-малко"))
_BEST = re.compile(r"\bнай-|\b(?:highest|lowest|largest|smallest|most|least|max\w*|min\w*)\b", re.IGNORECASE)
# „… и колко струва“, „…, и от кой град е“ — втората половина, ако пита само за колони на намерения ред.
_TAIL = re.compile(r"\s*(?:,\s*(?:и\s+)?|\bи\s+|\band\s+)(?=(?:(?:от|на|за|в|с)\s+)?(?:кой|коя|кое|какв\w+|какъв|колко|цената|what|which|how\s+much)\b)", re.IGNORECASE)
_MOST_SHOWN = 20
EMPTY = "(празно)"


def _words(said: str) -> list[str]:
    """Думите, които не са нито служебни, нито общото име на редовете („клиентите“)."""
    return [w for w in re.findall(r"[^\W\d][\w-]*", said) if not _FILLER.fullmatch(w) and not _THINGS.fullmatch(w)]


def _spoken(head: str) -> str:
    """Колоната с име или с думата, с която се пита за нея („колко струва“ → price)."""
    rx = _named(head)
    return rx.replace(")(?!\\w)", r"|струва\w*|costs?)(?!\w)") if head.strip().lower() in ("price", "цена") else rx


def _rows(request: str, workspace: Path) -> tuple[str, str, str, list[list[str]]]:
    """(файл, въпросът без него, разделител, редове)."""
    names = list(dict.fromkeys(_FILE.findall(request or "")))
    if len(names) != 1:
        return "", "", "", []
    mark, rows = _table(names[0], workspace)
    if len(rows) < 2 or any(len(r) != len(rows[0]) for r in rows):
        return "", "", "", []
    said = re.sub(r"\s+(?=,)", "", request.replace(names[0], " ")).strip().rstrip("?.! ")
    return names[0], said, mark, [[c.strip() for c in r] for r in rows]


def _label(rows: list[list[str]], other: int) -> int:
    """Колоната, с която се назовава редът."""
    named = next((i for i, h in enumerate(rows[0]) if re.fullmatch(r"(?:name|title|име|заглавие|product|продукт)", h, re.IGNORECASE)), None)
    return named if named is not None else next((i for i in range(len(rows[0])) if i != other), 0)


def _values_in(said: str, rows: list[list[str]], mark: str) -> list[tuple[int, str]]:
    """Стойностите от таблицата, които въпросът споменава; по-дългата печели („Стока 12“ пред „Стока 1“)."""
    found: list[tuple[int, str]] = []
    for i in range(len(rows[0])):
        for v in sorted({r[i] for r in rows[1:]}, key=len, reverse=True):
            if len(v) > 1 and _number(v, mark == ";") is None and re.search(rf"(?<!\w){re.escape(v)}(?!\w)", said, re.IGNORECASE) \
                    and not any(v.lower() in w.lower() for _, w in found):
                found.append((i, v))
    return found


def _without(said: str, value: str) -> str:
    return re.sub(rf"(?<!\w){re.escape(value)}(?!\w)", " ", said, flags=re.IGNORECASE)


def _only(said: str, rows: list[list[str]], mark: str) -> tuple[str, list[list[str]], str] | None:
    """„… за Русе“ — (въпросът без условието, само тези редове, „ за city Русе“); None — условието не е ясно."""
    found = _values_in(said, rows, mark)
    if not found:
        return said, rows, ""
    (i, value), many = found[0], len(found) > 1
    if many or i == _label(rows, -1) or re.search(rf"\b(?:извън|освен|без|не|outside|not)\b[^.]*{re.escape(value)}", said, re.IGNORECASE):
        return None
    return _without(said, value), [rows[0], *(r for r in rows[1:] if r[i].lower() == value.lower())], f" за {rows[0][i]} {value}"


def _asked_too(tail: str, rows: list[list[str]], known: set[int]) -> list[int] | None:
    """Колоните, за които пита втората половина; None — тя иска друго."""
    if not tail:
        return []
    if _BEST.search(tail) or _HARD.search(tail):
        return None
    fit = [i for i, h in enumerate(rows[0]) if re.search(_spoken(h), tail, re.IGNORECASE)]
    left = tail
    for i in fit:
        left = re.sub(_spoken(rows[0][i]), " ", left, flags=re.IGNORECASE)
    if not fit or _words(left) or any(rx.search(left) for rx, _ in _KINDS):
        return None
    return [i for i in fit if i not in known]


def count_hint(request: str, workspace: Path) -> list[str]:
    """„Колко клиента има в c.csv?“, „… от Русе“ и „по колко са във всеки град“ — броени от файла."""
    name, said, _, rows = _rows(request, workspace)
    asked = _COUNT.fullmatch(said)
    if not asked or not _THINGS.fullmatch(asked["what"]) or _HARD.search(said):
        return []
    rest = asked["rest"]
    each = _EACH.search(rest)
    by = [i for i, h in enumerate(rows[0]) if each and re.fullmatch(_named(h), each["by"], re.IGNORECASE)]
    if each and len(by) != 1 or _BEST.search(rest) or re.search(r",|\bи\b", rest):
        return []
    if _words(rest[:each.start()] + " " + rest[each.end():] if each else rest):
        return []
    total = len(rows) - 1
    if not by:
        head = " (без заглавния ред)" if not name.lower().endswith(".json") else ""
        return [f"Преброено от Genesis: {total} записа в {name}{head}. {WHOLE_ANSWER}"]
    groups = [(k or EMPTY, n) for k, n in Counter(r[by[0]] for r in rows[1:]).most_common()]
    if len(groups) > 40:
        return []
    return [f"Преброено от Genesis: {total} записа в {name} по {rows[0][by[0]]}: {'; '.join(f'{k}: {n}' for k, n in groups)}. {WHOLE_ANSWER}"]


def _ranked(name: str, rows: list[list[str]], column: int, values: list[Decimal], top: bool, many: int, more: list[int], what: str) -> list[str]:
    """Най-горният ред (или първите N) с имената, числото и поисканите колони."""
    order = sorted(zip(values, rows[1:], strict=True), key=lambda x: x[0], reverse=top)
    if many >= len(order):
        return []
    last = order[many - 1][0]
    same = [(v, r) for v, r in order[many:] if v == last]
    label, head = _label(rows, column), rows[0][column]
    if len(same) > _MOST_SHOWN:
        return []

    def about(r: list[str]) -> str:
        return ", ".join(f"{rows[0][i]}: {r[i] or EMPTY}" for i in more if i != label)

    if many == 1:
        who = [r for _, r in [order[0], *same]]
        said = ", ".join(r[label] + (f" ({about(r)})" if about(r) else "") for r in who)
        return [f"Сметнато от Genesis: {what} в {name} {'са' if len(who) > 1 else 'е'} {said} — {head}: {_shown(last)}. {WHOLE_ANSWER}"]
    listed = "; ".join(f"{r[label]}: {_shown(v)}" + (f" ({about(r)})" if about(r) else "") for v, r in order[:many])
    also = f"; със същата стойност като последния са и {', '.join(r[label] for _, r in same)}" if same else ""
    return [f"Сметнато от Genesis: {what} в {name}{'' if head in what else f' ({head})'} са: {listed}{also}. {WHOLE_ANSWER}"]


def best_hint(request: str, workspace: Path) -> list[str]:
    """„Кой е най-евтиният продукт и колко струва?“, „кои са трите най-скъпи“, „кой клиент от Русе има най-голяма sum
    и от кой град е“ — редът, а не само числото."""
    name, whole, mark, rows = _rows(request, workspace)
    if not name or not re.match(r"\s*(?:кой|коя|кое|кои|which|what|who)\b", whole, re.IGNORECASE):
        return []
    said, tail = ([*_TAIL.split(whole, maxsplit=1), ""])[:2]
    if (only := _only(said, rows, mark)) is None:
        return []
    said, rows, where = only
    many, count = _TOP.search(said + " "), 1
    if many:
        count = int(many["n"] or 0) or _HOW_MANY.get((many["w"] or "").lower(), 0)
        said = (said + " ").replace(many[0], " ", 1)
    if _HARD.search(said) or not 1 <= count <= _MOST_SHOWN or re.search(r",|\bи\b", said):
        return []
    edges = [(rx, kind) for rx, kind in _KINDS[2:] if rx.search(said)]
    if found := _SUPER.search(said):
        column, top = _MOST[(found["bg"] or found["en"] or found["en2"]).lower()]
        fit = [i for i, h in enumerate(rows[0]) if re.fullmatch(_named(column), h, re.IGNORECASE)]
        left, what = said[:found.start()] + " " + said[found.end():], found[0]
        if edges:
            return []
    elif len(edges) == 1:
        rx, kind = edges[0]
        exact = [i for i, h in enumerate(rows[0]) if re.search(rf"(?<!\w){re.escape(h)}(?!\w)", said, re.IGNORECASE)]
        fit = exact or [i for i, h in enumerate(rows[0]) if re.search(_named(h), said, re.IGNORECASE)]
        if len(fit) != 1:
            return []
        top, left = kind == "най-голямо", rx.sub(" ", re.sub(_named(rows[0][fit[0]]), " ", said, flags=re.IGNORECASE))
        what = f"с {kind} {rows[0][fit[0]]}"
    else:
        return []
    if len(fit) != 1 or _words(left) or _BEST.search(left) or any(rx.search(left) for rx, _ in _KINDS[:2]):
        return []
    values = [v for r in rows[1:] if (v := _number(r[fit[0]], mark == ";")) is not None]
    label = _label(rows, fit[0])
    # Клиент с три реда: най-големият ред не е „най-много общо“ — не е казано кое се пита.
    if len(values) != len(rows) - 1 or len({r[label] for r in rows[1:]}) != len(rows) - 1:
        return []
    more = _asked_too(tail, rows, {fit[0]})
    return [] if more is None else _ranked(name, rows, fit[0], values, top, count, more, what + where)


_PERCENT = re.compile(r"[,+]?\s*(?:\b(?:с|със|плюс|with|plus)\s+)?(?:\b(?:ддс|данък|vat|tax)\b\s*(?:от\s+|of\s+)?)?(?<![\d.,])(?P<p>\d{1,2}(?:[.,]\d+)?)\s*(?:%|процента)(?:\s*(?:ддс|данък|vat|tax|отгоре|надценка)\b)?", re.IGNORECASE)
_GAP = re.compile(r"\b(?:разлика(?:та)?|difference)\b", re.IGNORECASE)
_THEIR = re.compile(r"\b(?:им|тяхн\w*|техн\w*|their|that)\b", re.IGNORECASE)


def _stats(said: str, mark: str, rows: list[list[str]]) -> tuple[int, list[str]] | None:
    """(колона, какво се пита за нея); None — остана нещо неразбрано."""
    columns = [i for i in range(len(rows[0])) if all(_number(r[i], mark == ";") is not None for r in rows[1:])]
    # „общата сума на sum“: името на колоната е казано отделно от това, което се иска за нея.
    exact = [i for i in columns if re.search(rf"(?<!\w){re.escape(rows[0][i])}(?!\w)", said, re.IGNORECASE)]
    fit = exact or [i for i in columns if re.search(_named(rows[0][i]), said, re.IGNORECASE)]
    if len(fit) != 1 or _HARD.search(said):
        return None
    head = rows[0][fit[0]]
    left = re.sub(rf"(?<!\w){re.escape(head)}(?!\w)", " ", said, count=1, flags=re.IGNORECASE) if exact else said
    kinds = [(rx, kind) for rx, kind in _KINDS if rx.search(left)]
    for rx, _ in kinds:
        left = rx.sub(" ", left)
    left = re.sub(_named(head), " ", left, flags=re.IGNORECASE)
    if not kinds or "," in left or re.search(r"\b(?:и|and)\b", left) and len(kinds) == 1 or _BEST.search(left) or _words(left):
        return None
    return fit[0], [kind for _, kind in kinds]


def _told(rows: list[list[str]], mark: str, column: int, kinds: list[str]) -> dict[str, Decimal]:
    values = [v for r in rows[1:] if (v := _number(r[column], mark == ";")) is not None]
    total = sum(values, Decimal(0))
    known = {"сума": total, "средно": round(total / len(values), 4), "най-голямо": max(values), "най-малко": min(values)}
    return {kind: known[kind] for kind in kinds}


def stat_hint(request: str, workspace: Path) -> list[str]:
    """„Каква е общата сума на sum“, „… с ДДС 20%“, „разликата между най-голямата и най-малката“, „обща и средна sum
    за Русе“ — точно числата, които се питат."""
    name, said, mark, rows = _rows(request, workspace)
    if not name or not re.match(r"\s*(?:колко|каква|какъв|какво|what|how\s+much)\b", said, re.IGNORECASE) or (only := _only(said, rows, mark)) is None:
        return []
    said, rows, where = only
    more = _PERCENT.search(said)
    if more:
        said = said.replace(more[0], " ", 1)
    gap = _GAP.search(said)
    if gap:
        said = re.sub(r"\b(?:между|between)\b", " ", said.replace(gap[0], " ", 1), flags=re.IGNORECASE)
    if (asked := _stats(said, mark, rows)) is None:
        return []
    column, kinds = asked
    if gap and (more or kinds != ["най-голямо", "най-малко"]) or more and (kinds != ["сума"] or not re.search(r"ддс|данък|vat|tax|отгоре|надценка|\+|плюс|plus", more[0], re.IGNORECASE)):
        return []
    told = _told(rows, mark, column, kinds)
    numbers = ", ".join(f"{kind}: {_shown(v)}" for kind, v in told.items())
    if gap:
        numbers += f", разлика: {_shown(told['най-голямо'] - told['най-малко'])}"
    if more:
        percent = Decimal(more["p"].replace(",", "."))
        numbers += f", с {_shown(percent)}% отгоре: {_shown(round(told['сума'] * (100 + percent) / 100, 2))}"
    return [f"Сметнато от Genesis: {rows[0][column]} в {name}{where} ({len(rows) - 1} {'ред' if len(rows) == 2 else 'реда'}) — {numbers}. {WHOLE_ANSWER}"]


def count_and_sum_hint(request: str, workspace: Path) -> list[str]:
    """„Колко клиента са от Варна и каква е сумата им?“ — на английски каза 32 и 1647 вместо 27 и 1479
    (жив qwen3:4b, 2027-01-02)."""
    name, whole, mark, rows = _rows(request, workspace)
    parts = _TAIL.split(whole, maxsplit=1)
    if not name or len(parts) != 2 or (only := _only(parts[0], rows, mark)) is None:
        return []
    said, rows, where = only
    asked = _COUNT.fullmatch(said.strip() + " ")
    if not asked or not _THINGS.fullmatch(asked["what"]) or _HARD.search(said) or _BEST.search(said) or _words(asked["rest"]) or any(rx.search(asked["rest"]) for rx, _ in _KINDS) \
            or _values_in(parts[1], rows, mark) or (stats := _stats(_THEIR.sub(" ", parts[1]), mark, rows)) is None:
        return []
    numbers = ", ".join(f"{kind}: {_shown(v)}" for kind, v in _told(rows, mark, *stats).items())
    return [f"Сметнато от Genesis: {len(rows) - 1} записа в {name}{where}; {rows[0][stats[0]]} — {numbers}. {WHOLE_ANSWER}"]


_IS_THERE = re.compile(r"\s*(?:има\s+ли|съществува\s+ли)\s+(?:запис\s+|ред\s+)?(?P<what>(?:[^\W\d]+\s+)??)(?:(?:с\s+)?име(?:то)?\s+|на\s+име\s+|named\s+)?(?P<q>[`'\"„“”])?(?P<v>[^`'\"„“”]+?)(?(q)[`'\"“”])\s*(?:в|във|in)?\s*", re.IGNORECASE)


def is_there_hint(request: str, workspace: Path) -> list[str]:
    """„Има ли клиент Клиент99 в c.csv?“ → „Да, има… следователно не съществува“, 56 s (жив qwen3:4b, 2027-01-02)."""
    name, said, _, rows = _rows(request, workspace)
    asked = _IS_THERE.fullmatch(said) if name else None
    if not asked:
        return []
    value, what = asked["v"].strip(), asked["what"].strip()
    if not what and " " in value and value[0].islower():
        what, _, value = value.partition(" ")
    if what and not _THINGS.fullmatch(what) and not any(re.fullmatch(_named(h), what, re.IGNORECASE) for h in rows[0]):
        return []
    # „Има ли грешка“ и „Има ли Ана от Русе“ не са име на ред.
    if not asked["q"] and (not re.search(r"^[^\W\d_a-zа-я]|\d", value) or any(_FILLER.fullmatch(w) or not re.match(r"[^\Wa-zа-я]", w) for w in value.split())):
        return []
    if value.isupper() and not asked["q"] and not re.search(r"\d", value) or value.lower() in (h.lower() for h in rows[0]):
        return []                           # „Има ли ДДС“ пита за нещо, не за ред с това име
    hits = [r for r in rows[1:] if any(c.lower() == value.lower() for c in r)]
    if not hits:
        if any(value.lower() in c.lower() for r in rows[1:] for c in r):
            return []                       # част от по-дълга стойност: „Ана“ в „Ана Иванова“
        return [f"Преброено от Genesis: не — в {name} няма {value} (0 от {len(rows) - 1} записа). {WHOLE_ANSWER}"]
    about = f" {', '.join(f'{h}: {c or EMPTY}' for h, c in zip(rows[0], hits[0], strict=True))}." if len(hits) == 1 else ""
    return [f"Преброено от Genesis: да — {value} е в {len(hits)} от {len(rows) - 1} записа в {name}.{about} {WHOLE_ANSWER}"]


def cell_hint(request: str, workspace: Path) -> list[str]:
    """„От кой град е Клиент7?“, „колко струва Стока 12?“ — колона на един назован ред."""
    name, said, mark, rows = _rows(request, workspace)
    if not name or not _START.match(said):
        return []
    label, found = _label(rows, -1), _values_in(said, rows, mark)
    if len(found) != 1 or found[0][0] != label:
        return []
    who = [r for r in rows[1:] if r[label].lower() == found[0][1].lower()]
    left = _without(said, found[0][1])
    fit = [i for i, h in enumerate(rows[0]) if i != label and re.search(_spoken(h), left, re.IGNORECASE)]
    for i in fit:
        left = re.sub(_spoken(rows[0][i]), " ", left, flags=re.IGNORECASE)
    if len(who) != 1 or not fit or _HARD.search(left) or _BEST.search(left) or _words(left) or any(rx.search(left) for rx, _ in _KINDS):
        return []
    return [f"Сметнато от Genesis: {who[0][label]} в {name} — {', '.join(f'{rows[0][i]}: {who[0][i] or EMPTY}' for i in fit)}. {WHOLE_ANSWER}"]


def groups_hint(request: str, workspace: Path) -> list[str]:
    """„Кои градове има?“, „колко различни града“, „кой град има най-много клиенти“, „… най-голяма обща sum“,
    „колко процента са от Русе“."""
    name, said, mark, rows = _rows(request, workspace)
    if not name or not _START.match(said) or re.search(r",|\bи\b", said):
        return []
    if percent := re.search(r"\b(?:процент\w*|percent\w*)", said, re.IGNORECASE):
        found = _values_in(said, rows, mark)
        if len(found) != 1 or found[0][0] == _label(rows, -1):
            return []
        i, value = found[0]
        left = re.sub(_named(rows[0][i]), " ", _without(said, value).replace(percent[0], " "), flags=re.IGNORECASE)
        if _words(left) or _HARD.search(left) or _BEST.search(left) or any(rx.search(left) for rx, _ in _KINDS):
            return []
        n = sum(r[i].lower() == value.lower() for r in rows[1:])
        return [f"Преброено от Genesis: {_shown(round(Decimal(100 * n) / (len(rows) - 1), 2))}% — {n} от {len(rows) - 1} записа в {name} са с {rows[0][i]} {value}. {WHOLE_ANSWER}"]
    texts = [i for i in range(len(rows[0])) if any(_number(r[i], mark == ";") is None for r in rows[1:])]
    fit = [i for i in texts if re.search(_named(rows[0][i]), said, re.IGNORECASE)]
    if len(fit) != 1:
        return []
    by = fit[0]
    left = re.sub(_named(rows[0][by]), " ", said, flags=re.IGNORECASE)
    groups = list(dict.fromkeys(r[by] for r in rows[1:]))
    if not 1 < len(groups) <= 60 or "" in groups:
        return []
    if not _BEST.search(said):
        plain = re.sub(r"\b(?:различн\w*|уникалн\w*|срещат|distinct|different|unique)\b", " ", left, flags=re.IGNORECASE)
        if not re.match(r"\s*(?:кои|какви|колко)\b", said, re.IGNORECASE) or _words(plain) or _HARD.search(plain) or any(rx.search(plain) for rx, _ in _KINDS) or re.search(_THINGS.pattern, plain, re.IGNORECASE):
            return []
        return [f"Преброено от Genesis: {len(groups)} различни {rows[0][by]} в {name}: {', '.join(groups)}. {WHOLE_ANSWER}"]
    edges = [(rx, kind) for rx, kind in _KINDS[2:] if rx.search(left)]
    if len(edges) != 1 or by == _label(rows, -1) or len(groups) > 40 or not re.match(r"\s*(?:(?:в|от|in)\s+)?(?:кой|коя|кое|which|what)\b", said, re.IGNORECASE):
        return []
    rx, kind = edges[0]
    columns = [i for i in range(len(rows[0])) if i not in texts and re.search(_named(rows[0][i]), left, re.IGNORECASE)]
    how = [k for r, k in _KINDS[:2] if r.search(re.sub(rf"(?<!\w){re.escape(rows[0][columns[0]])}(?!\w)", " ", left, flags=re.IGNORECASE) if columns else left)]
    plain = rx.sub(" ", left)
    for i in columns:
        plain = re.sub(_named(rows[0][i]), " ", plain, flags=re.IGNORECASE)
    for r, _ in _KINDS[:2]:
        plain = r.sub(" ", plain)
    if _words(plain) or _HARD.search(plain) or _BEST.search(plain):
        return []
    if not columns and not how and re.search(r"\bнай-(?:много|малко)\b|\bmost\b", left, re.IGNORECASE) and any(_THINGS.fullmatch(w) for w in re.findall(r"\w+", left)):
        got = {g: Decimal(sum(r[by] == g for r in rows[1:])) for g in groups}
        what = f"{'най-много' if kind == 'най-голямо' else 'най-малко'} записа"
    elif len(columns) == 1 and len(how) == 1:
        cells = {g: [_number(r[columns[0]], mark == ";") or Decimal(0) for r in rows[1:] if r[by] == g] for g in groups}
        got = {g: sum(v, Decimal(0)) / (1 if how[0] == "сума" else len(v)) for g, v in cells.items()}
        grown = kind == "най-голямо"
        what = (f"{'най-голям' if grown else 'най-малък'} сбор" if how[0] == "сума" else f"{kind} средно") + f" на {rows[0][columns[0]]}"
    else:
        return []                       # „кой град има най-голяма sum“ — един ред или общо?
    order = sorted(got.items(), key=lambda g: g[1], reverse=kind == "най-голямо")
    best = [g for g, v in order if v == order[0][1]]
    return [(f"Сметнато от Genesis: {what} в {name} — {', '.join(best)} ({'по ' if len(best) > 1 else ''}{_shown(round(order[0][1], 4))}). "
             f"Всички по {rows[0][by]}: {'; '.join(f'{g}: {_shown(round(v, 4))}' for g, v in order)}. {WHOLE_ANSWER}")]


_HINTS = (count_hint, best_hint, stat_hint, count_and_sum_hint, cell_hint, groups_hint, is_there_hint)


def table_answer(request: str, workspace: Path) -> list[str]:
    """Единственият сигурен отговор за таблица; [] — няма или са повече от един."""
    found = [h for hint in _HINTS for h in hint(request, workspace)]
    return found if len(found) == 1 and redact(found[0]) == found[0] else []


_ALSO_ASKED = re.compile(r"[.!?;,]\s*\S|\bи\b|\b(?:защо|как|кажи|обясни|опиши|напиши|запиши|направи|създай|скрипт\w*|функция\w*|програм\w*|команд\w*|sql|провери)\b", re.IGNORECASE)


def _covered(fact: str, request: str, workspace: Path) -> bool:
    """Отговаря ли сметнатото на целия въпрос, а не само на разбраната част от него.

    „От кой град е Клиент7?“ → „1 ред отговаря на условието“; „сумата по месеци и по градове“ → само по месеци (2027-01-02)."""
    if fact.startswith("По колоната "):                          # „кои ги има и в a.csv, и в b.csv“
        key = re.match(r"По колоната (\S+):", fact)
        said = _FILE.sub(" ", request)
        return key is not None and not _BEST.search(said) and not re.search(r"\d", said) and not [w for w in _words(re.sub(_named(key[1]), " ", said, flags=re.IGNORECASE)) if w.lower() != "ги"]
    if fact.startswith(("не е безопасно: ", "по кода е безопасно: ")):
        return True                                              # removal_hint иска цялата заявка
    if re.match(r"\w+ в \S+ (?:не )?се ползва", fact):
        said = re.sub(r"(?<![\w./\\-])[\w./-]*\w\.py\b", " ", request).strip().rstrip("?.! ")
        said = re.sub(rf"(?<!\w){re.escape(fact.split()[0])}(?!\w)", " ", said)
        return not _ALSO_ASKED.search(said) and not [w for w in _words(said) if not re.fullmatch(r"(?:из)?ползва\w*|(?:из)?вика\w*|извиква\w*|функци\w*|къде", w, re.IGNORECASE)]
    name, said, mark, rows = _rows(request, workspace)
    if not name:
        return False
    if re.match(r"в \S+ има \d+ записа с \d+ полета: ", fact):
        return not _ALSO_ASKED.search(said) and not [w for w in _words(said) if w.lower() != "съдържа"]
    if " повтарящи се " in fact[:40]:
        said = re.sub(r"\b(?:повтар\w*|дублир\w*|дубликат\w*)\b", " ", re.sub(r"\s+и\s+кои\s+са$", "", said), flags=re.IGNORECASE)
        for h in rows[0]:
            said = re.sub(_named(h).replace(")(?!\\w)", r")\w{0,3}(?!\w)"), " ", said, flags=re.IGNORECASE)
        return not _ALSO_ASKED.search(said) and not _BEST.search(said) and not _HARD.search(said) and not [w for w in _words(said) if not re.fullmatch(r"ред\w*", w, re.IGNORECASE)]
    if " отговарят на условието" in fact:
        table = _Table("")
        table.rows, table.head, table.mark = rows, rows[0], mark
        used = {i for i, _ in _tests(table, said)} | {_label(rows, -1)}
        left = re.sub(r"\bи\s+(?=(?:имат?|са|със?)\b)", " ", said)
        for _, v in _values_in(said, rows, mark):
            left = _without(left, v)
        for i in used:
            left = re.sub(_named(rows[0][i]), " ", left, flags=re.IGNORECASE)
        return bool(re.search(r"\b(?:колко|кои|кой|коя|кое|брой|изброй)\b", said, re.IGNORECASE)) and not _words(left) and not _ALSO_ASKED.search(re.sub(r"(?<=\d)[.,](?=\d)", "", left)) and not _BEST.search(left) and not any(rx.search(left) for rx, _ in _KINDS)
    if group := re.match(r"за (.+?) в \S+ по (.+?) \(\d+ реда\): ", fact):
        left = (_BY_MONTH if group[2] == "месеци" else _BY_WHAT).sub(" ", said, count=1)
        left = re.sub(_named(group[1]), " ", left, flags=re.IGNORECASE)
        return not _words(left) and not _ALSO_ASKED.search(left) and not _BEST.search(left) and not _HARD.search(left) and not re.search(r"\bпо\b", left)
    return bool(re.match(r"в \S+ \(\d+ реда\): сборът на ", fact)) and not _ALSO_ASKED.search(re.sub(r"\([^)]*\)", " ", said)) \
        and not [w for w in _words(re.sub(r"\([^)]*\)", " ", said)) if not re.fullmatch(r"струват?", w, re.IGNORECASE)]


_SHOW = re.compile(r"\s*(?:моля\s+)?(?:покажи|изведи|дай)\s+(?:ми\s+)?(?P<edge>първите|последните)\s+(?P<n>\d{1,2}|" + "|".join(_HOW_MANY) + r")\s+(?:реда|записа)\s+(?:от|на|в|във)\s+(?:файла\s+)?[`'\"„“]?(?P<f>[\w./-]*\w\.\w{1,5})[`'\"“”]?\s*[.!?]?\s*", re.IGNORECASE)


def shown_rows(request: str, workspace: Path) -> str:
    """„Покажи първите 5 реда от c.csv“ — самите редове, от файла; до 25 s, а броеше и заглавния ред (2027-01-02)."""
    from genesis_agent import sandbox
    asked = _SHOW.fullmatch(request or "")
    count = (int(asked["n"]) if asked["n"].isdigit() else _HOW_MANY[asked["n"].lower()]) if asked else 0
    if not asked or not 0 < count <= 50:
        return ""
    path = workspace / asked["f"]
    try:
        if not path.resolve().is_relative_to(workspace.resolve()) or not path.is_file() or path.stat().st_size > 5_000_000 or sandbox.file_secret_reason(path):
            return ""
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return ""
    table = path.suffix.lower() in (".csv", ".tsv")
    head, body = (lines[:1], lines[1:]) if table else ([], lines)
    first = asked["edge"].lower() == "първите"
    some = body[:count] if first else body[-count:]
    shown = "\n".join(ln[:300] + ("…" if len(ln) > 300 else "") for ln in head + some)
    if not some or "```" in shown or redact(shown) != shown:
        return ""
    what = f"{len(body)} {'записа, със заглавния ред' if table else 'реда'}"
    said = f"Всички {len(body)} реда" if len(some) == len(body) else f"{'Първите' if first else 'Последните'} {len(some)} реда"
    return f"{said} от {asked['f']} ({what}):\n```\n{shown}\n```"


_LOG_LAST = re.compile(r"\s*(?:(?:коя|какв[аои]|кое|кои)\s+(?:е|са|беше|бяха)|покажи(?:\s+ми)?|what(?:\s+(?:is|was|are|were)|'s)|show(?:\s+me)?)\s+(?:the\s+)?(?:(?P<last>последн\w+|last|latest)|първ\w+|first)\s+"
                       r"(?:(?P<n>\d{1,2}|" + "|".join(_HOW_MANY) + r")\s+)?(?:(?P<err>грешк\w+|ERRORS?)|предупреждени\w+|WARN(?:ING)?S?)\s+(?:в|във|от|in|from)\s+(?:the\s+)?[`'\"„“]?(?P<f>[\w./-]*\w\.(?:log|txt))[`'\"“”]?\s*[?.!]?\s*", re.IGNORECASE)
_LOG_COUNT = re.compile(r"\s*(?:колко|how\s+many)\s+(?:(?P<err>грешк\w+|ERROR(?:S|-\w+)?)|предупреждени\w+|WARN(?:ING)?(?:S|-\w+)?)\s+(?:има|are(?:\s+there)?)?\s*(?:в|във|in)\s+(?:the\s+)?[`'\"„“]?(?P<f>[\w./-]*\w\.(?:log|txt))[`'\"“”]?\s*[?.!]?\s*", re.IGNORECASE)


def log_answer(request: str, workspace: Path) -> str:
    """„Коя е последната грешка в app.log?“ → ред 99 вместо 119 и измислено „успешно възстановяване на сървъра“;
    „колко грешки има“ — 73 s, за да повтори преброеното (жив qwen3:4b, 2027-01-02, 120 реда)."""
    from genesis_agent import sandbox
    last, asked = (m := _LOG_LAST.fullmatch(request or "")), m or _LOG_COUNT.fullmatch(request or "")
    if not asked:
        return ""
    path = workspace / asked["f"]
    try:
        if not path.resolve().is_relative_to(workspace.resolve()) or not path.is_file() or path.stat().st_size > 5_000_000 or sandbox.file_secret_reason(path):
            return ""
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return ""
    level = re.compile(r"\bERROR\b" if asked["err"] else r"\bWARN(?:ING)?\b")
    found = [i for i, ln in enumerate(lines) if level.search(ln)]
    # FATAL и гол Traceback също са грешки: кое се брои, не е казано.
    if not found or asked["err"] and any(re.search(r"\b(?:FATAL|CRITICAL|PANIC|SEVERE)\b", ln) for ln in lines):
        return ""
    starts = re.compile(r"[\[\d]" if re.match(r"[\[\d]", lines[found[0]]) else r"\S")

    def whole(i: int) -> list[int]:
        """Редът и продължението му (traceback под него)."""
        end = i + 1
        while end < len(lines) and end - i < 30 and not starts.match(lines[end]):
            end += 1
        return list(range(i, end))

    covered = {k for i in found for k in whole(i)}
    if asked["err"] and any(ln.startswith("Traceback") and i not in covered for i, ln in enumerate(lines)):
        return ""
    name = (level.search(lines[found[0]]) or [""])[0]
    if last is None:
        return f"{len(found)} {'ред' if len(found) == 1 else 'реда'} в {asked['f']} {'е' if len(found) == 1 else 'са'} с {name} (от общо {len(lines)})."
    count = int(last["n"]) if (last["n"] or "").isdigit() else _HOW_MANY.get((last["n"] or "").lower(), 1)
    # „кои са последните грешки“ без число: колко от тях?
    if not 0 < count <= 20 or not last["n"] and re.match(r"(?:последните|първите)$|грешките$|errors$", (last["last"] or "") or last["err"] or "", re.IGNORECASE):
        return ""
    some = found[-count:] if last["last"] else found[:count]
    shown = "\n".join(lines[k].rstrip()[:300] for i in some for k in whole(i))
    if redact(shown) != shown or "```" in shown:
        return ""
    edge = "Последният" if last["last"] else "Първият"
    said = f"{edge} ред с {name} в {asked['f']} е ред {some[0] + 1}" if len(some) == 1 else f"{'Последните' if last['last'] else 'Първите'} {len(some)} реда с {name} в {asked['f']}"
    return f"{said} (общо {len(found)} такива):\n```\n{shown}\n```"


def log_last_hint(request: str, workspace: Path) -> list[str]:
    """Същото за модела, когато той отговаря (на английски или с GENESIS_DIRECT=0)."""
    said = log_answer(request, workspace) if _LOG_LAST.fullmatch(request or "") else ""
    return [f"Намерено от Genesis: {' ┊ '.join(ln for ln in said.splitlines() if ln != '```')} {WHOLE_ANSWER}"] if said else []


def whole_answer(hint: str, request: str, workspace: Path) -> str:
    """Сметнатото като отговор, когато въпросът е един и то го изчерпва; "" — отговаря моделът."""
    english = re.match(r"\s*[a-z]+(?:'s)?\s+[a-z]+\b", request or "", re.IGNORECASE)               # „How many … from Варна“
    if not english and (shown := shown_rows(request, workspace) or log_answer(request, workspace)):
        return shown
    plain = hint.strip()
    if not plain.startswith("(") or not plain.endswith(f"{WHOLE_ANSWER})") or plain.count(WHOLE_ANSWER) != 1 or "\n" in plain or plain.count(" от Genesis") > 1:
        return ""
    if not re.search(r"[а-я]", _FILE.sub(" ", request or ""), re.IGNORECASE) or english:
        return ""
    sure = plain[1:-1] in table_answer(request, workspace)
    fact = plain[1:-1].removesuffix(WHOLE_ANSWER).strip()
    fact = re.sub(r"\s*Кажи числото [^.]*\.", "", re.sub(r"^(?:Сметнато|Преброено) от Genesis:?\s*", "", fact)).strip()
    if not sure and not _covered(fact[:1].upper() + fact[1:] if fact.startswith("по колоната") else fact, request, workspace):
        return ""
    fact = re.sub(r": (-?\d+(?:\.\d+)?) \(средно (-?\d+(?:\.\d+)?) от (\d+) реда\)", r": сума \1, средно \2 от \3 реда", fact)
    # Три и повече групи — на отделни редове.
    if parts := re.match(r"(?P<head>за .+? \(\d+ реда\)|.+? с \d+ полета|\d+ записа в \S+ по [^:]+|.+? \([^()]+\) са|.+?\. Всички по [^:]+): (?P<rest>.+)\.$", fact, re.DOTALL):
        listed = parts["rest"].split("; ")
        if len(listed) > 2:
            fact = parts["head"] + ":\n" + "\n".join(f"- {g}" for g in listed)
    return fact[:1].upper() + fact[1:] if re.match(r"(?:в|за|най|по|с|не|да)\b", fact) else fact        # „b в util.py“ е име
