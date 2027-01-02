"""Работа с CSV таблици, при която резултатът се знае от самата заявка: филтър, подреждане,
изчислена колона, обединяване.

Жив qwen3:4b, 2027-01-02, таблица от 80 реда: „само клиентите от Русе“ — част от редовете и
„успешно създаден“; подреждане, нова колона и обединяване — преписване наум, над 200 s. Затова
Genesis смята таблицата и я записва по обичайния път (WRITE_FILE), а моделът само отговаря."""
from __future__ import annotations

import datetime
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
)

_MAX_ROWS, _SMALL = 5000, 12
_CODE = re.compile(r"\b(?:функци\w*|скрипт\w*|програм\w*|клас\w*|код|function|script|program|class|code)\b|\?\s*$|^\s*(?:как|how)\b", re.IGNORECASE)
_NUMBER = re.compile(r"-?\d+(?:[.,]\d+)?")
# „по цена“, а колоната е price.
_ALSO = {"name": "им(?:е|ена)", "price": "цен[аи](?:та|те)?", "sum": "сум[аи](?:та|те)?", "amount": "сум[аи](?:та|те)?", "date": "дат[аи](?:та|те)?",
         "city": "град(?:а|ове)?", "age": "възраст(?:та)?", "qty": "количеств[оа](?:то)?", "quantity": "количеств[оа](?:то)?", "total": "общо", "year": "година(?:та)?"}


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


class _TableCheck(_ListCheck):
    """Таблица, която Genesis смята и записва. Наследникът връща готовите редове от _planned."""

    warn = TABLE_WARNING
    what = ""

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        self._root, self._want, self._sources = root, list[str](), list[str]()
        self._stamp: tuple[int, int] | None = None
        names = list(dict.fromkeys(_FILE.findall(request or "")))
        said = request or ""
        for n in names:
            said = said.replace(n, " ")
        if not names or any(Path(n).suffix.lower() not in (".csv", ".tsv") for n in names) or _CODE.search(said.strip()):
            return
        planned = self._planned(request, said, names)
        if planned is None or not planned[1]:
            return
        target, self._want = planned
        self._path, self.name, self._from = root / target, target, self._sources[0]
        import genesis_skills
        self._stamp = genesis_skills._file_stamp(self._path.resolve()) if self._path.exists() else None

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

    def hint(self) -> str:
        if not self.name or len(self._want) <= _SMALL or not self.wrong() or not self._ready():
            return ""
        return (f"\n\n({self.what.format(rows=len(self._want) - 1, source=' и '.join(self._sources), target=self.name)} Не чети и не преписвай редовете: "
                f"Genesis записва {self.name} вместо теб. Отговори само с едно изречение какво ще има в {self.name}.)")

    def _ready(self, limit: int = _READY_LINES) -> str:
        return super()._ready(_MAX_ROWS) if self._expected else ""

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
        if not self.name or len(self._want) <= _SMALL:
            return super().after(results) if self.name else ""
        # Само в заявката не стигаше: прочиташе ги и тръгваше да преписва 120 реда (1 от 3, 2027-01-02).
        if self._reminded >= 2 or not any(n in r.split("]", 1)[0] for r in results for n in self._sources) or not self.wrong() or not self._ready():
            return ""
        self._reminded += 1
        return f"\n\n(Не пиши {self.name}: Genesis го записва с всичките {len(self._want) - 1} реда. Отговори СЕГА само с едно изречение, без инструменти.)"

    def _fine(self, now: list[str], want: list[str]) -> bool:
        """Повече колони (напр. от кой файл е редът) са съзнателни, но само в истинска таблица с всички
        редове: в all.csv имаше едно изречение вместо данни и това минаваше (жив qwen3:4b, 2 от 2)."""
        have, full = _Table("\n".join(now)), _Table("\n".join(want))
        return sorted(now) == sorted(want) or len(have.rows) == len(full.rows) and set(have.head) > set(full.head)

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


_MERGE_ASK = re.compile(r"\b(?:обедини|обединете|слей|слепи|събери|merge|combine|concat\w*|join)\b", re.IGNORECASE)
_MERGE_OTHER = re.compile(r"\b(?:по|без|само|подреде\w*|сортир\w*|уникалн\w*|сум\w*|колон\w*|напиши|by|on|without|only|sort\w*|unique|sum\w*|columns?|write)\b", re.IGNORECASE)


class MergeCsvCheck(_TableCheck):
    """„Обедини a.csv и b.csv в all.csv“ с еднакви колони: два по 60 реда не стигаха за 200 s → 29–60 s."""

    what = "{source} са с еднакви колони, общо {rows} реда."

    def _planned(self, request: str, said: str, names: list[str]) -> tuple[str, list[str]] | None:
        if len(names) < 3 or not _MERGE_ASK.search(said) or _MERGE_OTHER.search(said):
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
        tests: list[tuple[int, Callable[[str], bool]]] = []
        for i, head in enumerate(table.head):
            hits = [v for v in dict.fromkeys(table.column(i)) if len(v) > 2 and v.lower() not in (h.lower() for h in table.head)
                    and not _NUMBER.fullmatch(v) and re.search(rf"(?<!\w){re.escape(v)}(?!\w)", said, re.IGNORECASE)]
            if len({h.lower() for h in hits}) > 1:
                return None                 # „от Русе и Варна“ — и двете или кое да е?
            if hits:
                tests.append((i, _same_as(hits[0])))
        digits = _NUMBER.findall(said)
        if len(digits) > 1 or len(tests) > 1:
            return None
        if digits:
            limit = Decimal(digits[0].replace(",", "."))
            test = next((t for rx, t in _COMPARE if re.search(rx + rf"\s*{re.escape(digits[0])}(?![\w.,]*\d)", said, re.IGNORECASE)), None)
            numeric = [i for i in range(len(table.head)) if table.numbers(i)]
            fit = [i for i in numeric if re.search(_named(table.head[i]), said, re.IGNORECASE)] or (numeric if len(numeric) == 1 else [])
            if test is None or len(fit) != 1:
                return None
            tests.append((fit[0], lambda c: (v := _value(c)) is not None and test(v, limit)))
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
        if not where or not _SORT_ASK.search(said) or _SORT_OTHER.search(re.sub(r"\bfirst\b", " ", said) if _UP.search(said) or _DOWN.search(said) else said):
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
        if len(names) != 1 or not asked or _COLUMN_OTHER.search(said):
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


TABLE_CHECKS: tuple[type[_TableCheck], ...] = (MergeCsvCheck, FilterCsvCheck, SortCsvCheck, NewColumnCheck)
