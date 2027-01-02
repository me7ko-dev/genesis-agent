"""Работа с CSV таблици, при която резултатът се знае от самата заявка: филтър, подреждане,
изчислена колона, обединяване.

Жив qwen3:4b, 2027-01-02, таблица от 80 реда: „само клиентите от Русе“ — част от редовете и
„успешно създаден“; подреждане, нова колона и обединяване — преписване наум, над 200 s. Затова
Genesis смята таблицата и я записва по обичайния път (WRITE_FILE), а моделът само отговаря."""
from __future__ import annotations

import datetime
import difflib
import re
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

from genesis_agent.list_check import (
    _FILE,
    _READY_LINES,
    TABLE_WARNING,
    CsvJsonCheck,
    _ListCheck,
    only_some,
)

_MAX_ROWS, _SMALL = 5000, 12
_CODE = re.compile(r"\b(?:функци\w*|скрипт\w*|програм\w*|клас\w*|код|function|script|program|class|code)\b|\?\s*$|^\s*(?:как|how)\b", re.IGNORECASE)
_NUMBER = re.compile(r"-?\d+(?:[.,]\d+)?")
# „по цена“, а колоната е price.
_ALSO = {"name": "име(?:то|на|ната)?", "price": "цен[аи](?:та|те)?", "sum": "сум[аи](?:та|те)?", "amount": "сум[аи](?:та|те)?", "date": "дат[аи](?:та|те)?",
         "city": "град(?:а|ът|ове|овете)?", "age": "възраст(?:та)?", "qty": "количеств[оа](?:то)?", "quantity": "количеств[оа](?:то)?", "total": "общо", "year": "година(?:та)?",
         "email": "(?:имейл|е-?мейл|e-?mail)[а-яa-z]*", "phone": "телефон\\w*", "client": "клиент(?:а|ът|и|ите)?", "product": "продукт(?:а|ът|и|ите)?", "category": "категори[ия](?:та|те)?",
         "status": "статус(?:а|ът)?", "stock": "наличност(?:та|и)?"}


def _named(head: str) -> str:
    """Образец за колоната в заявката — с името ѝ или с обичайната българска дума."""
    also = _ALSO.get(head.strip().lower())
    return rf"(?<!\w)(?:{re.escape(head.strip())}{'|' + also if also else ''})(?!\w)"


def _value(cell: str) -> Decimal | None:
    cell = cell.strip()
    return Decimal(cell.replace(",", ".")) if _NUMBER.fullmatch(cell) else None


def _shown(value: Decimal, comma: bool) -> str:
    said = f"{value:f}"
    said = said.rstrip("0").rstrip(".") if "." in said else said
    return said.replace(".", ",") if comma else said


class _Table:
    """Таблица, в която всеки ред на файла е един ред данни; празна, ако не е сигурно."""

    def __init__(self, text: str) -> None:
        text = text.removeprefix("\ufeff")
        self.lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
        self.rows = [[c.strip() for c in r] for r in CsvJsonCheck._table(text)]
        # Кавичките може да крият нов ред в клетка: тогава редовете на файла не са редове на таблицата.
        if len(self.rows) != len(self.lines) or not 2 <= len(self.rows) <= _MAX_ROWS:
            self.lines, self.rows = [], []
        self.head = self.rows[0] if self.rows else []
        self.mark = max((",", ";", "\t"), key=self.lines[0].count) if self.lines else ","

    def column(self, i: int) -> list[str]:
        return [r[i] for r in self.rows[1:]]

    def numbers(self, i: int) -> list[Decimal]:
        """Числата в колоната; [] — не всички са числа."""
        found = [v for c in self.column(i) if (v := _value(c)) is not None]
        return found if len(found) == len(self.rows) - 1 else []


def _unseen(root: Path, names: list[str]) -> None:
    """Показани са само първите редове: WRITE_FILE на модела върху целия файл пак се отказва."""
    import genesis_skills
    for name in names:
        path = (root / name).resolve()
        genesis_skills._SEEN_PATHS.discard(path)
        genesis_skills._SEEN_STAMPS.pop(path, None)


_MORE_ASKED = re.compile(r"\?|\b(?:кажи|обясни|опиши|покажи|напиши|провери|пусни|изпълни|изброй|прочети|комит\w*|защо|tell|explain|describe|show|run|check|list|read|why|commit)\b|[.!;]\s+\S", re.IGNORECASE)


def nothing_else_asked(request: str, names: list[str]) -> bool:
    """Заявката е само промяната: без въпрос, без второ изречение, без „и ми кажи“; на български, защото
    отговорът го пише Genesis."""
    for n in names:
        request = request.replace(n, " ")
    request = re.sub(r"[„“\"'`][^„“”\"'`]*[“”\"'`]", " ", request)        # „Провери сметката“ е име на задача
    return bool(re.search(r"[а-я]", request, re.IGNORECASE)) and not _MORE_ASKED.search(request.strip().rstrip(".! "))


class KnownFileCheck(_ListCheck):
    """Файл, който Genesis смята от заявката и записва сам. Наследникът попълва всичко с _knows."""

    what, rows, said, small = "", "редовете", "ще има в", _SMALL

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        self._root, self._want, self._sources = root, list[str](), list[str]()
        self._was: list[str] = []
        self._stamp: tuple[int, int] | None = None

    def partly(self) -> bool:
        """Смята само част от заявката: другите подсказки остават."""
        return False

    def done_text(self) -> str:
        """Отговорът, когато Genesis е свършил всичко сам — от файла, не от модела."""
        said = self.what.format(rows=len(self._want) - 1, source=" и ".join(self._sources), target=self.name).replace(" — кажи го", "")
        now = [ln.rstrip() for ln in self._text().splitlines()]
        # При голяма разбъркана таблица сравнението е бавно, а и никой няма да го чете.
        near = self._was and abs(len(now) - len(self._was)) <= 8 and len(set(now) ^ set(self._was)) <= 8
        changed = [ln for ln in list(difflib.unified_diff(self._was, now, lineterm="", n=0))[2:] if not ln.startswith("@@")] if near else []
        more = "\n```diff\n" + "\n".join(ln[:200] for ln in changed) + "\n```" if 0 < len(changed) <= 8 else ""
        return f"Готово, записах {self.name}. {said}{more}"

    def _knows(self, target: str, want: list[str]) -> None:
        import genesis_skills
        self._want = want
        self._path, self.name, self._from = self._root / target, target, self._sources[0]
        self._was = [ln.rstrip() for ln in self._text().splitlines()]
        self._stamp = genesis_skills._file_stamp(self._path.resolve()) if self._path.exists() else None

    def sure(self) -> bool:
        """Може да се запише направо, без модел — и малък файл."""
        return bool(self.name and not self.partly() and self.wrong() and self._ready())

    def hint(self) -> str:
        if not self.name or len(self._want) <= self.small or not self.wrong() or not self._ready():
            return ""
        return (f"\n\n({self.what.format(rows=len(self._want) - 1, source=' и '.join(self._sources), target=self.name)} Не чети и не преписвай {self.rows}: "
                f"Genesis записва {self.name} вместо теб. Отговори само с едно изречение какво {self.said} {self.name}.)")

    def _ready(self, limit: int = _READY_LINES) -> str:
        from genesis_agent.notifier import redact
        body = "\n".join(self._expected)
        # Файл, който сам описва таговете, би се прекъснал по средата.
        if not body or "[END_WRITE]" in body or "[WRITE_FILE" in body or redact(body) != body:
            return ""
        return f"Прати точно това:\n[WRITE_FILE: {self.name}]\n{body}\n[END_WRITE]"

    def shown(self, reply: str) -> str:
        """Моделът, който послуша „не чети“, не е виждал файла и записът му се отказваше. Genesis го е
        прочел, за да сметне редовете: видян е, но такъв, какъвто беше тогава — сменен ли е, отказът остава."""
        import genesis_skills
        path = self._path.resolve() if self.name else self._root
        same = bool(self._stamp) and genesis_skills._file_stamp(path) == self._stamp
        if self._stamp and not same and path not in genesis_skills.CHANGED_NOW:
            return ""                       # сменен отвън след заявката: сметнатото е от старите редове
        written = super().shown(reply)
        if written and same:
            genesis_skills._mark_seen(path, self._stamp)
        return written

    def note(self) -> str:
        """Без самата таблица, когато е дълга: 5000 реда в напомнянето са цял контекст."""
        if len(self._want) <= _READY_LINES:
            return super().note()
        self._nudged = True
        return f"[Система]: {self.wrong()}. Заявката не е изпълнена — поправи файла СЕГА (с кратък скрипт, не на ръка)."

    def after(self, results: list[str]) -> str:
        if not self.name or len(self._want) <= self.small:
            return super().after(results) if self.name else ""
        # Само в заявката не стигаше: прочиташе ги и тръгваше да преписва 120 реда (1 от 3, 2027-01-02).
        if self._reminded >= 2 or not any(n in r.split("]", 1)[0] for r in results for n in self._sources) or not self.wrong() or not self._ready():
            return ""
        self._reminded += 1
        return f"\n\n(Не пиши {self.name}: Genesis го записва с всичките {len(self._want) - 1} реда. Отговори СЕГА само с едно изречение, без инструменти.)"

    def brief(self, result: str) -> str:
        """Прочетеното накратко: 420 реда код са 46 s четене на процесор, а моделът няма да ги ползва."""
        head, _, body = result.partition("\n")
        if not self.name or len(self._want) <= self.small or not head.startswith("[READ_FILE") or not any(n in head for n in self._sources) \
                or not self.wrong() or not self._ready():
            return result
        rows = body.splitlines()
        if len(rows) <= self.small:
            return result
        _unseen(self._root, self._sources)
        return "\n".join([head, *rows[:5], f"… (още {len(rows) - 5} реда; Genesis ги знае)"])

    def short(self, reply: str) -> str:
        """Какво остава в историята от записа на Genesis: целият файл моделът го четеше пак (63 s)."""
        if not self._taken or len(self._want) <= self.small or not reply.startswith(f"[WRITE_FILE: {self.name}]"):
            return reply
        # Без фактите допълваше от себе си: „порт 9000, хост 0.0.0.0“, а хост такъв няма (жив qwen3:4b, 2027-01-02).
        fact = self.what.format(rows=len(self._want) - 1, source=" и ".join(self._sources), target=self.name)
        return f"Genesis записва {self.name} с готовото съдържание ({len(self._want)} реда). {fact}"

    def _fine(self, now: list[str], want: list[str]) -> bool:
        return now == want

    def wrong(self) -> str:
        self._expected = []
        if not self.name:
            return ""
        now = [ln.strip().removeprefix("\ufeff") for ln in self._text().splitlines() if ln.strip()]
        want = [ln.strip() for ln in self._want]
        if now and self._fine(now, want):
            return ""
        self._expected = self._want
        if not now:
            return f"{self.name} — още го няма"
        return f"{self.name} — " + (f"има {len(now) - 1} реда, а трябва да са {len(want) - 1}" if now[0] == want[0] and len(now) != len(want) else "редовете не са каквито се иска")


class _TableCheck(KnownFileCheck):
    """Таблица, която Genesis смята и записва. Наследникът връща готовите редове от _planned."""

    warn = TABLE_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__(request, root)
        names = list(dict.fromkeys(_FILE.findall(request or "")))
        said = request or ""
        for n in names:
            said = said.replace(n, " ")
        from genesis_agent.parts_check import split_request
        if split_request(request)[0]:
            return                          # две искания: parts_check ги смята едно по едно
        if not names or any(Path(n).suffix.lower() not in (".csv", ".tsv") for n in names) or _CODE.search(said.strip()):
            return
        planned = self._planned(request, said, names)
        if planned is None or not planned[1]:
            return
        self._knows(*planned)

    def _planned(self, request: str, said: str, names: list[str]) -> tuple[str, list[str]] | None:
        """(файл, готовите редове); None — заявката е за друго. Попълва _sources."""
        raise NotImplementedError

    def _read(self, name: str) -> _Table:
        self._path = self._root / name
        return _Table(self._text())

    def _source_and_target(self, request: str, names: list[str]) -> tuple[str, str] | None:
        """(от, в): един файл — на място; два — новият още го няма."""
        if len(names) == 1:
            return names[0], names[0]
        fresh = [n for n in names if not (self._root / n).exists()]
        if len(names) != 2 or len(fresh) != 1 or not re.search(rf"\b(?:в|във|into|to|in|as|като)\s+(?:\w+\s+){{0,2}}[`'\"„“]?{re.escape(fresh[0])}", request):
            return None
        return next(n for n in names if n != fresh[0]), fresh[0]

    def _fine(self, now: list[str], want: list[str]) -> bool:
        """Повече колони (напр. от кой файл е редът) са съзнателни, но само в истинска таблица с всички
        редове: в all.csv имаше едно изречение вместо данни и това минаваше (жив qwen3:4b, 2 от 2)."""
        have, full = _Table("\n".join(now)), _Table("\n".join(want))
        return sorted(now) == sorted(want) or len(have.rows) == len(full.rows) and set(have.head) > set(full.head)


_MERGE_ASK = re.compile(r"\b(?:обедини|обединете|слей|слепи|събери|merge|combine|concat\w*|join)\b", re.IGNORECASE)
_MERGE_OTHER = re.compile(r"\b(?:по|без|само|подреде\w*|сортир\w*|уникалн\w*|сум\w*|колон\w*|напиши|by|on|without|only|sort\w*|unique|sum\w*|columns?|write)\b", re.IGNORECASE)


class MergeCsvCheck(_TableCheck):
    """„Обедини a.csv и b.csv в all.csv“ с еднакви колони: два по 60 реда не стигаха за 200 s → 29–60 s."""

    what = "{source} са с еднакви колони, общо {rows} реда."

    def _planned(self, request: str, said: str, names: list[str]) -> tuple[str, list[str]] | None:
        if len(names) < 3 or only_some(request) or not _MERGE_ASK.search(said) or _MERGE_OTHER.search(said):
            return None
        *self._sources, target = names
        if not re.search(rf"\b(?:в|във|into|to|in|as)\s+(?:(?:един|нов|един\s+нов|a|one|new)\s+)?(?:файл\s+|file\s+)?[`'\"„“]?{re.escape(target)}", request) \
                or (self._root / target).exists():
            return None
        tables = [self._read(n) for n in self._sources]
        if any(not t.rows or t.lines[0] != tables[0].lines[0] for t in tables) or sum(len(t.rows) for t in tables) > _MAX_ROWS:
            return None
        return target, tables[0].lines + [ln for t in tables[1:] for ln in t.lines[1:]]


_FILTER_ASK = re.compile(r"\b(?:запиши|извади|извлечи|копирай|отдели|филтрирай|направи|създай|запази|остави|save|extract|copy|filter|write|create|keep|put)\b", re.IGNORECASE)
_FILTER_OTHER = re.compile(r"\b(?:колоните|подреде\w*|подреди|сортир\w*|първ\w*|последн\w*|без|освен|или|не|сбор\w*|броя?|уникалн\w*|групир\w*|най-\w+|между|започва\w*|"
                           r"columns|sort\w*|first|last|without|except|or|not|sum\s+of|count|unique|group\w*|between|top|starts?)\b|%", re.IGNORECASE)
_COMPARE: list[tuple[str, Callable[[Decimal, Decimal], bool]]] = [
    (r"(?:>=|поне|at\s+least)", lambda a, b: a >= b), (r"(?:<=|at\s+most)", lambda a, b: a <= b),
    (r"(?:>|над|повече\s+от|по-голям\w*\s+от|above|over|(?:more|greater|larger)\s+than)", lambda a, b: a > b),
    (r"(?:<|под|по-малк\w*\s+от|below|under|(?:less|smaller)\s+than)", lambda a, b: a < b)]


def _same_as(value: str) -> Callable[[str], bool]:
    return lambda cell: cell.lower() == value.lower()


_FILLER = re.compile(r"(?:и|в|във|от|с|със|на|за|до|са|е|има|имат|ли|се|те|тя|той|го|ги|чиито|чийто|които|който|където|само|всички|всичките|нов|нова|файл|файла|таблица|таблицата|колко|кои|кой|коя|каква|какво|какъв|брой|броя|"
                     r"изброй|над|под|поне|повече|по-\w+|най-\w+|общо|обща|общата|средн\w*|сбор\w*|сума\w*|стойност\w*|моля|\w*(?:запиши|извади|извлечи|копирай|отдели|филтрирай|направи|създай|запази|остави|изтрий|махни|премахни)|"
                     r"the|a|an|of|in|from|with|to|into|are|is|there|have|has|that|whose|where|and|for|only|all|new|file|table|how|many|much|which|what|who|count|list|over|above|below|under|more|less|greater|larger|smaller|than|at|least|most|"
                     r"save|extract|copy|filter|write|create|keep|put|delete|remove|drop|please|total|sum|average|mean|highest|lowest|largest|smallest|max\w*|min\w*)", re.IGNORECASE)
_QUALITY = re.compile(r"\w*(?:ени|ани|яни|вни|чни|лни|рни|тни|ити|или|али|ели|ен|ан|ed|ing)(?:те)?", re.IGNORECASE)


def _all_understood(table: _Table, said: str) -> bool:
    """Остава най-много една дума — какво се търси („клиентите“). „Колко неплатени поръчки има Ана“ иначе
    броеше всички поръчки на Ана: разбраната половина от условието е по-лоша от никаква."""
    for head in table.head:
        said = re.sub(_named(head), " ", said, flags=re.IGNORECASE)
    for i in range(len(table.head)):
        for v in set(table.column(i)):
            if len(v) > 2 and v.lower() in said.lower():
                said = re.sub(rf"(?<!\w){re.escape(v)}(?!\w)", " ", said, flags=re.IGNORECASE)
    left = {w.lower() for w in re.findall(r"[^\W\d][\w-]*", said) if not _FILLER.fullmatch(w)}
    return len(left) <= 1 and not any(_QUALITY.fullmatch(w) for w in left)


def _tests(table: _Table, said: str) -> list[tuple[int, Callable[[str], bool]]]:
    """Условието от заявката: стойност от колона („от Русе“) и/или сравнение с число; [] — не е ясно."""
    if not _all_understood(table, said):
        return []
    tests: list[tuple[int, Callable[[str], bool]]] = []
    for i, head in enumerate(table.head):
        hits = [v for v in dict.fromkeys(table.column(i)) if len(v) > 2 and v.lower() not in (h.lower() for h in table.head)
                and not _NUMBER.fullmatch(v) and re.search(rf"(?<!\w){re.escape(v)}(?!\w)", said, re.IGNORECASE)]
        if len({h.lower() for h in hits}) > 1:
            return []                 # „от Русе и Варна“ — и двете или кое да е?
        if hits:
            tests.append((i, _same_as(hits[0])))
    # „Клиент3“ е име, не сравнение с 3.
    digits = re.findall(r"(?<![\w.,-])-?\d+(?:[.,]\d+)?", said)
    if len(digits) > 1 or len(tests) > 1:
        return []
    if digits:
        limit = Decimal(digits[0].replace(",", "."))
        even = [i for i in range(len(table.head)) if table.numbers(i) and re.search(_named(table.head[i]) + rf"[`'\"“”]?\s*(?:==?|:|е|is)?\s*{re.escape(digits[0])}(?![\w.,]*\d)", said, re.IGNORECASE)]
        if len(even) == 1:
            return [*tests, (even[0], lambda c: _value(c) == limit)]
        test = next((t for rx, t in _COMPARE if re.search(rx + rf"\s*{re.escape(digits[0])}(?![\w.,]*\d)", said, re.IGNORECASE)), None)
        numeric = [i for i in range(len(table.head)) if table.numbers(i)]
        fit = [i for i in numeric if re.search(_named(table.head[i]), said, re.IGNORECASE)] or (numeric if len(numeric) == 1 else [])
        if test is None or len(fit) != 1:
            return []
        tests.append((fit[0], lambda c: (v := _value(c)) is not None and test(v, limit)))
    return tests


class FilterCsvCheck(_TableCheck):
    """„Запиши в ruse.csv само клиентите от Русе от c.csv“: бяха част от редовете, а отговорът — „само
    клиентите от Русе“, ok:true (жив qwen3:4b, 2027-01-02, 80 реда)."""

    what = "Търсените редове от {source} са {rows}."

    def _planned(self, request: str, said: str, names: list[str]) -> tuple[str, list[str]] | None:
        where = self._source_and_target(request, names)
        if not where or not _FILTER_ASK.search(said) or _FILTER_OTHER.search(said) \
                or where[0] == where[1] and not re.search(r"\b(?:остави|запази|keep)\s+(?:само|only)\b|\bkeep\s+only\b", said, re.IGNORECASE):
            return None
        table = self._read(where[0])
        if not table.rows:
            return None
        tests = _tests(table, said)
        if not tests:
            return None
        picked = [ln for ln, r in zip(table.lines[1:], table.rows[1:], strict=True) if all(t(r[i]) for i, t in tests)]
        if not picked or len(picked) == len(table.rows) - 1:
            return None
        self._sources = [where[0]]
        return where[1], [table.lines[0], *picked]

    def _fine(self, now: list[str], want: list[str]) -> bool:
        """По-малко колони при верния брой редове — също съзнателно."""
        have, full = _Table("\n".join(now)), _Table("\n".join(want))
        return super()._fine(now, want) or len(have.rows) == len(full.rows) and bool(have.head) and set(have.head) < set(full.head)


_SORT_ASK = re.compile(r"\b(?:подреди|сортирай|нареди|пренареди|sort|order|reorder)\b", re.IGNORECASE)
_SORT_OTHER = re.compile(r"\b(?:само|първ\w*|без|освен|след\s+това|после|всек\w+|групир\w*|покажи|изведи|only|first|without|then|each|show|print|group\w*)\b", re.IGNORECASE)
_UP = re.compile(r"най-(?:малк|ниск|стар|евтин)\w*\s+(?:към|до)|възходящ\w*|ascending|(?:lowest|smallest|cheapest|oldest)\s+(?:first|to)|нараства\w*", re.IGNORECASE)
_DOWN = re.compile(r"низходящ\w*|обратн?о|обратен|намаляващ\w*|най-(?:голям|висок|нов|скъп)\w*|descending|revers\w*|highest|largest|biggest|newest", re.IGNORECASE)


class SortCsvCheck(_TableCheck):
    """„Подреди c.csv по sum“: 80 реда не стигнаха за 200 s (жив qwen3:4b, 2027-01-02)."""

    what = "Редовете в {source} са {rows} и само се пренареждат."

    def _planned(self, request: str, said: str, names: list[str]) -> tuple[str, list[str]] | None:
        where = self._source_and_target(request, names)
        if not where or only_some(request) or not _SORT_ASK.search(said) or _SORT_OTHER.search(re.sub(r"\bfirst\b", " ", said) if _UP.search(said) or _DOWN.search(said) else said):
            return None
        table = self._read(where[0])
        fit = [i for i, h in enumerate(table.head) if re.search(_named(h), said, re.IGNORECASE)]
        if len(fit) != 1 or not re.search(rf"\b(?:по|by|on)\s+(?:\w+\s+)?[`'\"„“]?{_named(table.head[fit[0]])}", said, re.IGNORECASE):
            return None
        keys = self._keys(table, fit[0])
        if not keys:
            return None
        self._down = bool(_DOWN.search(said)) and not _UP.search(said)
        order = sorted(range(len(keys)), key=lambda n: keys[n], reverse=self._down)     # type: ignore[arg-type,return-value]
        self._column, self._sources = fit[0], [where[0]]
        return where[1], [table.lines[0], *(table.lines[n + 1] for n in order)]

    @staticmethod
    def _keys(table: _Table, column: int) -> list[Decimal] | list[datetime.date] | list[str]:
        if numbers := table.numbers(column):
            return numbers
        cells = table.column(column)
        if any(_value(c) is not None or not c for c in cells):
            return []                       # наполовина числа: къде отиват другите, не е казано
        dates = []
        for c in cells:
            m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", c)
            try:
                dates += [datetime.date(int(m[3]), int(m[2]), int(m[1]))] if m else []
            except ValueError:
                return []
        return dates if len(dates) == len(cells) else [c.casefold() for c in cells]

    def _fine(self, now: list[str], want: list[str]) -> bool:
        if sorted(now) != sorted(want) or now[0] != want[0]:
            return False
        keys = self._keys(_Table("\n".join(now)), self._column)
        return keys == sorted(keys, reverse=self._down)         # type: ignore[type-var,comparison-overlap]


_NEW_COLUMN = re.compile(r"(?=.*\b(?:добави|сложи|направи|създай|add|create|append)\b).*?\b(?:колона(?:та)?|column)\s+(?:с\s+име\s+|named\s+|called\s+)?[`'\"„“]?(?P<n>[^\W\d]\w*)[`'\"“”]?"
                         r"(?P<how>.*)", re.IGNORECASE | re.DOTALL)
_COLUMN_OTHER = re.compile(r"\b(?:само|ако|където|без|освен|закръгл\w*|първ\w*|преди|пред|след|only|if|where|without|except|round\w*|first|before|after)\b", re.IGNORECASE)
_SIGNS: list[tuple[str, Callable[[Decimal, Decimal], Decimal]]] = [
    (r"(?:\*|×|x|х|по|пъти|умножен\w*\s+(?:по|с)|times|multiplied\s+by)", lambda a, b: a * b),
    (r"(?:\+|плюс|plus)", lambda a, b: a + b), (r"(?:-|−|минус|minus)", lambda a, b: a - b)]


class NewColumnCheck(_TableCheck):
    """„Добави в c.csv колона vat, която е 20% от sum“: 80 реда се смятаха наум, над 200 s
    (жив qwen3:4b, 2027-01-02)."""

    what = "Новата колона е сметната за всичките {rows} реда на {source}."

    def _planned(self, request: str, said: str, names: list[str]) -> tuple[str, list[str]] | None:
        asked = _NEW_COLUMN.fullmatch(said.strip())
        if len(names) != 1 or not asked or only_some(request) or _COLUMN_OTHER.search(said):
            return None
        table = self._read(names[0])
        if not table.rows or asked["n"].lower() in (h.lower() for h in table.head):
            return None
        values = self._values(table, asked["how"])
        if not values:
            return None
        self._name, self._values_want, self._sources = asked["n"], values, [names[0]]
        comma = any("," in c for i in range(len(table.head)) if table.numbers(i) for c in table.column(i))
        if comma and table.mark == ",":
            return None
        return names[0], [f"{table.lines[0]}{table.mark}{asked['n']}", *(f"{ln}{table.mark}{_shown(v, comma)}" for ln, v in zip(table.lines[1:], values, strict=True))]

    @staticmethod
    def _values(table: _Table, how: str) -> list[Decimal]:
        columns = [(_named(h), table.numbers(i)) for i, h in enumerate(table.head) if table.numbers(i)]
        used = [(rx, v) for rx, v in columns if re.search(rx, how, re.IGNORECASE)]
        percents = re.findall(r"(\d+(?:[.,]\d+)?)\s*(?:%|процент\w*|на\s+сто|percent)", how, re.IGNORECASE)
        if len(used) == 1 and len(percents) == 1 and len(_NUMBER.findall(how)) == 1:
            share, (rx, cells) = Decimal(percents[0].replace(",", ".")) / 100, used[0]
            number = rf"{re.escape(percents[0])}\s*(?:%|процент\w*|на\s+сто|percent)"
            if re.search(rf"{number}\s+(?:от|of)\s+(?:the\s+)?[`'\"„“]?{rx}", how, re.IGNORECASE):
                return [v * share for v in cells]
            if re.search(rf"{rx}[`'\"“”]?\s*(?:плюс|\+|увеличен\w*\s+с|plus|increased\s+by)\s*{number}", how, re.IGNORECASE):
                return [v * (1 + share) for v in cells]
            return []
        if len(used) != 2 or _NUMBER.findall(how):
            return []
        for (a, first), (b, second) in ((used[0], used[1]), (used[1], used[0])):
            for sign, count in _SIGNS:
                if re.search(rf"{a}[`'\"“”]?\s*{sign}\s*[`'\"„“]?{b}", how, re.IGNORECASE):
                    return [count(x, y) for x, y in zip(first, second, strict=True)]
            for rx, sign_at in ((r"(?:произведение(?:то)?|product)", 0), (r"(?:сбор(?:ът|а)?|сума(?:та)?|sum)", 1)):
                if re.search(rf"\b{rx}\s+(?:на|от|of)\s+[`'\"„“]?{a}[`'\"“”]?\s+(?:и|and)\s+[`'\"„“]?{b}", how, re.IGNORECASE):
                    return [_SIGNS[sign_at][1](x, y) for x, y in zip(first, second, strict=True)]
        return []

    def _fine(self, now: list[str], want: list[str]) -> bool:
        have, full = _Table("\n".join(now)), _Table("\n".join(want))
        at = next((i for i, h in enumerate(have.head) if h.lower() == self._name.lower()), None)
        if at is None or len(have.rows) != len(full.rows) or [r[:at] + r[at + 1:] for r in have.rows] != [r[:-1] for r in full.rows]:
            return False
        # До стотинка: 0.398 и 0.4 са един и същ ДДС.
        return all(v is not None and abs(v - w) <= Decimal("0.0051") for v, w in zip(map(_value, have.column(at)), self._values_want, strict=True))


_DELETE_ROWS = re.compile(r"\s*(?:моля\s+|please\s+)?(?:изтрий|махни|премахни|delete|remove|drop)\b", re.IGNORECASE)


class DeleteRowsCheck(_TableCheck):
    """„Изтрий от c.csv всички клиенти от Варна“: 80 реда, преписвани наново, над 200 s (2027-01-02)."""

    what = "След изтриването в {source} остават {rows} реда."

    def _planned(self, request: str, said: str, names: list[str]) -> tuple[str, list[str]] | None:
        if len(names) != 1 or not _DELETE_ROWS.match(said) or _FILTER_OTHER.search(said) or re.search(r"\b(?:колон\w*|column\w*|повтар\w*|дублир\w*|duplicate\w*)\b", said, re.IGNORECASE):
            return None
        table = self._read(names[0])
        tests = _tests(table, said) if table.rows else []
        left = [ln for ln, r in zip(table.lines[1:], table.rows[1:], strict=True) if not all(t(r[i]) for i, t in tests)] if tests else []
        if not left or len(left) == len(table.rows) - 1:
            return None                     # всички редове или нито един: това се пита
        self._sources = names
        return names[0], [table.lines[0], *left]


_TWICE_ROWS = re.compile(r"\s*(?:моля\s+|please\s+)?(?:изтрий|махни|премахни|изчисти|delete|remove|drop)\s+(?:(?:всички(?:те)?|all|the|any)\s+){0,2}(?:(?:повтарящи(?:те)?|дублирани(?:те)?|duplicate|duplicated|repeated)\s+(?:се\s+)?"
                         r"(?:редове(?:те)?|записи(?:те)?|rows|lines|records)|дубликати(?:те)?|duplicates)\s*(?:от|from|in|в)?\s*[.!]?\s*", re.IGNORECASE)


class TwiceCheck(_TableCheck):
    """„Махни повтарящите се редове от u.csv“ — вярно, но след четене и на двете таблици, 69 s (2027-01-02)."""

    what = "Без повторенията в {source} остават {rows} реда."

    def _planned(self, request: str, said: str, names: list[str]) -> tuple[str, list[str]] | None:
        table = self._read(names[0])
        if len(names) != 1 or not _TWICE_ROWS.fullmatch(said) or not table.rows:
            return None
        seen = {tuple(c.strip() for c in r): ln for r, ln in zip(reversed(table.rows[1:]), reversed(table.lines[1:]), strict=True)}
        if len(seen) == len(table.rows) - 1:
            return None
        self._sources = names
        return names[0], [table.lines[0], *(seen[k] for k in dict.fromkeys(tuple(c.strip() for c in r) for r in table.rows[1:]))]

    def _fine(self, now: list[str], want: list[str]) -> bool:
        return now == want


_COLUMN_WORD = r"(?:колона(?:та)?|column|the)"
_DROP_COLUMN = re.compile(rf"\s*(?:моля\s+|please\s+)?(?:изтрий|махни|премахни|delete|remove|drop)\s+(?:{_COLUMN_WORD}\s+){{1,2}}[`'\"„“]?(?P<n>\w+)[`'\"“”]?(?:\s+column)?\s*(?:от|from|in|в)?\s*[.!]?\s*", re.IGNORECASE)
_NAME_COLUMN = re.compile(rf"\s*(?:моля\s+|please\s+)?(?:преименувай|прекръсти|rename)\s+(?:{_COLUMN_WORD}\s+){{1,2}}[`'\"„“]?(?P<n>\w+)[`'\"“”]?(?:\s+column)?(?:\s+(?:от|from|in|в))?\s+(?:на|to)\s+"
                          r"[`'\"„“]?(?P<new>\w+)[`'\"“”]?\s*(?:в|във|in)?\s*[.!]?\s*", re.IGNORECASE)


class ColumnCheck(_TableCheck):
    """„Махни колоната city от c.csv“ — 195 s за 80 реда (2027-01-02); и само смяна на името ѝ."""

    what = "Сменя се само колоната, редовете остават {rows}."

    def _planned(self, request: str, said: str, names: list[str]) -> tuple[str, list[str]] | None:
        drop, rename = _DROP_COLUMN.fullmatch(said), _NAME_COLUMN.fullmatch(said)
        asked = drop or rename
        if len(names) != 1 or not asked:
            return None
        table = self._read(names[0])
        at = [i for i, h in enumerate(table.head) if h.lower() == asked["n"].lower()]
        if len(at) != 1 or len(table.head) < 3 or any('"' in ln for ln in table.lines):
            return None
        self._sources = names
        if rename:
            if rename["new"].lower() in (h.lower() for h in table.head):
                return None
            return names[0], [table.mark.join(rename["new"] if i == at[0] else h for i, h in enumerate(table.head)), *table.lines[1:]]
        return names[0], [table.mark.join(c for i, c in enumerate(r) if i != at[0]) for r in table.rows]

    def _fine(self, now: list[str], want: list[str]) -> bool:
        return [[c.strip() for c in ln.split(",")] for ln in now] == [[c.strip() for c in ln.split(",")] for ln in want]


_SET_CELL = re.compile(r"\s*(?:моля\s+|please\s+)?(?:(?:в|във|in)\s*,?\s+)?(?:смени|промени|направи|задай|change|set|update)\s+(?P<rest>\S.*?)\s*(?:\s(?:в|във|in))?\s*[.!]?\s*", re.IGNORECASE)


class CellCheck(_TableCheck):
    """„В c.csv смени града на Клиент40 на Бургас“ — една клетка, над 200 s (2027-01-02)."""

    what = "Сменя се една клетка, редовете са {rows}."

    def _planned(self, request: str, said: str, names: list[str]) -> tuple[str, list[str]] | None:
        m = _SET_CELL.fullmatch(said)
        if len(names) != 1 or not m:
            return None
        table = self._read(names[0])
        for column, head in enumerate(table.head):
            asked = re.fullmatch(rf"(?:the\s+)?[`'\"„“]?{_named(head)}[`'\"“”]?\s+(?:на|of|for)\s+(?P<who>.+?)\s+(?:(?:от|from)\s+(?P<was>\S+)\s+)?(?:на|да\s+(?:е|бъде|стане)|to|be)\s+[`'\"„“]?(?P<v>[^`'\"“”]+)[`'\"“”]?", m["rest"], re.IGNORECASE)
            if not asked:
                continue
            who, value = asked["who"].strip("`'\"„“”").lower(), asked["v"].strip()
            rows = [(n, i) for n, r in enumerate(table.rows[1:], 1) for i, c in enumerate(r) if (i != column or not table.numbers(column)) and c.lower() == who]
            if len(rows) != 1 or table.mark in value or " и " in f" {value} " or '"' in table.lines[rows[0][0]]:
                return None                 # двама с това име, или още нещо след стойността
            row = table.rows[rows[0][0]]
            if table.numbers(column) and _value(value) is None or asked["was"] and asked["was"].lower() != row[column].lower():
                return None
            self._sources = names
            self.what = f"{head.strip()} на {asked['who'].strip()} се сменя от {row[column].strip()} на {value}.".replace("{", "(").replace("}", ")")
            lines = list(table.lines)
            lines[rows[0][0]] = table.mark.join(value if i == column else c for i, c in enumerate(row))
            return names[0], lines
        return None

    def _fine(self, now: list[str], want: list[str]) -> bool:
        return now == want


class ReportCheck(_ListCheck):
    """„Направи report.txt с общата сума по градове от c.csv“: 762 вместо 1288 и „успешно създаден“
    (жив qwen3:4b, 2027-01-02). Числата се знаят; как ще ги подреди, е работа на модела."""

    warn = TABLE_WARNING

    def __init__(self, request: str, root: Path) -> None:
        from genesis_agent.file_facts import WHOLE_ANSWER, column_hint
        super().__init__("", root)
        names = list(dict.fromkeys(_FILE.findall(request or "")))
        kinds = [Path(n).suffix.lower() in (".csv", ".tsv") for n in names]
        if len(names) != 2 or sum(kinds) != 1 or _CODE.search(request):
            return
        source, target = names[kinds.index(True)], names[kinds.index(False)]
        if Path(target).suffix.lower() not in (".txt", ".md") or (root / target).exists():
            return
        asked = re.sub(r"\b(?:направи|запиши|създай|make|write|create|save)\b", " ", request.replace(target, " "), flags=re.IGNORECASE)
        fact = next(iter(column_hint(asked, root)), "")
        pairs = re.findall(r"(?:: |; )([^:;]+): (-?\d+(?:\.\d+)?)(?=;|\.(?!\d)| \(средно)", fact)
        if WHOLE_ANSWER not in fact or not pairs:
            return
        self._fact = fact.split(" Кажи числото")[0].replace(WHOLE_ANSWER, "").strip()
        self._pairs = pairs
        self._path, self.name, self._from = root / target, target, source

    def hint(self) -> str:
        return f"\n\n({self._fact} Запиши точно тези числа в {self.name}; {self._from} няма нужда да се чете.)" if self.name else ""

    def wrong(self) -> str:
        self._expected = []
        text = self._text() if self.name else ""
        if not text.strip():
            return ""                       # липсващия файл го следи claim_check
        plain = re.sub(r"(?<=\d)[ \u00a0\u202f](?=\d{3}\b)", "", text).replace(",", ".")
        lost = [f"{who}: {n}" for who, n in self._pairs if not re.search(rf"(?<![\d.]){re.escape(n)}(?:\.0+)?(?![\d]|\.\d)", plain)]
        if not lost:
            return ""
        self._expected = [f"{who}: {n}" for who, n in self._pairs]
        return f"{self.name} — липсват верните числа: {', '.join(lost[:8])}"


_TWICE_ASK = re.compile(r"(?=.*\b(?:повтар\w*|дублир\w*|дубликат\w*|duplicate\w*|repeated)\b)(?=.*(?:\?|\b(?:кои|колко|има\s+ли|намери|изброй|which|how\s+many|find|list)\b)).*", re.IGNORECASE | re.DOTALL)


def twice_hint(request: str, workspace: Path) -> list[str]:
    """„Има ли повтарящи се имейли в u.csv и кои са?“ — 182 s за 60 реда (жив qwen3:4b, 2027-01-02)."""
    from genesis_agent.file_facts import _FILE as _DATA_FILE
    from genesis_agent.file_facts import WHOLE_ANSWER, _table
    from genesis_agent.notifier import redact
    names = list(dict.fromkeys(_DATA_FILE.findall(request)))
    said = _DATA_FILE.sub(" ", request)
    if len(names) != 1 or not _TWICE_ASK.fullmatch(said) or re.search(r"\b(?:махни|изтрий|премахни|напиши|запиши|скрипт\w*|функци\w*|remove|delete|write|script|function)\b", said, re.IGNORECASE):
        return []
    _, rows = _table(names[0], workspace)
    if not 2 <= len(rows) <= _MAX_ROWS or any(len(r) != len(rows[0]) for r in rows):
        return []
    # Първо точното име: „име“ + окончание хваща и „имейли“.
    fit = [i for i, h in enumerate(rows[0]) if re.search(_named(h), said, re.IGNORECASE)] \
        or [i for i, h in enumerate(rows[0]) if len(h.strip()) > 3 and re.search(_named(h).replace(")(?!\\w)", r")\w{0,3}(?!\w)"), said, re.IGNORECASE)]
    if len(fit) > 1 or not fit and not re.search(r"\b(?:редове\w*|записи\w*|rows?|records?|lines?)\b", said, re.IGNORECASE):
        return []
    counts: dict[str, int] = {}
    for r in rows[1:]:
        key = r[fit[0]].strip() if fit else ", ".join(c.strip() for c in r)
        if key:
            counts[key] = counts.get(key, 0) + 1
    twice = [(k, n) for k, n in counts.items() if n > 1]
    what = f"стойности в {rows[0][fit[0]].strip()}" if fit else "редове"
    if not twice:
        return [f"Преброено от Genesis: 0 повтарящи се {what} в {names[0]}. {WHOLE_ANSWER}"]
    return [f"Преброено от Genesis: {len(twice)} повтарящи се {what} в {names[0]}: {', '.join(f'{redact(k)[:80]} ({n} пъти)' for k, n in twice[:60])}{', …' if len(twice) > 60 else ''}. {WHOLE_ANSWER}"]


_ADD_ROW = re.compile(r"\s*(?:моля\s+|please\s+)?(?:добави|впиши|допиши|add|append)\b", re.IGNORECASE)


_NOT_A_ROW = re.compile(r"\b(?:колон\w*|column\w*|всек\w+|each|every|скрипт\w*|функци\w*|script|function)\b", re.IGNORECASE)
_WORDS = r"[A-ZА-Я][\w.-]*(?:\s+[A-ZА-Я][\w.-]*)*"
_CELL = rf"(?:[„“\"'`](?P<q>[^„“”\"'`]+)[“”\"'`]|(?P<w>{_WORDS}|[^\s,;]+))"


class NewRowCheck(_TableCheck):
    """„Добави в c.csv клиент Клиент81 от София със sum 55“ — всяка стойност е казана, редът се знае.

    С „прати само новия ред“ пак прочете таблицата и я запреписва, над 200 s (жив qwen3:4b, 2027-01-02,
    1 от 3, когато в заявката има и второ искане)."""

    what = "Новият ред е добавен накрая, общо {rows}."

    def _planned(self, request: str, said: str, names: list[str]) -> tuple[str, list[str]] | None:
        if len(names) != 1 or not _ADD_ROW.match(said) or _NOT_A_ROW.search(said):
            return None
        table = self._read(names[0])
        if not table.rows:
            return None
        left = re.sub(r"\s+(?:в|във|to|in|into)$", "", _ADD_ROW.sub("", said, count=1).strip(" .!"))
        left = " " + re.sub(r"^(?:(?:an?\s+|един\s+)?(?:new\s+|нов\s+)?(?:row|ред|запис|record)\b)?\s*(?:(?:в|във|to|in|into)\b)?\s*:?", "", left, flags=re.IGNORECASE) + " "
        row: dict[int, str] = {}
        for i, head in enumerate(table.head):
            place = r"|(?<!\w)(?:от|from)" if head.lower() in ("city", "town", "град") else ""
            found = re.search(rf"(?i:{_named(head)}{place})\s*[:=]?\s*" + _CELL, left)
            if found:
                row[i] = (found["q"] or found["w"]).strip()
                left = left[:found.start()] + " " + left[found.end():]
        missing = [i for i in range(len(table.head)) if i not in row]
        if len(missing) > 1 and (ids := table.numbers(missing[0])) and table.head[missing[0]].lower() in ("id", "№", "nr", "no") and ids == [ids[0] + n for n in range(len(ids))]:
            row[missing.pop(0)] = str(ids[-1] + 1)
        rest = re.sub(r"(?<!\w)(?:със?|и|на|за|нов[аио]?|with|and|new|an?|the)(?!\w)|[,;:]", " ", left, flags=re.IGNORECASE)
        named = re.fullmatch(rf"\s*(?:[a-zа-я]+\s+)?(?:[„“\"'`](?P<q>[^„“”\"'`]+)[“”\"'`]|(?P<w>{_WORDS}))\s*", rest)
        # Първата неказана е името, другите остават празни: за „клиент Клиент81 от София“ моделът
        # записваше измислена сума 0, и след „не измисляй“ (жив qwen3:4b, 2027-01-02, 5 от 5).
        unsaid = missing[1:] if row and named else []
        if missing and (len(missing) != 1 + len(unsaid) or not named) or not missing and rest.strip():
            return None
        if missing and named:
            row[missing[0]] = (named["q"] or named["w"]).strip()
        cells = [row.get(i, "") for i in range(len(table.head))]
        if any(table.mark in c or '"' in c for c in cells) or any(table.numbers(i) and _value(c) is None for i, c in enumerate(cells) if i not in unsaid):
            return None
        line = table.mark.join(cells)
        self._sources = names
        empty = f" За {', '.join(table.head[i] for i in unsaid)} не е казано нищо и остава празно — кажи го." if unsaid else ""
        self.what = f"Новият ред {line} се добавя накрая.{empty}".replace("{", "(").replace("}", ")")
        return names[0], [*table.lines, line]

    def _fine(self, now: list[str], want: list[str]) -> bool:
        return now == want


def new_row_hint(request: str, workspace: Path) -> list[str]:
    """„Добави в c.csv клиент Клиент81 от София“ — целият файл наново заради един ред, над 200 s."""
    names = list(dict.fromkeys(_FILE.findall(request or "")))
    if len(names) != 1 or Path(names[0]).suffix.lower() not in (".csv", ".tsv") or not _ADD_ROW.match(request) \
            or _NOT_A_ROW.search(request):
        return []
    check = MergeCsvCheck("", workspace)
    table = check._read(names[0])
    if len(table.rows) <= _SMALL:
        return []
    return [(f"{names[0]} е {len(table.rows) - 1} реда с колони {table.lines[0]} — не го чети и не го преписвай. Прати само новия ред, Genesis го слага накрая:\n"
             f"[EDIT_FILE: {names[0]}]\nстойностите, разделени с „{table.mark}“\n[END_EDIT]")]


_ROWS_ASK = re.compile(r"\b(?:колко|кои|кой|коя|брой|изброй|каква|какво|какъв|средн\w*|сбор\w*|сума\w*|which|how\s+many|how\s+much|list|what|who|count)\b", re.IGNORECASE)
_ROWS_OTHER = re.compile(r"\b(?:подреде\w*|подреди|сортир\w*|първ\w*|последн\w*|без|освен|или|не|уникалн\w*|групир\w*|между|започва\w*|напиши|запиши|направи|създай|добави|смени|изтрий|махни|поправи|"
                        r"функци\w*|скрипт\w*|програм\w*|процент\w*|по\s+(?:месеци|дни|години)|sort\w*|first|last|without|except|or|not|unique|group\w*|between|starts?|write|save|make|create|add|change|delete|remove|fix|"
                        r"function|script|program|percent)\b|%", re.IGNORECASE)
_STAT = re.compile(r"\b(?:сума\w*|сбор\w*|общо|общата|средн\w*|най-\w+|sum|total|average|mean|max\w*|min\w*|highest|lowest|largest|smallest)\b", re.IGNORECASE)


def rows_hint(request: str, workspace: Path) -> list[str]:
    """„Колко клиента в c.csv са от Русе?“, „каква е сумата за Русе?“ — броене и сметка само по част от
    редовете. Жив qwen3:4b, 2027-01-02: при 70–80 реда това са 83 s четене, а броят често е грешен."""
    from genesis_agent.file_facts import _FILE as _DATA_FILE
    from genesis_agent.file_facts import WHOLE_ANSWER, _table
    from genesis_agent.notifier import redact
    names = list(dict.fromkeys(_DATA_FILE.findall(request)))
    said = _DATA_FILE.sub(" ", request)
    if len(names) != 1 or not _ROWS_ASK.search(said) or _ROWS_OTHER.search(said):
        return []
    mark, rows = _table(names[0], workspace)
    if not 2 <= len(rows) <= _MAX_ROWS or any(len(r) != len(rows[0]) for r in rows):
        return []
    table = _Table("")
    table.rows = [[c.strip() for c in r] for r in rows]
    table.head, table.mark = table.rows[0], mark
    tests = _tests(table, said)
    picked = [r for r in table.rows[1:] if all(t(r[i]) for i, t in tests)] if tests else []
    if not picked:
        return []
    used = {i for i, _ in tests}
    where = f"{len(picked)} от {len(table.rows) - 1} реда в {names[0]}"
    values = [i for i, h in enumerate(table.head) if i not in used and table.numbers(i) and re.search(_named(h), said, re.IGNORECASE)]
    # „със sum над 95“ е условие, не молба за сбор.
    plain = said
    for i in used:
        plain = re.sub(_named(table.head[i]), " ", plain, flags=re.IGNORECASE)
    if _STAT.search(plain):
        if len(values) != 1:
            return []
        numbers = [v for r in picked if (v := _value(r[values[0]])) is not None]
        total = sum(numbers, Decimal(0))
        return [(f"Сметнато от Genesis за {table.head[values[0]]} само при търсените редове ({where}): сума {_shown(total, False)}, средно {_shown(round(total / len(numbers), 4), False)}, "
                 f"най-малко {_shown(min(numbers), False)}, най-голямо {_shown(max(numbers), False)}. {WHOLE_ANSWER}")]
    label = next((i for i, h in enumerate(table.head) if re.fullmatch(r"name|title|име|заглавие|продукт|стока|product|item", h, re.IGNORECASE)),
                 next((i for i in range(len(table.head)) if i not in used and not table.numbers(i)), 0))
    listed = [redact(r[label]) for r in picked]
    who = f": {', '.join(listed)}" if len(listed) <= 60 and sum(map(len, listed)) <= 1500 else ""
    return [f"Преброено от Genesis: {where} отговарят на условието{who}. {WHOLE_ANSWER}"]


TABLE_CHECKS: tuple[type[_TableCheck], ...] = (MergeCsvCheck, FilterCsvCheck, SortCsvCheck, NewColumnCheck, DeleteRowsCheck, TwiceCheck, ColumnCheck, CellCheck, NewRowCheck)
