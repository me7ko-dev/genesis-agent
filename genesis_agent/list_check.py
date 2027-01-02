"""„Махни повтарящите се редове от X“ и „подреди редовете в X“: така ли е във файла.

Жив qwen3:4b, 2027-01-01, „без да гледаш големи и малки букви“: в names.txt останаха
„Ана“ и „ана“, а отговорът беше „задачата е изпълнена“ (2 от 2). Кои редове се
повтарят, се вижда от файла — казва се преди хода и се проверява след него.
Същия ден „подреди редовете по номера отпред“: прати файла, какъвто си беше, и прие
„вече е във файла“ за „вече са подредени“ — ok:true, нищо не е сменено. А „извади
всички ERROR редове от app.log в errors.txt“ записа само „Error lines from app.log:“."""
from __future__ import annotations

import ast
import builtins
import csv
import datetime
import difflib
import html
import io
import itertools
import json
import os
import re
import sys
import tokenize
from collections.abc import Iterator
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

DUP_WARNING = "⚠ Повторенията не са махнати както трябва"
SORT_WARNING = "⚠ Редовете не са подредени както трябва"
EXTRACT_WARNING = "⚠ Не всички търсени редове са извадени"
KEY_WARNING = "⚠ Ключът не е махнат както трябва"
NUMBER_WARNING = "⚠ Редовете не са номерирани както трябва"
SECRET_WARNING = "⚠ Тайната още е в кода"
TIDY_WARNING = "⚠ Файлът не е изчистен както трябва"
MOVED_WARNING = "⚠ Файлът не е преместен докрай"
COMMENT_WARNING = "⚠ Коментарите не са махнати както трябва"
IMPORT_WARNING = "⚠ Неизползваните import-и не са махнати"
SECTION_WARNING = "⚠ Разделът не е където се иска"
SHARED_WARNING = "⚠ Функцията още стои и на двете места"
ROWS_WARNING = "⚠ Редовете не са махнати както трябва"
PACKAGES_WARNING = "⚠ В requirements.txt още липсват пакети"
ADD_WARNING = "⚠ При добавянето изчезнаха стари редове"
MUTATES_WARNING = "⚠ Функцията още променя подадения списък"
CLASS_WARNING = "⚠ Класът не е сложен на елемента"
MOVE_DEF_WARNING = "⚠ Функцията или класът не е преместен докрай"
PHONE_WARNING = "⚠ Промяната не е само за телефон"
BUTTON_WARNING = "⚠ Новият бутон не прави нищо"
UNUSED_WARNING = "⚠ Изнесената функция не се ползва"
CONST_WARNING = "⚠ Константата не се ползва навсякъде"
SLOW_WARNING = "⚠ Функцията още е бавна"
MENU_WARNING = "⚠ Връзката не е в менюто на всички страници"
IGNORE_WARNING = "⚠ .gitignore не е какъвто се иска"
PERCENT_WARNING = "⚠ Сметката с процентите не е вярна"
REQUIRED_WARNING = "⚠ Полетата не са задължителни"
DELETE_WARNING = "⚠ Файловете не са изтрити"
ARGV_WARNING = "⚠ Команда от заявката не тръгва"
CSV_JSON_WARNING = "⚠ JSON файлът не е като таблицата"
FACT_WARNING = "⚠ Отговорът не е това, което Genesis сметна"
DATES_WARNING = "⚠ Датите не са в искания формат"
PAGE_TABLE_WARNING = "⚠ Таблицата не е в страницата"
TABLE_WARNING = "⚠ Таблицата не е каквато се иска"      # проверките са в table_check.py
TEXT_WARNING = "⚠ Смяната не е навсякъде"                # … и в text_check.py
WARNINGS = (DUP_WARNING, SORT_WARNING, EXTRACT_WARNING, KEY_WARNING, NUMBER_WARNING, SECRET_WARNING, COMMENT_WARNING, TIDY_WARNING,
            MOVED_WARNING, IMPORT_WARNING, SECTION_WARNING, SHARED_WARNING,
            ROWS_WARNING, PACKAGES_WARNING, ADD_WARNING, MUTATES_WARNING, CLASS_WARNING,
            MOVE_DEF_WARNING, PHONE_WARNING, BUTTON_WARNING, UNUSED_WARNING, CONST_WARNING, SLOW_WARNING, MENU_WARNING, IGNORE_WARNING, PERCENT_WARNING, REQUIRED_WARNING, DELETE_WARNING, ARGV_WARNING, CSV_JSON_WARNING, FACT_WARNING, DATES_WARNING, PAGE_TABLE_WARNING, TABLE_WARNING, TEXT_WARNING)
_ASK = re.compile(r"\b(?:(?:пре)?махн\w*|изтри\w*|изчисти\w*|remove|delete|drop)\b[^.\n]{0,40}?"
                  r"\b(?:повтарящ\w*|повторени\w*|дублира\w*|дубликат\w*|duplicates?|duplicated|repeated)\b", re.IGNORECASE)
_ANY_CASE = re.compile(r"(?:големи\w*\s+(?:и|или)\s+малки|малки\w*\s+(?:и|или)\s+големи|главни\w*\s+(?:и|или)\s+малки|"
                       r"регистър|case[- ]?insensitive|ignor\w+\s+(?:the\s+)?case|regardless\s+of\s+case)", re.IGNORECASE)
_SAME_CASE = re.compile(r"\b(?:различни|различават|case[- ]sensitive)\b", re.IGNORECASE)
# Код, друг файл за резултата или повторение по колона не са „същият ред два пъти“.
_OTHER = re.compile(r"\b(?:функци\w*|скрипт\w*|програм\w*|напиши|направи|function|script|write|нов\w*\s+файл|new\s+file|"
                    r"колон\w*|поле\w*|column|field|еднакъв|еднаква|еднакви|същи[ят]\w*\s+(?!ред)\w+|by|по\s+(?!ред)\w+)\b",
                    re.IGNORECASE)
# „и т.н.“, „т.е.“ и „e.g.“ не са файлове.
_FILE = re.compile(r"(?<![\w./\\-])(?!(?:т\.[нед]|[ie]\.[eg])\b)[\w./\\-]*\w\.\w{1,8}\b")
_TYPES = {".txt", ".csv", ".tsv", ".list", ".lst", ".md", ".log"}
_MAX_BYTES, _READY_LINES, _HINT_LINES = 200_000, 60, 25
_SORT = re.compile(r"\b(?:подреди|сортирай|нареди|пренареди|sort|order|reorder)\b", re.IGNORECASE)
_BY_NUMBER = re.compile(r"\bпо\s+(?:\w+\s+)?(?:номер\w*|числ\w+)|\b(?:by|leading)\s+(?:the\s+)?(?:leading\s+)?numbers?\b|\bnumerically\b",
                        re.IGNORECASE)
_BY_LETTER = re.compile(r"азбу\w+|\balphabetical\w*", re.IGNORECASE)
_DOWN = re.compile(r"низходящ\w*|обратен|обратно|намаляващ\w*|най-голям\w*|descending|reversed?|largest", re.IGNORECASE)
# „по номер“ е самият ключ тук, не колона.
_SORT_OTHER = re.compile(r"\b(?:функци\w*|скрипт\w*|програм\w*|напиши|направи|function|script|write|нов\w*\s+файл|new\s+file|"
                         r"колон\w*|поле\w*|column|field|после|след това|then|дължин\w*|length|и\s+(?:махни|изтрий|премахни|добави))\b",
                         re.IGNORECASE)
_TAKE = re.compile(r"\b(?:извади|извлечи|запиши|запази|копирай|отдели|филтрирай|extract|copy|save|filter)\b", re.IGNORECASE)
_WORD = r"(?:[\"'`„“](?P<q>[^\"'`„“”\n]{1,60})[\"'`“”]|(?P<w>[A-ZА-Я][A-ZА-Я_]+\b))"
# Без кавички — само дума с главни букви (ERROR): „старите редове“ не е какво да се търси.
_LINES_WITH = [re.compile(p) for p in (
    _WORD + r"\s+(?:редове|редовете|реда|lines|rows)\b",
    r"\b(?:редове|редовете|lines|rows)\b,?\s+(?:с|със|съдържащи|които\s+съдържат|в\s+които\s+(?:има|пише)|"
    r"with|containing|that\s+contain)\s+" + _WORD)]
_TAKE_OTHER = re.compile(r"\b(?:функци\w*|скрипт\w*|програм\w*|напиши|направи|function|script|write|без|не\s+съдържат|without|"
                         r"not|последн\w*|първ\w*|last|first|(?:и|или|and|or)\s+[A-ZА-Я]{2,})\b")
_NUMBER = re.compile(r"\s*(?:[-*]\s+)?(-?\d+(?:[.,]\d+)?)")


_PART = [re.compile(p, flags) for p, flags in (
    (r"\b(?:само|единствено|only)\s+(?:(?:за|на|от|при|for|on|from)\b|тези\b|онези\b|those\b|(?:the\s+)?(?:редове|записите|клиентите|rows)\b|(?:първите|последните|(?:the\s+)?(?:first|last))\s+\d)", re.IGNORECASE),
    (r"\b(?:освен|except|excluding)\b|\b(?:където|чиито|чийто|whose|where)\b", re.IGNORECASE),
    (r"\b(?:без|without)\s+[`'\"„“]?[А-ЯA-Z][а-яa-z]", 0),
    # „за Русе“, „за новите клиенти“ — но не „за всички клиенти“ и „колона за ДДС“.
    (r"\b(?:за|при|for)\s+(?:the\s+)?[`'\"„“]?[А-ЯA-Z][а-яa-z]", 0),
    (r"\b(?:за|при|for)\s+(?!всичк|всек|всяк|all\b|each\b|every\b)(?:[^\W\d]+\s+)?(?:клиенти|редовете|стоките|продуктите|служителите|записите|хората|clients|customers|rows|products|items|employees|people)", re.IGNORECASE))]


def only_some(request: str) -> bool:
    """Заявката е само за част от редовете, а проверката прави всичките.

    „Увеличи sum с 10% за клиентите от Русе“: Genesis сам промени и останалите градове и отговорът
    потвърди Русе (жив qwen3:4b, 2027-01-02). Същото условие пропускаха още осем проверки."""
    return any(rx.search(request or "") for rx in _PART)


class _ListCheck:
    """Файл с редове, за който от самата заявка се знае какъв трябва да стане."""

    warn = ""

    def __init__(self, request: str, root: Path) -> None:
        self.name, self._nudged, self._reminded = "", False, 0
        self._from, self._taken = "", False
        self._expected: list[str] = []
        names = list(dict.fromkeys(_FILE.findall(request or "")))
        if len(names) != 1 or only_some(request):
            return
        self._path = root / names[0]
        if self._path.suffix.lower() in _TYPES and (lines := self._lines()) and self._plan(request, lines):
            self.name = names[0]

    def _plan(self, request: str, lines: list[tuple[int, str]]) -> bool:
        """Попълва _expected; False — заявката е за друго или файлът вече е наред."""
        raise NotImplementedError

    def _wrong(self, now: list[str]) -> list[str]:
        raise NotImplementedError

    def hint(self) -> str:
        raise NotImplementedError

    def _text(self) -> str:
        from genesis_agent import sandbox
        try:
            if not self._path.is_file() or self._path.stat().st_size > _MAX_BYTES or sandbox.file_secret_reason(self._path):
                return ""
            return self._path.read_text(encoding="utf-8")
        except (OSError, ValueError):
            return ""

    def _lines(self) -> list[tuple[int, str]]:
        return [(i, ln.strip()) for i, ln in enumerate(self._text().splitlines(), 1) if ln.strip()]

    def _ready(self, limit: int = _READY_LINES) -> str:
        """Готовият запис. Само „остават: Ана | Боян“ не стигаше: първо преписваше стария
        файл и после премисляше до 80 s (жив qwen3:4b, 2027-01-01)."""
        from genesis_agent.notifier import redact
        if len(self._expected) > limit or any(len(ln) > 200 for ln in self._expected):
            return ""
        body = "\n".join(self._expected)
        # READ_FILE скрива ключове и пароли; готовият запис не бива да ги издава.
        seen = self._seen(body)
        return "" if redact(seen) != seen else f"Прати точно това:\n[WRITE_FILE: {self.name}]\n{body}\n[END_WRITE]"

    def _seen(self, body: str) -> str:
        """Това, в което се търсят тайни преди показване."""
        return body

    def wrong(self) -> str:
        """Какво не е наред във файла сега; "" — всичко е, както трябва."""
        said = self._wrong([ln for _, ln in self._lines()]) if self.name else []
        return f"{self.name} — {'; '.join(said)}" if said else ""

    def due(self) -> bool:
        return not self._nudged and bool(self.wrong())

    def waits(self, reply: str) -> bool:
        """Отговорът пита оператора — тогава не се подканя."""
        return False

    def note(self) -> str:
        self._nudged = True
        return f"[Система]: {self.wrong()}. Заявката не е изпълнена — поправи файла СЕГА. {self._ready()}".rstrip()

    def after(self, results: list[str]) -> str:
        """Към резултата: готовият запис, докато файлът още не е наред.

        Само в заявката не стигаше: след READ_FILE жив qwen3:4b (2027-01-01) преписваше
        стария файл, получаваше „вече е във файла“ и обявяваше край (2 от 3 проби)."""
        here = [r for r in results if r.startswith(("[READ_FILE", "[EDIT_FILE", "[WRITE_FILE"))
                and any(n and n in r.split("]", 1)[0] for n in (self.name, self._from))]
        if not here or self._reminded >= 2 or not (wrong := self.wrong()) or not (ready := self._ready()):
            return ""
        self._reminded += 1
        return f"\n\n({wrong}. {ready})"

    def shown(self, reply: str) -> str:
        """Записът, ако отговорът показва точно верния файл в блок, но не го е пратил.

        Жив qwen3:4b, 2027-01-01: „ключът е махнат, съдържанието е: ```json …```“ — и на
        повторната молба пак същото. Само при пълно съвпадение; пише се по обичайния път."""
        if not self.name:
            return ""
        want = [ln.rstrip() for ln in self._expected]
        # И без ```: „1. Отвори файла / 2. …“ направо в отговора (3 от 3 при „номерирай редовете“).
        bare = reply if len(want) > 1 else ""
        for block in [*re.findall(r"^```[\w-]*[ \t]*\n(.*?)^```", reply or "", re.DOTALL | re.MULTILINE), bare]:
            if not self._taken and want and [ln.rstrip() for ln in (block or "").strip().splitlines()] == want:
                self._taken = True
                return f"[WRITE_FILE: {self.name}]\n" + "\n".join(self._expected) + "\n[END_WRITE]"
        # Същия ден, „паролата да се чете от средата“: получи готовия файл два пъти, отговори
        # „актуализиран е“ и не го прати (3 от 3). Каквото ще му се каже да прати, се записва.
        ready = "" if self._taken or (reply or "").rstrip().endswith("?") else self._ready(400)
        if ready:
            self._taken = True
        return ready.partition("\n")[2]

    def warning(self) -> str:
        return f"{self.warn}: {wrong}" if (wrong := self.wrong()) else ""


class DupCheck(_ListCheck):
    warn = DUP_WARNING

    def _plan(self, request: str, lines: list[tuple[int, str]]) -> bool:
        if not _ASK.search(request) or _OTHER.search(request):
            return False
        self._fold = bool(_ANY_CASE.search(request)) and not _SAME_CASE.search(request)
        seen: set[str] = set()
        self._extra: list[tuple[int, str]] = []
        for number, line in lines:
            if self._key(line) in seen:
                self._extra.append((number, line))
            else:
                seen.add(self._key(line))
                self._expected.append(line)
        return bool(self._extra)

    def _key(self, line: str) -> str:
        return line.casefold() if self._fold else line

    def hint(self) -> str:
        """Преди хода, само за локален модел; "" — няма такава заявка или повторенията са много."""
        if not self.name or len(self._extra) > 20:
            return ""
        rows = ", ".join(f"ред {n} „{ln[:60]}“" for n, ln in self._extra)
        return f"\n\n(Повторени редове в {self.name}: {rows}. Махни точно тях.)"

    def _wrong(self, now: list[str]) -> list[str]:
        keys = [self._key(ln) for ln in now]
        twice = list(dict.fromkeys(ln for i, ln in enumerate(now) if keys[i] in keys[:i]))
        lost = [ln for ln in self._expected if self._key(ln) not in keys]
        return ([f"още се повтаря {', '.join(twice[:5])}"] if twice else []) \
            + ([f"изчезна {', '.join(lost[:5])}"] if lost else [])


class SortCheck(_ListCheck):
    warn = SORT_WARNING

    def _plan(self, request: str, lines: list[tuple[int, str]]) -> bool:
        number, letter = bool(_BY_NUMBER.search(request)), bool(_BY_LETTER.search(request))
        # CSV има заглавен ред, а Markdown — заглавия: там „редовете“ не са всички.
        if not _SORT.search(request) or number == letter or _SORT_OTHER.search(request) \
                or self._path.suffix.lower() in (".csv", ".tsv", ".md"):
            return False
        self._numbers, self._down = number, bool(_DOWN.search(request))
        rows = [ln for _, ln in lines]
        if number and not all(_NUMBER.match(ln) for ln in rows):
            return False
        self._expected = sorted(rows, key=self._key, reverse=self._down)
        return self._expected != rows and [self._key(x) for x in self._expected] != [self._key(x) for x in rows]

    def _key(self, line: str) -> tuple[float, str]:
        m = _NUMBER.match(line) if self._numbers else None
        return (float(m[1].replace(",", ".")), "") if m else (0.0, "" if self._numbers else line.casefold())

    def hint(self) -> str:
        """Преди хода, само за локален модел; "" — няма такава заявка или редовете са много."""
        ready = self._ready(_HINT_LINES) if self.name else ""
        return f"\n\n({self.name} още не е подреден. Първо го прочети, после: {ready})" if ready else ""

    def _wrong(self, now: list[str]) -> list[str]:
        lost = [ln for ln in self._expected if ln not in now]
        keys = [self._key(ln) for ln in now]
        said = ["редовете не са подредени"] if keys != sorted(keys, reverse=self._down) else []
        return said + ([f"изчезна {', '.join(lost[:5])}"] if lost else [])


_NUMBER_ASK = re.compile(r"\b(?:номерирай|number)\s+(?:(?:всички|всеки|all|the|each|every)\s+){0,2}(?:редове(?:те)?|ред|lines?|rows?)\b", re.IGNORECASE)
_NUMBER_OTHER = re.compile(r"\b(?:от\s+\d+|започни|започвайки|starting|from\s+\d+|през|само|only|без|except|and|after|след|"
                           r"и\s+(?!т\.)\w+|функци\w*|скрипт\w*|програм\w*|напиши|function|script|write)\b", re.IGNORECASE)


class NumberCheck(_ListCheck):
    """„Номерирай редовете в steps.txt“: жив qwen3:4b, 2027-01-01, прати само „1. 2. 3.“
    без текста, а после „файлът е празен“ (0 от 3)."""

    warn = NUMBER_WARNING

    def _plan(self, request: str, lines: list[tuple[int, str]]) -> bool:
        if not _NUMBER_ASK.search(request) or _NUMBER_OTHER.search(request) or any(_NUMBER.match(ln) for _, ln in lines) \
                or self._path.suffix.lower() in (".csv", ".tsv", ".md"):
            return False
        mark = m[1] if (m := re.search(r"(?<!\d)1\s?([.):])", request)) else "."
        self._expected = [f"{i}{mark} {ln}" for i, (_, ln) in enumerate(lines, 1)]
        return True

    def hint(self) -> str:
        return ""                   # готовият файл идва след READ_FILE

    def _wrong(self, now: list[str]) -> list[str]:
        want = [" ".join(ln.split()) for ln in self._expected]
        have = [" ".join(ln.split()) for ln in now]
        bad = next((w for w in want if w not in have), "")
        return [f"няма ред „{bad[:80]}“"] if bad else []


class ExtractCheck(_ListCheck):
    """„Извади редовете с X от A в B“ — кои са, се знае от A."""

    warn = EXTRACT_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        request = request or ""
        names = list(dict.fromkeys(_FILE.findall(request)))
        found = next((m for p in _LINES_WITH if (m := p.search(request))), None)
        if len(names) != 2 or found is None or not _TAKE.search(request) or _TAKE_OTHER.search(request):
            return
        self._word = found["q"] or found["w"]
        self._from, target = names[0], root / names[1]
        self._path = root / names[0]
        if {self._path.suffix.lower(), target.suffix.lower()} - _TYPES or not (lines := self._lines()):
            return
        self._expected = [ln for _, ln in lines if self._word in ln]
        self._others = {ln for _, ln in lines[1:] if self._word not in ln}      # първият може да е заглавен
        self._path = target
        if self._expected:
            self.name = names[1]

    def _ready(self, limit: int = _READY_LINES) -> str:
        from genesis_agent.code_check import PYTHON
        if ready := super()._ready(limit):
            return ready
        if not all(re.fullmatch(r"[\w ./:-]+", x) for x in (self._word, self._from, self.name)):
            return ""
        return (f"Прати точно това:\n[RUN_CMD: {PYTHON} -c \"open('{self.name}','w',encoding='utf-8').writelines("
                f"x for x in open('{self._from}',encoding='utf-8') if '{self._word}' in x)\"]")

    def hint(self) -> str:
        """Преди хода, само за локален модел; "" — няма такава заявка."""
        if not self.name:
            return ""
        return f"\n\n(Редовете с {self._word} в {self._from} са {len(self._expected)}. {self._ready(_HINT_LINES)})"

    def _wrong(self, now: list[str]) -> list[str]:
        have = set(now)
        lost = [ln for ln in self._expected if ln not in have]
        extra = [ln for ln in now if ln in self._others]
        return ([f"липсват {len(lost)} от {len(self._expected)} реда с {self._word}, напр. {lost[0][:80]}"] if lost else []) \
            + ([f"има и редове без {self._word}, напр. {extra[0][:80]}"] if extra else [])


_KEY_ASK = re.compile(r"\b(?:(?:пре)?махни|изтрий|remove|delete|drop)\s+(?:(?:ключа|полето|настройката|реда|the|key|field|setting)\s+){0,2}"
                      r"[\"'`„“]?(?P<k>[^\W\d][\w-]*)[\"'`“”]?\s+(?:от|from|in|в)\b", re.IGNORECASE)
_KEY_TOP = re.compile(r"най-?горн\w*|главн\w*\s+ниво|top[- ]level|\broot\b", re.IGNORECASE)
_KEY_OTHER = re.compile(r"\b(?:смени|промени|добави|направи|напиши|преименувай|функци\w*|скрипт\w*|всички|всеки|навсякъде|стойност\w*|"
                        r"change|set|add|rename|write|function|script|all|every|everywhere|value)\b", re.IGNORECASE)


class KeyCheck(_ListCheck):
    """„Махни debug от config.json“: ключът го няма, а останалото е същото.

    Жив qwen3:4b, 2027-01-01: смени го на false и отговори „успешно изтрит“, ok:true."""

    warn = KEY_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        request = request or ""
        names = list(dict.fromkeys(_FILE.findall(request)))
        asked = _KEY_ASK.search(request)
        if len(names) != 1 or not names[0].lower().endswith(".json") or not asked or _KEY_OTHER.search(request):
            return
        self._path, self._key = root / names[0], asked["k"]
        text = self._text()
        try:
            data = json.loads(text)
            holders = list(self._holders(data))
            # Един ключ на две места без „най-горното ниво“: не се знае кой.
            holder = data if _KEY_TOP.search(request) else holders[0] if len(holders) == 1 else None
            if not isinstance(holder, dict) or self._key not in holder:
                return
            del holder[self._key]
        except (ValueError, RecursionError):
            return
        self._want = data
        self._expected = self._without_line(text) or json.dumps(data, ensure_ascii=False, indent=2).splitlines()
        self.name = names[0]

    def _holders(self, node: object) -> Iterator[dict[str, object]]:
        if isinstance(node, dict):
            if self._key in node:
                yield node
            for value in node.values():
                yield from self._holders(value)
        elif isinstance(node, list):
            for value in node:
                yield from self._holders(value)

    def _without_line(self, text: str) -> list[str]:
        """Същият файл без един ред, за да остане подредбата му; [] — ключът не е на свой ред."""
        rows = text.splitlines()
        for i, row in enumerate(rows):
            if not row.lstrip().startswith(json.dumps(self._key, ensure_ascii=False)):
                continue
            left = rows[:i] + rows[i + 1:]
            last = left[:i - 1] + [left[i - 1].rstrip().removesuffix(",")] + left[i:] if i else left
            for candidate in (left, last):
                try:
                    if json.loads("\n".join(candidate)) == self._want:
                        return candidate
                except ValueError:
                    continue
        return []

    def hint(self) -> str:
        """Преди хода, само за локален модел; "" — няма такава заявка."""
        return f"\n\n(Махни целия ключ {self._key} от {self.name}, не само стойността му.)" if self.name else ""

    def wrong(self) -> str:
        if not self.name:
            return ""
        try:
            now = json.loads(self._text())
        except (ValueError, RecursionError):
            return f"{self.name} — не е валиден JSON"
        if now == self._want:
            return ""
        still = sum(1 for _ in self._holders(now)) > sum(1 for _ in self._holders(self._want))
        return f"{self.name} — " + (f"ключът {self._key} още е вътре" if still else f"сменено е и друго освен {self._key}")


_SECRET_ASK = re.compile(r"\b(?:парол\w*|ключ\w*|токен\w*|тайн\w*|password|secret|token|key|credentials?)\b", re.IGNORECASE)
_FROM_ENV = re.compile(r"\b(?:среда(?:та)?|environment|env)\b", re.IGNORECASE)
_DEFAULT_OK = re.compile(r"подразбиране|\bdefault\b|\bако\s+(?:я\s+|го\s+)?(?:няма|липсва)|\bfallback\b|\?\s*$", re.IGNORECASE)
_SECRET_VALUE = re.compile(r"""\b\w*(?:pass|pwd|secret|token|key|парол)\w*["']?\s*(?::\s*\w+\s*)?[:=]\s*(["'])(?P<v>[^"'\n]{4,})\1""", re.IGNORECASE)
_VARIABLE = re.compile(r"(?<![\w.])[A-Z][A-Z0-9]*_[A-Z0-9_]+\b")


class SecretCheck(_ListCheck):
    """„Паролата в db.py да се чете от средата“: старата стойност я няма в кода.

    Жив qwen3:4b, 2027-01-01: `os.getenv("DB_PASSWORD", "<същата парола>")` и „задачата
    е изпълнена“ — тайната си остана във файла. Самата стойност не се показва никъде."""

    warn = SECRET_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        request = request or ""
        names = list(dict.fromkeys(_FILE.findall(request)))
        if len(names) != 1 or not _SECRET_ASK.search(request) or not _FROM_ENV.search(request) or _DEFAULT_OK.search(request):
            return
        self._path = root / names[0]
        if self._path.suffix.lower() not in {".py", ".js", ".ts", ".mjs", ".cjs", ".jsx", ".tsx", ".rb", ".php", ".go"}:
            return
        self._values = {m["v"] for m in _SECRET_VALUE.finditer(self._text())}
        self.name = names[0] if self._values else ""
        if self.name:
            self._expected = self._from_variable(self._text(), set(_VARIABLE.findall(request)))

    def _from_variable(self, text: str, asked: set[str]) -> list[str]:
        """Целият файл след промяната; [] — не е ясно коя тайна или коя променлива.

        Само забележката не стигаше: на нея прати още веднъж същия файл (1 от 3)."""
        literals = [f"{q}{v}{q}" for v in self._values for q in "'\"" if f"{q}{v}{q}" in text]
        if self._path.suffix.lower() != ".py" or len(asked) != 1 or len(self._values) != 1 or \
                len(literals) != 1 or text.count(literals[0]) != 1:
            return []
        new = text.replace(literals[0], f'os.environ.get("{asked.pop()}")')
        try:
            body = ast.parse(new).body
        except (SyntaxError, ValueError, RecursionError):
            return []
        lines = new.splitlines()
        if not any(isinstance(n, ast.Import) and any(a.name == "os" and not a.asname for a in n.names) for n in body):
            first = next(n for n in body if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))
                         and not (isinstance(n, ast.ImportFrom) and n.module == "__future__"))
            at = min([first.lineno, *(d.lineno for d in getattr(first, "decorator_list", []))]) - 1
            lines[at:at] = ["import os"] if isinstance(first, (ast.Import, ast.ImportFrom)) else ["import os", ""]
        return lines

    def _seen(self, body: str) -> str:
        # `PASSWORD = os.environ.get(…)` и `app:{PASSWORD}@` не са тайни, само приличат.
        rows = [ln for ln in body.split("\n") if 'os.environ.get("' not in ln]
        return re.sub(r":\{\w+\}@", "@", "\n".join(rows))

    def _ready(self, limit: int = _READY_LINES) -> str:
        return super()._ready(limit) if self._expected else ""

    def hint(self) -> str:
        return (f"\n\n(Старата стойност не остава в {self.name} никъде, и не като стойност по подразбиране.)"
                if self.name else "")

    def wrong(self) -> str:
        text = self._text() if self.name else ""
        if not any(q + v + q in text for v in getattr(self, "_values", ()) for q in ("'", '"', "`")):
            return ""
        return f"{self.name} — старата стойност още е записана в кода; махни я, и като стойност по подразбиране"


# „Махни коментарите от c.py“ и нищо друго: „без“, „и преименувай“ или кой точно — е друга заявка.
_COMMENT_ASK = re.compile(r"^\s*(?:моля\s+|please\s+)?(?:махни|премахни|изтрий|изчисти|remove|delete|strip)\s+(?:(?:all|the|всички)\s+){0,2}"
                          r"(?:коментари(?:те)?|comments)\s+(?:от|в|във|from|in)\s+(?:файла\s+|the\s+file\s+)?[\w./\\-]+\.py\W*$", re.IGNORECASE)
_KEEP_COMMENT = re.compile(r"#!|#.*?coding[:=]")


def _comments(source: str) -> list[tuple[int, int]] | None:
    """(ред, колона) на коментарите; None — не се чете като Python."""
    try:
        return [t.start for t in tokenize.generate_tokens(io.StringIO(source).readline)
                if t.type == tokenize.COMMENT and not (t.start[0] <= 2 and _KEEP_COMMENT.match(t.string))]
    except (tokenize.TokenError, SyntaxError, ValueError):
        return None


class CommentCheck(_ListCheck):
    """„Махни всички коментари от c.py“. Жив qwen3:4b, 2027-01-01: прати два пъти същия
    файл и отговори „няма коментари, затова няма какво да се премахне“, ok:true."""

    warn = COMMENT_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        names = list(dict.fromkeys(_FILE.findall(request or "")))
        if len(names) != 1 or not _COMMENT_ASK.search(request or ""):
            return
        self._path = root / names[0]
        text = self._text()
        found = _comments(text)
        try:
            self._code = ast.dump(ast.parse(text))
        except (SyntaxError, ValueError, RecursionError):
            return
        if not found:
            return
        rows: list[str | None] = [*text.splitlines()]
        for row, column in found:
            left = (rows[row - 1] or "")[:column].rstrip()
            rows[row - 1] = left or None
        self._expected = "\n".join(r for r in rows if r is not None).strip("\n").splitlines()
        self.name = names[0]

    def hint(self) -> str:
        return ""                   # готовият файл идва след READ_FILE

    def wrong(self) -> str:
        if not self.name:
            return ""
        text = self._text()
        left = _comments(text)
        try:
            same = ast.dump(ast.parse(text)) == self._code
        except (SyntaxError, ValueError, RecursionError):
            same = False
        said = f"останаха {len(left)} коментара" if left else "" if same else "сменен е и самият код"
        return f"{self.name} — {said}" if said else ""


_BLANKS = re.compile(r"\bбез\s+празни(?:те)?\s+редове|\b(?:махни|изтрий|премахни)\s+(?:всички(?:те)?\s+)?празни(?:те)?\s+редове|"
                     r"\b(?:remove|delete|drop)\s+(?:all\s+)?(?:the\s+)?(?:empty|blank)\s+lines|\bno\s+(?:empty|blank)\s+lines", re.IGNORECASE)
_SPACES = re.compile(r"\bбез\s+(?:излишни\s+)?интервали(?:\s+(?:отпред|отзад|в\s+(?:началото|края))(?:\s+и\s+(?:отпред|отзад|(?:в\s+)?(?:началото|края)))?)?|"
                     r"\b(?:махни|изтрий|премахни)\s+(?:излишните\s+)?интервалите|\bno\s+spaces|\btrim(?:\s+(?:the\s+)?(?:spaces|lines))?", re.IGNORECASE)
_LOWER = re.compile(r"\b(?:с|със|на)\s+малки\s+букви|\b(?:in\s+|to\s+)?lower\s?case", re.IGNORECASE)
_UPPER = re.compile(r"\b(?:с|със|на)\s+(?:главни|големи)\s+букви|\b(?:in\s+|to\s+)?upper\s?case", re.IGNORECASE)
_FILLER = re.compile(r"\b(?:изчисти|направи|моля|всичко|всички|редове(?:те)?|файла|текста|да|е|са|бъде|бъдат|и|от|във|в|clean|make|up|please|everything|all|"
                     r"the|file|lines?|and|from|in|with|it|be)\b|[\s.,:;!–—-]", re.IGNORECASE)


class TidyCheck(_ListCheck):
    """„Без интервали, без празни редове, с малки букви“ — познато е само ако в заявката няма друго.

    Жив qwen3:4b, 2027-01-01: прати трите имейла, слепени в един ред, и се завъртя в кръг."""

    warn = TIDY_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        names = list(dict.fromkeys(_FILE.findall(request or "")))
        if len(names) != 1:
            return
        left = request.replace(names[0], " ")
        asked = [bool(p.search(left)) for p in (_BLANKS, _SPACES, _LOWER, _UPPER)]
        for p in (_BLANKS, _SPACES, _LOWER, _UPPER, _FILLER):
            left = p.sub(" ", left)
        self._path = root / names[0]
        if left.strip() or not any(asked) or all(asked[2:]) or self._path.suffix.lower() not in {".txt", ".list", ".lst", ".log"}:
            return
        rows = was = self._text().splitlines()
        if asked[1]:
            rows = [ln.strip() for ln in rows]
            if any(re.search(r"\s", ln) for ln in rows):
                return                  # „Ана Мария“: отпред и отзад ли, или всички
        if asked[0]:
            rows = [ln for ln in rows if ln.strip()]
        rows = [ln.lower() if asked[2] else ln.upper() if asked[3] else ln for ln in rows]
        if rows != was and any(rows):
            self._expected, self.name = rows, names[0]

    def hint(self) -> str:
        return ""                       # готовият файл идва след READ_FILE

    def wrong(self) -> str:
        if not self.name or "\n".join(self._text().splitlines()).strip("\n") == "\n".join(self._expected).strip("\n"):
            return ""
        return f"{self.name} — не е какъвто се иска (трябва да са {len(self._expected)} реда)"


_PATH = r"[A-Za-zА-Яа-я0-9_][\w./\\-]*"
_MOVE_ASK = re.compile(
    rf"\b(?:премести|move)\s+(?:файла\s+|the\s+file\s+)?(?P<f>{_PATH}\.\w{{1,8}})\s+(?:във|в|into|to|in)\s+"
    rf"(?:(?P<k>(?:нова(?:та)?\s+)?папка(?:та)?\s+|(?:the\s+|a\s+)?(?:new\s+)?(?:folder|directory)\s+)|the\s+)?(?P<d>{_PATH})(?P<k2>\s+(?:folder|directory))?",
    re.IGNORECASE)

_RENAME_ASK = re.compile(rf"\b(?:преименувай|прекръсти|rename)\s+(?:файла\s+|the\s+file\s+)?(?P<f>{_PATH}\.\w{{1,8}})\s+(?:на|to)\s+"
                         rf"(?P<d>{_PATH}\.\w{{1,8}})\b", re.IGNORECASE)


class FileMoveCheck(_ListCheck):
    """„Премести report.txt в папка data“. Жив qwen3:4b, 2027-01-01: записа копие, а старият
    файл остана; main.py редактира, без да го е прочел, четири пъти — до края на времето."""

    warn = MOVED_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        renamed = _RENAME_ASK.search(request or "")
        m = renamed or _MOVE_ASK.search(request or "")
        if not m or not (root / m["f"]).is_file():
            return
        to = m["d"].rstrip(".").replace("\\", "/")
        if renamed:
            target = Path(to) if "/" in to else Path(m["f"].replace("\\", "/")).parent / to
        else:
            folder = m["k"] or m["k2"] or to.endswith("/") or (root / to).is_dir()
            if not folder and not to.endswith(Path(m["f"]).suffix):
                return                      # „премести report.txt в началото“
            target = Path(to) / Path(m["f"]).name if folder else Path(to)
        self._old, self._new, self._root = m["f"], target.as_posix(), root
        if not (root / target).exists():
            self.name = m["f"]

    def _ready(self, limit: int = _READY_LINES) -> str:
        return ""

    def hint(self) -> str:
        if not self.name:
            return ""
        from genesis_agent.rename_check import _places
        folder = Path(self._new).parent.as_posix()
        if os.name == "nt":
            make, move = f"mkdir {folder}", f"move {self._old} {self._new}".replace("/", "\\")
        else:
            make, move = f"mkdir -p {folder}", f"mv {self._old} {self._new}"
        command = move if (self._root / folder).is_dir() else f"{make} && {move}"
        used = {f: lines for f, lines in _places(Path(self._old).name, self._root).items() if f != self._old}
        used |= {f: [*used.get(f, []), *lines] for f, lines in self._importers().items()}
        where = "; ".join(f"{f} — {', '.join(lines[:3])}" for f, lines in list(used.items())[:5])
        return (f"\n\n(Файлът се мести с [RUN_CMD: {command}], не се преписва."
                + (f" {self._old} се споменава в: {where}. Прочети ги и смени пътя там." if where else "") + ")")

    def _importers(self) -> dict[str, list[str]]:
        """Къде модулът се внася по старото си име („from helpers import hi“)."""
        from genesis_agent.rename_check import _places
        was, now = Path(self._old), Path(self._new)
        if was.suffix != ".py" or was.stem == now.stem or not was.stem.isidentifier():
            return {}
        line = re.compile(rf"ред \d+: (?:from\s+[\w.]*\b{was.stem}\s+import\b|import\s+.*\b{was.stem}\b)")
        found = {f: [ln for ln in lines if line.match(ln)] for f, lines in _places(was.stem, self._root).items() if f.endswith(".py")}
        return {f: lines for f, lines in found.items() if lines}

    def wrong(self) -> str:
        if not self.name:
            return ""
        old, new = (self._root / self._old).exists(), (self._root / self._new).exists()
        if old and new:
            return f"{self._old} още е и на старото място, освен в {self._new}"
        if not old and not new:
            return f"{self._new} го няма, а старият {self._old} е махнат"
        if new and (left := self._importers()):
            return "старото име още се внася: " + "; ".join(f"{f} — {lines[0]}" for f, lines in list(left.items())[:5])
        return ""


_IMPORT_ASK = re.compile(r"\b(?:махни|изтрий|премахни|изчисти|remove|delete|drop|clean\s+up)\s+(?:всички(?:те)?\s+|all\s+)?(?:the\s+)?"
                         r"(?:неизползвани(?:те)?|излишни(?:те)?|ненужни(?:те)?|unused|unneeded)\s+(?:import|импорт|внос)", re.IGNORECASE)


def _unused_imports(source: str) -> tuple[list[str], str]:
    """(неизползвани имена, файлът без тях). Само вносове най-отгоре; при съмнение името е нужно."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return [], source
    used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    # Имена в низове: __all__, анотации в кавички, getattr.
    used |= {w for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) for w in re.findall(r"\w+", n.value)}
    rows: list[str | None] = [*source.splitlines()]
    names: list[str] = []
    for n in tree.body:
        if not isinstance(n, (ast.Import, ast.ImportFrom)) or getattr(n, "module", "") == "__future__":
            continue
        first, last = n.lineno - 1, n.end_lineno or n.lineno
        text = "\n".join(r or "" for r in rows[first:last])
        keep = [a for a in n.names if a.name == "*" or (a.asname or a.name.split(".")[0]) in used]
        if len(keep) == len(n.names) or "noqa" in text or ";" in text:
            continue
        names += [a.asname or a.name for a in n.names if a not in keep]
        rows[first:last] = [None] * (last - first)
        if keep:
            n.names = keep
            rows[first] = ast.unparse(n)
    return names, "\n".join(r for r in rows if r is not None).strip("\n")


class ImportCheck(_ListCheck):
    """„Махни неизползваните import-и от t.py“. Жив qwen3:4b, 2027-01-01: махна sys, остави os и
    каза „премахнати са“. Готовият файл е от сегашния текст, не от началния — другите промени остават."""

    warn = IMPORT_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        names = list(dict.fromkeys(_FILE.findall(request or "")))
        if len(names) != 1 or not _IMPORT_ASK.search(request or "") or not names[0].endswith(".py") or names[0].endswith("__init__.py"):
            return
        self._path = root / names[0]
        self._first = set(_unused_imports(self._text())[0])
        if self._first:
            self.name = names[0]

    def hint(self) -> str:
        return ""                   # готовият файл идва след READ_FILE

    def wrong(self) -> str:
        if not self.name:
            return ""
        left, ready = _unused_imports(self._text())
        self._expected = ready.splitlines()
        left = [n for n in left if n in self._first]
        return f"{self.name} — още се внасят, без да се ползват: {', '.join(left)}" if left else ""


_TITLE = r"(?:[„\"“'«`](?P<{0}q>[^„“”\"'»`\n]{{1,60}})[“”\"'»`]|(?P<{0}>\w+))"
_SECTION_ASK = re.compile(
    r"\b(?:раздел(?:а|ът)?|секция(?:та)?|section)\s+(?:called\s+|named\s+|на\s+име\s+)?" + _TITLE.format("a") + r"(?:\s+(?:в|in)\s+[\w./-]+)?\s+"
    r"(?P<where>след|преди|after|before)\s+(?:раздел(?:а)?\s+|секция(?:та)?\s+|the\s+)?" + _TITLE.format("b"), re.IGNORECASE)


class SectionCheck(_ListCheck):
    """„Добави раздел „Употреба“ след „Инсталация““. Жив qwen3:4b, 2027-01-01: сложи го най-накрая,
    след „Лиценз“, и каза „успешно добавен“. Написаното от модела не се пипа — само мястото му."""

    warn = SECTION_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        names = list(dict.fromkeys(f for f in _FILE.findall(request or "") if f.lower().endswith((".md", ".markdown"))))
        m = _SECTION_ASK.search(request or "")
        if len(names) != 1 or not m:
            return
        self._path = root / names[0]
        self._title, self._near = (m["aq"] or m["a"]).strip(), (m["bq"] or m["b"]).strip()
        self._after = m["where"].lower() in ("след", "after")
        heads = self._heads(self._text().splitlines())
        if sum(t == self._near.casefold() for _, _, t in heads) == 1 and not any(t == self._title.casefold() for _, _, t in heads):
            self.name = names[0]

    @staticmethod
    def _heads(rows: list[str]) -> list[tuple[int, int, str]]:
        """(ред, ниво, заглавие); `# коментар` в ``` не е заглавие."""
        found, fenced = [], False
        for i, row in enumerate(rows):
            if row.lstrip().startswith(("```", "~~~")):
                fenced = not fenced
            elif not fenced and (m := re.match(r"(#{1,6})\s+(.+?)\s*#*\s*$", row)):
                found.append((i, len(m[1]), m[2].strip().casefold()))
        return found

    def hint(self) -> str:
        return ""

    def wrong(self) -> str:
        if not self.name:
            return ""
        rows = self._text().splitlines()
        heads = self._heads(rows)
        mine = [h for h in heads if h[2] == self._title.casefold()]
        near = [h for h in heads if h[2] == self._near.casefold()]
        if len(mine) != 1 or len(near) != 1:
            return ""

        def end(head: tuple[int, int, str]) -> int:
            return next((i for i, level, _ in heads if i > head[0] and level <= head[1]), len(rows))
        a, b = mine[0][0], end(mine[0])
        if near[0][0] in range(a, b) or a in range(near[0][0], end(near[0])):
            return ""                       # единият е вътре в другия: подраздел
        if (end(near[0]) == a) if self._after else (b == near[0][0]):
            return ""
        block = "\n".join(rows[a:b]).strip("\n").splitlines()
        at = end(near[0]) if self._after else near[0][0]
        rest = [*rows[:at], "\0", *rows[at:]]
        shift = 1 if at <= a else 0
        del rest[a + shift:b + shift]
        place = rest.index("\0")
        top, low = ("\n".join(part).strip("\n") for part in (rest[:place], rest[place + 1:]))
        self._expected = "\n\n".join(p for p in (top, "\n".join(block), low) if p).splitlines()
        return f"{self.name} — „{self._title}“ не е {'след' if self._after else 'преди'} „{self._near}“"


_KEEP_IN = re.compile(r"(?:само|единствено|only)\s+(?:във|в|in)\s+(?P<f>[\w./-]*\w\.py)\b(?!\s*(?:и|and|,?\s*or|или)\s+[\w./-]+\.py)", re.IGNORECASE)
_BRINGS = re.compile(r"\b(?:внас\w*|внес\w*|импорт\w*|import\w*)\b", re.IGNORECASE)


class SharedCheck(_ListCheck):
    """„tax я има и в a.py, и в b.py. Остави я само в a.py, а b.py да я внася“.

    Жив qwen3:4b, 2027-01-01: преписа bill и в a.py, а b.py оправи на петия опит (124 s).
    Само когато двете функции са еднакви: при разлика кое е вярното решава човекът."""

    warn = SHARED_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        names = list(dict.fromkeys(f for f in _FILE.findall(request or "") if f.endswith(".py")))
        kept = _KEEP_IN.search(request or "")
        if len(names) != 2 or not kept or kept["f"] not in names or not _BRINGS.search(request):
            return
        other = next(n for n in names if n != kept["f"])
        home = Path(kept["f"])
        if home.parent != Path(other).parent or not home.stem.isidentifier():
            return
        self._path = root / home
        source, self._path = self._text(), root / other
        mine, theirs = self._made(source), self._made(self._text())
        said = set(re.findall(r"[A-Za-z_]\w*", request))
        both = [n for n in mine if n in theirs and n in said]
        back = re.search(rf"^\s*(?:from|import)\s+{re.escape(Path(other).stem)}\b", source, re.MULTILINE)   # кръгов внос
        if len(both) == 1 and not back and ast.dump(mine[both[0]]) == ast.dump(theirs[both[0]]):
            self._def, self._home, self.name = both[0], home.stem, other

    @staticmethod
    def _made(source: str) -> dict[str, ast.stmt]:
        try:
            return {n.name: n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)}
        except (SyntaxError, ValueError, RecursionError):
            return {}

    def hint(self) -> str:
        return ""

    def wrong(self) -> str:
        if not self.name:
            return ""
        text = self._text()
        node = self._made(text).get(self._def)
        if node is None:
            return ""                       # махната е; липсващият внос го казва ruff
        rows = text.splitlines()
        first = min([node.lineno, *(d.lineno for d in getattr(node, "decorator_list", []))]) - 1
        while first and rows[first - 1].startswith("#"):
            first -= 1
        last = node.end_lineno or node.lineno
        while last < len(rows) and not rows[last].strip():
            last += 1
        line = f"from {self._home} import {self._def}"
        body = ast.parse(text).body
        brought = [n.end_lineno or n.lineno for n in body if isinstance(n, ast.Import | ast.ImportFrom)]
        doc = body[0].end_lineno or 0 if isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) else 0
        at = max([n for n in brought if n <= first], default=doc)
        rest = [*rows[at:first], *rows[last:]]
        gap = ["", ""] if not brought and rest and not rest[0].startswith(("import ", "from ")) and rest[0].strip() else []
        self._expected = "\n".join([*rows[:at], *([] if line in rows else [line]), *gap, *rest]).strip("\n").splitlines()
        return f"{self.name} — {self._def} още е дефинирана и тук, вместо `{line}`"


_WORDS = {"един": 1, "една": 1, "два": 2, "две": 2, "три": 3, "четири": 4, "пет": 5, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
# Цялата молба: познава се само ако няма нищо друго в нея („с ERROR“, „и сортирай“).
_ROWS_ASK = re.compile(
    r"\s*(?:моля\s+|please\s+)?(?:(?P<keep>остави\s+само|запази\s+само|keep\s+only)|(?:изтрий|махни|премахни|delete|remove|drop))\s+(?:the\s+)?"
    r"(?:(?P<first>първ(?:ия|ите)|first)|(?:последн(?:ия|ите)|last))\s+(?:(?P<n>\d{1,6}|" + "|".join(_WORDS) + r")\s+)?(?:ред(?:а|ове|овете)?|lines?|rows?)\s+"
    r"(?:от|в|на|във|of|in|from)\s+(?:файла\s+|the\s+file\s+)?(?P<f>[\w./-]+\.(?:txt|log|list|lst))\s*[.!]?\s*", re.IGNORECASE)


class RowsCheck(_ListCheck):
    """„Остави само последните 2 реда в log.txt“. Жив qwen3:4b, 2027-01-02: „последните 2 реда са: e“,
    файлът — същият, ok:true. Таблиците не влизат: първият им ред е заглавие и не е ясно брои ли се."""

    warn = ROWS_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        m = _ROWS_ASK.fullmatch(request or "")
        if not m:
            return
        self._path = root / m["f"]
        self._was = self._text()
        rows = self._was.splitlines()
        count = 1 if not m["n"] else _WORDS.get(m["n"].lower()) or int(m["n"])
        if not 0 < count < len(rows) or any(not r.strip() for r in rows):
            return
        if m["keep"]:
            self._expected = rows[:count] if m["first"] else rows[-count:]
        else:
            self._expected = rows[count:] if m["first"] else rows[:-count]
        self.name = m["f"]

    def hint(self) -> str:
        return ""

    def wrong(self) -> str:
        if not self.name or self._text().splitlines() == self._expected:
            return ""
        return f"{self.name} — трябва да останат точно {len(self._expected)} реда: " + " | ".join(ln[:60] for ln in self._expected[:3]) \
            + (" | …" if len(self._expected) > 3 else "")


_PACKAGE = {"cv2": "opencv-python", "PIL": "Pillow", "yaml": "PyYAML", "bs4": "beautifulsoup4", "sklearn": "scikit-learn",
            "dotenv": "python-dotenv", "dateutil": "python-dateutil", "serial": "pyserial", "jwt": "PyJWT", "docx": "python-docx",
            "psycopg2": "psycopg2-binary", "MySQLdb": "mysqlclient", "OpenSSL": "pyOpenSSL", "fitz": "PyMuPDF", "telegram": "python-telegram-bot"}
_MISSING_ASK = re.compile(r"\b(?:липсва\w*|допълни|missing)\b", re.IGNORECASE)
_ADD_ASK = re.compile(r"\b(?:добави|допълни|впиши|add|fill\s+in)\b", re.IGNORECASE)


class PackagesCheck(_ListCheck):
    """„В requirements.txt липсва ли нещо, което app.py ползва? Добави го“. Жив qwen3:4b, 2027-01-02:
    „няма нужда от добавяне“, а app.py внася flask. Внос в try не се брои: той е по желание."""

    warn = PACKAGES_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        self._missing: list[tuple[str, str]] = []
        if "requirements.txt" not in (request or "") or not _MISSING_ASK.search(request):
            return
        self._path, self._add = root / "requirements.txt", bool(_ADD_ASK.search(request))
        # `-r base.txt` и `git+https://…`: какво има там, оттук не се вижда.
        if not self._path.is_file() or re.search(r"^\s*(?:-|git\+|https?:)", self._text(), re.MULTILINE):
            return
        said = [f for f in _FILE.findall(request) if f.endswith(".py") and (root / f).is_file()]
        for file in said or sorted(p.relative_to(root).as_posix() for p in root.glob("*.py"))[:200]:
            for module in self._outside(root / file, root):
                package = _PACKAGE.get(module, module)
                if package not in [p for p, _ in self._missing]:
                    self._missing.append((package, file))
        self._missing = [(p, f) for p, f in self._missing if self._key(p) not in self._listed()]
        if self._missing:
            self.name = "requirements.txt"

    @staticmethod
    def _key(package: str) -> str:
        return re.sub(r"[-_.]+", "-", package).lower().removesuffix("-binary")

    def _listed(self) -> set[str]:
        return {self._key(m[0]) for ln in self._text().splitlines() if (m := re.match(r"[A-Za-z0-9][\w.-]*", ln.strip()))}

    @staticmethod
    def _outside(path: Path, root: Path) -> list[str]:
        from genesis_agent import sandbox
        try:
            if sandbox.file_secret_reason(path) or path.stat().st_size > _MAX_BYTES:
                return []
            body = ast.parse(path.read_text(encoding="utf-8")).body
        except (OSError, SyntaxError, ValueError, RecursionError):
            return []
        names: list[str] = []
        for n in body:
            if isinstance(n, ast.Import):
                names += [a.name for a in n.names]
            elif isinstance(n, ast.ImportFrom) and n.module and not n.level:
                names.append(n.module)
        tops = dict.fromkeys(n.split(".")[0] for n in names)
        return [t for t in tops if t not in sys.stdlib_module_names and not (root / f"{t}.py").exists() and not (root / t).is_dir()
                and not (path.parent / f"{t}.py").exists() and not (root / "src" / t).exists()]

    def hint(self) -> str:
        return ("\n\n(В requirements.txt липсват: " + ", ".join(f"{p} (внася го {f})" for p, f in self._missing[:20]) + ".)") if self.name else ""

    def wrong(self) -> str:
        if not self.name or not self._add:
            return ""
        left = [p for p, _ in self._missing if self._key(p) not in self._listed()]
        self._expected = [*self._text().rstrip("\n").splitlines(), *left]
        return f"{self.name} — липсват {', '.join(left)}" if left else ""


_ADDS = re.compile(r"\s*(?:моля\s+|please\s+)?(?:добави|допиши|впиши|add|append)\b", re.IGNORECASE)
# Тук старите редове се сменят по поръчка: колона, знак пред всеки ред, сбор, втора молба.
_ADD_CHANGES = re.compile(r"\b(?:колон\w*|column\w*|всек\w+|each|every|пред|отпред|числото|стойност\w*|броя?ч\w*|counter|number\s+in|value\w*|"
                          r"махни|изтрий|премахни|смени|замени|промени|подреди|сортирай|премести|презапиши|обедини|без|"
                          r"remove|delete|replace|change|sort|reorder|move|overwrite|merge|without)\b", re.IGNORECASE)


class AddCheck(_ListCheck):
    """„Добави към n.txt числата от 4 до 20“. Жив qwen3:4b, 2027-01-02: WRITE_FILE само с новите,
    1, 2 и 3 изчезнаха, а отговорът — „всички останали редове са запазени“, ok:true."""

    warn = ADD_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        names = list(dict.fromkeys(_FILE.findall(request or "")))
        # „Допиши в README.md как се пуска app.py“: другият файл е само темата.
        into = re.match(rf"{_ADDS.pattern}\s+(?:в|във|към|to|in|into)\s+[`'\"„“]?({_FILE.pattern})", request or "", re.IGNORECASE)
        if into and into[1].lower().endswith(".md"):
            names = [into[1]]
        if len(names) != 1 or not _ADDS.match(request) or _ADD_CHANGES.search(request):
            return
        self._path = root / names[0]
        self._was = self._text().splitlines()
        self._prose = self._path.suffix.lower() == ".md"
        if self._path.suffix.lower() in _TYPES and any(ln.strip() for ln in self._was):
            self.name = names[0]

    def hint(self) -> str:
        return ""

    def _ready(self, limit: int = _READY_LINES) -> str:
        return super()._ready(limit) if self._expected else ""

    def wrong(self) -> str:
        self._expected = []
        now = self._text().splitlines() if self.name else []
        if not any(ln.strip() for ln in now):
            return ""
        kept = [ln.rstrip() for ln in now]
        gone = [ln for ln in self._was if ln.strip() and ln.rstrip() not in kept]
        if not gone:
            return ""
        if len(gone) == sum(bool(ln.strip()) for ln in self._was):
            self._expected = [*self._was, *now]         # само новите са записани: мястото на старите е ясно
        elif self._prose:
            self._expected = self._both(now)
        if self._prose and not self._expected:
            return ""                                   # преработен ред: текстът може да е подобрен нарочно
        return f"{self.name} — при добавянето изчезнаха: " + " | ".join(ln.strip()[:60] for ln in gone[:8]) + (" | …" if len(gone) > 8 else "")


    def _both(self, now: list[str]) -> list[str]:
        """Старите редове по местата им и новите след тях; [] — някой стар е само преработен.

        Жив qwen3:4b, 2027-01-02, „Допиши в README.md как се пуска app.py“: целият файл наново, с
        новия текст на мястото на описанието („Смята.“), и „съдържанието е актуализирано“."""
        out: list[str] = []
        for op, a, b, c, d in difflib.SequenceMatcher(None, [ln.rstrip() for ln in self._was], [ln.rstrip() for ln in now], autojunk=False).get_opcodes():
            old, new = self._was[a:b], now[c:d]
            if op == "replace" and any(difflib.SequenceMatcher(None, x, y).ratio() > 0.6 for x in old if x.strip() for y in new):
                return []
            out += old if op == "equal" else [*old, *([""] if op == "replace" and old and old[-1].strip() and new[0].strip() else []), *new]
        return out


_MUTATES_ASK = re.compile(r"\b(?:разбърква|променя|пипа|сменя|разваля|пренарежда|mutates|modifies|changes|alters)\s+(?:и\s+)?(?:(?:the|its)\s+)?"
                          r"(?:подаден\w*|входн\w*|оригинал\w*|input|original|passed|argument)\b[^.\n]*[.;!]\s*\S", re.IGNORECASE)
_IN_PLACE = {"sort", "reverse", "append", "extend", "insert", "pop", "remove", "clear", "update", "add", "discard", "popitem", "setdefault"}


class MutatesCheck(_ListCheck):
    """„median греши при четен брой и разбърква подадения списък“. Жив qwen3:4b, 2027-01-02:
    поправи първото, остави `xs.sort()` и каза „успешно поправена“ — пробата не го показва."""

    warn = MUTATES_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        names = list(dict.fromkeys(f for f in _FILE.findall(request or "") if f.endswith(".py")))
        if len(names) != 1 or not _MUTATES_ASK.search(request):
            return
        self._path, self._said = root / names[0], set(re.findall(r"[A-Za-z_]\w*", request))
        if self._found():
            self.name = names[0]

    def _found(self) -> str:
        try:
            body = ast.parse(self._text()).body
        except (SyntaxError, ValueError, RecursionError):
            return ""
        for f in body:
            if not isinstance(f, ast.FunctionDef | ast.AsyncFunctionDef) or f.name not in self._said:
                continue
            params = {a.arg for a in [*f.args.posonlyargs, *f.args.args, *f.args.kwonlyargs]}
            own = {t.id: n.lineno for n in ast.walk(f) if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name)}
            for n in ast.walk(f):
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name) \
                        and n.func.attr in _IN_PLACE and (name := n.func.value.id) in params and own.get(name, n.lineno + 1) > n.lineno:
                    instead = f"на негово място: {name} = sorted({name})" if n.func.attr == "sort" and not n.args and not n.keywords \
                        else f"първи ред във функцията: {name} = list({name})"
                    return f"{ast.unparse(n)} (ред {n.lineno}) променя подадения {name}; {instead}"
        return ""

    def _ready(self, limit: int = _READY_LINES) -> str:
        return ""

    def hint(self) -> str:
        return f"\n\n({self._found()}. Другото от заявката също се поправя.)" if self.name else ""

    def wrong(self) -> str:
        return f"{self.name} — {found}" if self.name and (found := self._found()) else ""


_CLASS_ASK = re.compile(r"\b(?:клас(?:а|ът)?|class)\s+[`'\"„“.]?(?P<c>[A-Za-z][\w-]*)", re.IGNORECASE)
_NO_CLASS = re.compile(r"\b(?:махни|изтрий|премахни|обясни|защо|какво|как|remove|delete|explain|why|what|how)\b", re.IGNORECASE)


class ClassCheck(_ListCheck):
    """„Направи връзката „Начало“ в index.html удебелена чрез клас active в s.css“. Жив qwen3:4b,
    2027-01-02: само правилото в CSS, а „класът може да се приложи при нужда“ — на страницата нищо."""

    warn = CLASS_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        pages = list(dict.fromkeys(f for f in _FILE.findall(request or "") if f.lower().endswith((".html", ".htm"))))
        asked = _CLASS_ASK.search(request or "")
        words = re.findall(r"[„\"“«]([^„“”\"»\n]{1,80})[“”\"»]", request or "")
        if len(pages) != 1 or not asked or len(words) != 1 or _NO_CLASS.search(request):
            return
        self._path, self._class = root / pages[0], asked["c"]
        self._tag = re.compile(rf"<(?P<t>[a-z][a-z0-9]*)(?P<a>[^<>]*)>\s*{re.escape(words[0].strip())}\s*</(?P=t)>", re.IGNORECASE)
        styles = list(dict.fromkeys(f for f in _FILE.findall(request) if f.lower().endswith((".css", ".scss", ".less"))))
        self._css = styles[0] if len(styles) == 1 else ""
        if self._made():
            self.name = pages[0]

    def _no_rule(self) -> bool:
        """Елементът има класа, но в CSS файла от заявката няма ред за него (същата проба, втори опит)."""
        try:
            return bool(self._css) and not re.search(rf"\.{re.escape(self._class)}(?![\w-])", (self._path.parent / self._css).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False

    def _made(self) -> tuple[str, str] | None:
        """(елементът сега, както трябва) — само ако е един и още няма класа."""
        found = list(self._tag.finditer(self._text()))
        if len(found) != 1:
            return None
        was, attrs = found[0][0], found[0]["a"]
        has = re.search(r"\bclass\s*=\s*([\"'])(.*?)\1", attrs)
        if has and self._class in has[2].split():
            return None
        now = attrs[:has.start(2)] + f"{has[2]} {self._class}".strip() + attrs[has.end(2):] if has else f'{attrs.rstrip()} class="{self._class}"'
        return was, was.replace(attrs + ">", now + ">", 1) if attrs else was.replace(">", now + ">", 1)

    def _ready(self, limit: int = _READY_LINES) -> str:
        made = self._made() if self.name else None
        return f"Прати точно това:\n[EDIT_FILE: {self.name}]\n{made[0]}\n---GENESIS-REPLACE-WITH---\n{made[1]}\n[END_EDIT]" if made else ""

    def after(self, results: list[str]) -> str:
        return ""                           # готовият елемент е още в заявката

    def hint(self) -> str:
        made = self._made() if self.name else None
        rule = f" А в {self._css} се добавя правило .{self._class} {{ … }}." if made and self._no_rule() else ""
        return f"\n\n(Класът {self._class} се слага и на самия елемент в {self.name}: {made[1]}{rule})" if made else ""

    def wrong(self) -> str:
        if not self.name:
            return ""
        if self._made():
            return f"{self.name} — никой елемент не носи клас {self._class}, правилото в CSS само по себе си не сменя нищо"
        return f"{self._css} — още няма правило .{self._class} {{ … }}, класът на елемента сам не сменя нищо" if self._no_rule() else ""


_MOVE_DEF = re.compile(
    r"\b(?:премести|изнеси|извади|move|extract)\s+(?:the\s+)?(?:(?:функция|клас|function|class)(?:та|а|ът)?\s+)?[`'\"„“]?(?P<n>[A-Za-z_]\w*)(?:\(\))?[`'\"“”]?\s+"
    r"(?:от|из|from|out\s+of)\s+(?P<f>[\w./-]*\w\.py)\s+(?:във|в|into|to|in)\s+(?:(?:a|the)\s+)?(?:нов(?:ия)?\s+|new\s+)?(?:файла?\s+|file\s+)?(?P<d>[\w./-]*\w\.py)\b", re.IGNORECASE)


class MoveDefCheck(_ListCheck):
    """„Премести класа Order от models.py в нов файл orders.py и оправи вноса в app.py“.

    Жив qwen3:4b, 2027-01-02: Order остана и на старото място, а User го преписа в новия файл,
    за да тръгне сменения внос. Всяка поправка е върху текущия вид на файла."""

    warn = MOVE_DEF_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        m = _MOVE_DEF.search(request or "")
        if not m or not (root / m["f"]).is_file() or m["f"] == m["d"] or Path(m["f"]).parent != Path(m["d"]).parent \
                or not Path(m["f"]).stem.isidentifier() or not Path(m["d"]).stem.isidentifier():
            return
        self._def, self._old, self._new, self._root = m["n"], m["f"], m["d"], root
        self._a, self._b = Path(m["f"]).stem, Path(m["d"]).stem
        source = self._file(self._old)
        made = SharedCheck._made(source)
        if self._def not in made or self._def in SharedCheck._made(self._file(self._new)):
            return
        rows = source.splitlines()
        first, last = self._span(made[self._def], rows)
        self._code = "\n".join(rows[first:last]).rstrip()
        self._rest = {n: ast.dump(d) for n, d in made.items() if n != self._def}
        # Каквото ползва: вносовете отиват с него, останалото се внася от стария файл.
        used = {n.id for n in ast.walk(made[self._def]) if isinstance(n, ast.Name)}
        self._brings: list[str] = []
        mine: list[str] = []
        for n in ast.parse(source).body:
            if isinstance(n, ast.Import | ast.ImportFrom):
                if any((a.asname or a.name).split(".")[0] in used for a in n.names):
                    self._brings.append("\n".join(rows[n.lineno - 1:n.end_lineno]))
                continue
            named = [n.name] if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) else \
                [t.id for t in ast.walk(n) if isinstance(t, ast.Name) and isinstance(t.ctx, ast.Store)]
            mine += [x for x in named if x in used and x != self._def]
        left = self._without(source)
        self._still = bool(re.search(rf"\b{re.escape(self._def)}\b", left))
        self._users = self._importers()
        if self._users is None or mine and self._still:
            return                          # кръгов внос, `import models`, `*`, внос на няколко реда
        if mine:
            self._brings.append(f"from {self._a} import {', '.join(dict.fromkeys(mine))}")
        self.name, self._from = self._old, self._new

    def _file(self, name: str) -> str:
        self._path = self._root / name
        return self._text()

    @staticmethod
    def _span(node: ast.stmt, rows: list[str]) -> tuple[int, int]:
        """Редовете му с декораторите, коментара отгоре и празните след него."""
        first = min([node.lineno, *(d.lineno for d in getattr(node, "decorator_list", []))]) - 1
        while first and rows[first - 1].startswith("#"):
            first -= 1
        last = node.end_lineno or node.lineno
        while last < len(rows) and not rows[last].strip():
            last += 1
        return first, last

    def _importers(self) -> list[str] | None:
        """Кои файлове го внасят от стария; None — по начин, който не се пренаписва на сляпо."""
        found = []
        for file in sorted((self._root / self._old).parent.glob("*.py"))[:200]:
            name = file.relative_to(self._root).as_posix()
            text = self._file(name) if name not in (self._old, self._new) else ""
            if not re.search(rf"\b{re.escape(self._a)}\b", text) or not re.search(rf"\b{re.escape(self._def)}\b|\*", text):
                continue
            try:
                body = list(ast.walk(ast.parse(text)))
            except (SyntaxError, ValueError, RecursionError):
                return None
            for n in body:
                if isinstance(n, ast.Import) and any(a.name == self._a for a in n.names):
                    return None
                if isinstance(n, ast.ImportFrom) and n.module == self._a and any(a.name in (self._def, "*") for a in n.names):
                    if n.end_lineno != n.lineno or n.col_offset or n.level or any(a.name == "*" or a.asname for a in n.names):
                        return None
                    found.append(name)
        return list(dict.fromkeys(found))

    def _without(self, text: str) -> str:
        node = SharedCheck._made(text).get(self._def)
        if node is None:
            return text
        rows = text.splitlines()
        first, last = self._span(node, rows)
        left = "\n".join([*rows[:first], *rows[last:]]).strip("\n") + "\n"
        gone = set(_unused_imports(left)[0]) - set(_unused_imports(text)[0])
        return _unused_imports(left)[1].strip("\n") + "\n" if gone and not _unused_imports(text)[0] else left

    def _old_now(self, text: str) -> str:
        left = self._without(text)
        line = f"from {self._b} import {self._def}"
        if left == text or not self._still or line in left:
            return left
        body = ast.parse(left).body
        brought = [n.end_lineno or n.lineno for n in body if isinstance(n, ast.Import | ast.ImportFrom)]
        doc = body[0].end_lineno or 0 if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) else 0
        rows = left.splitlines()
        at = max(brought, default=doc)
        return "\n".join([*rows[:at], *([""] if doc and not brought else []), line, *([] if brought else ["", ""]),
                          *("\n".join(rows[at:]).lstrip("\n") if not brought else "\n".join(rows[at:])).split("\n")]).strip("\n") + "\n"

    def _new_now(self, text: str) -> str:
        made = SharedCheck._made(text)
        rows = text.splitlines()
        # Преписаното от стария файл се маха: два класа User са два различни класа.
        extra = [n for name, n in made.items() if self._rest.get(name) == ast.dump(n)]
        for n in sorted(extra, key=lambda n: -n.lineno):
            first, last = self._span(n, rows)
            del rows[first:last]
        left = "\n".join(rows).strip("\n")
        if self._def not in made:
            left = f"{left}\n\n\n{self._code}".strip("\n")
        missing = [b for b in self._brings if b not in left]
        if missing:
            old = re.match(r"(?:(?:import|from)\s[^\n]*\n)*", left + "\n")
            top = old[0] if old else ""
            rest = left[len(top):].lstrip("\n")
            left = top + "\n".join(missing) + "\n\n\n" + rest
        return left + "\n" if extra or missing or self._def not in made else text

    def _user_now(self, text: str) -> str:
        try:
            body = ast.parse(text).body
        except (SyntaxError, ValueError, RecursionError):
            return text
        rows = text.splitlines()
        lines = [n for n in body if isinstance(n, ast.ImportFrom) and n.module in (self._a, self._b) and n.end_lineno == n.lineno
                 and not n.level and not any(a.asname or a.name == "*" for a in n.names)]
        bad = [n for n in lines if any((a.name == self._def) != (n.module == self._b) and (a.name == self._def or a.name in self._rest) for a in n.names)]
        if not bad:
            return text
        said = [a.name for n in lines for a in n.names]
        here = [x for x in dict.fromkeys(said) if x != self._def and x in self._rest]
        other = {n: [a.name for a in n.names if a.name != self._def and a.name not in self._rest] for n in lines}
        new = [*([f"from {self._a} import {', '.join(here)}"] if here else [])]
        new += [f"from {n.module} import {', '.join(names)}" for n, names in other.items() if names]
        new += [f"from {self._b} import {self._def}"] if self._def in said else []
        for n in reversed(lines):
            rows[n.lineno - 1:n.lineno] = new if n is lines[0] else []
        return "\n".join(rows) + ("\n" if text.endswith("\n") else "")

    def _plan_now(self) -> dict[str, tuple[str, str]]:
        """Файл → (сега, както трябва), само където е различно."""
        if not self.name or not (self._root / self._old).is_file():
            return {}
        plan = {self._new: self._new_now, self._old: self._old_now, **dict.fromkeys(self._users or [], self._user_now)}
        try:
            both = {n: (text, fix(text)) for n, fix in plan.items() for text in [self._file(n)]}
        except (SyntaxError, ValueError, RecursionError):
            return {}                       # файлът е счупен: това го казва друга проверка
        return {n: b for n, b in both.items() if b[0] != b[1]}

    def _ready(self, limit: int = _READY_LINES) -> str:
        from genesis_agent.notifier import redact
        parts = []
        for name, (was, now) in self._plan_now().items():
            if name in (self._users or []):
                rows = [r for r in was.splitlines() if re.match(rf"from\s+(?:{self._a}|{self._b})\s+import\b", r)]
                want = [r for r in now.splitlines() if re.match(rf"from\s+(?:{self._a}|{self._b})\s+import\b", r)]
                if "\n".join(rows) in was:
                    parts.append(f"[EDIT_FILE: {name}]\n" + "\n".join(rows) + "\n---GENESIS-REPLACE-WITH---\n" + "\n".join(want) + "\n[END_EDIT]")
                    continue
            parts.append(f"[WRITE_FILE: {name}]\n{now}[END_WRITE]")
        body = "\n".join(parts)
        return "" if not body or body.count("\n") > limit * 3 or redact(body) != body else f"Прати точно това:\n{body}"

    def hint(self) -> str:
        if not self.name:
            return ""
        where = f", а {', '.join(self._users)} го внася от {self._b}" if self._users else ""
        return f"\n\n({self._def} се мести: кодът му отива в {self._new}, маха се от {self._old}{where}. Другото остава, където е.)"

    def wrong(self) -> str:
        said = {self._old: f"{self._old} — {self._def} още е и там", self._new: f"{self._new} — в него трябва да е само {self._def}, с нужните му вносове"} \
            if self.name else {}
        return "; ".join(said.get(n, f"{n} — {self._def} се внася от {self._b}, другото от {self._a}") for n in self._plan_now())


_PHONE_ASK = re.compile(r"\b(?:(?:само\s+)?(?:на|за)\s+(?:телефон(?:а|и)?|мобилен|мобилни(?:\s+устройства)?|малък\s+екран)|on\s+(?:a\s+|the\s+)?(?:phones?|mobile)|on\s+small\s+screens)\b", re.IGNORECASE)
_PHONE_WISH = re.compile(r"\b(?:да|нека|направи|подреди|скрий|намали|увеличи|смени|should|must|make|hide|stack|change)\b", re.IGNORECASE)
_PHONE_TOO = re.compile(r"\b(?:компютър|десктоп|таблет\w*|навсякъде|desktop|everywhere|бутона\s+за|link\s+for)\b", re.IGNORECASE)
_STACKED = re.compile(r"\b(?:един|една|едно)\s+под\s+друг[аои]?\b|\bв\s+една\s+колона\b|\bstack\w*|\bone\s+column\b|\bsingle\s+column\b", re.IGNORECASE)


class PhoneCheck(_ListCheck):
    """„На телефон картите в s.css да са една под друга“. Жив qwen3:4b, 2027-01-02: смени самото
    правило — трите колони изчезнаха и на компютър, — а на телефон пак не бяха в колона."""

    warn = PHONE_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        names = list(dict.fromkeys(f for f in _FILE.findall(request or "") if f.lower().endswith((".css", ".scss", ".less"))))
        if len(names) != 1 or not _PHONE_ASK.search(request) or not _PHONE_WISH.search(request) or _PHONE_TOO.search(request) or request.rstrip().endswith("?"):
            return
        self._path = root / names[0]
        text = self._text()
        self._media, self._base = self._parts(text)
        if self._base.strip():
            self.name, self._stacked = names[0], bool(_STACKED.search(request))
            self._grid = bool(re.search(r"grid-template-columns\s*:", self._base))

    @staticmethod
    def _parts(text: str) -> tuple[str, str]:
        """(съдържанието на @media блоковете, всичко останало) — без разлики в интервалите."""
        media, base, at = [], [], 0
        for m in re.finditer(r"@media\b[^{]*\{", text):
            if m.start() < at:
                continue
            depth, end = 1, m.end()
            while depth and end < len(text):
                depth += (text[end] == "{") - (text[end] == "}")
                end += 1
            base.append(text[at:m.start()])
            media.append(text[m.start():end])
            at = end
        base.append(text[at:])
        return " ".join(" ".join(media).split()), "\n".join(ln.strip() for part in base for ln in part.splitlines() if ln.strip())

    def _ready(self, limit: int = _READY_LINES) -> str:
        return ""

    def hint(self) -> str:
        if not self.name:
            return ""
        how = " При grid „една под друга“ е grid-template-columns: 1fr." if self._stacked and self._grid else ""
        return f"\n\n(Само за телефон: новото правило се добавя накрая на {self.name} в @media (max-width: 600px) {{ … }}, старите редове не се пипат.{how})"

    def wrong(self) -> str:
        if not self.name:
            return ""
        media, base = self._parts(self._text())
        if media == self._media:
            return f"{self.name} — правилото за телефон го няма в @media (max-width: 600px) {{ … }}, така че важи навсякъде или никъде"
        lost = [ln for ln in self._base.splitlines() if ln not in base.splitlines()]
        # С min-width основните редове стават телефонните — тогава смяната им е редна.
        if lost and "min-width" not in media:
            return f"{self.name} — извън @media изчезнаха редове, които важат за компютър: " + " ".join(lost[:6])
        return ""

    def note(self) -> str:
        old = f" Извън @media трябва да си останат: {' '.join(self._base.splitlines()[:40])}" if self._parts(self._text())[1] != self._base else ""
        return f"{super().note()}{old} {self.hint().strip()}"


# Само когато е казано какво да прави бутонът; „сложи бутон „Купи““ може да е само за вида.
_BUTTON_ASK = re.compile(r"\b(?:добави|сложи|направи|add|put|create|make)\b[^\n]{0,60}?\b(?:бутон\w*|button)\b[^\n]*?"
                         r"(?:\bкой?то\b|\bда\b|\bза\s+\w|\bпри\s+(?:натискане|клик)|\b(?:that|which|to|when|for)\s+\w)", re.IGNORECASE)


class ButtonCheck(_ListCheck):
    """„Добави бутон „Нулирай“ в index.html, който връща брояча на 0“. Жив qwen3:4b, 2027-01-02:
    само `<button id="reset">`, app.js остана същият, а отговорът — „ще позволи да нулира“."""

    warn = BUTTON_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        pages = list(dict.fromkeys(f for f in _FILE.findall(request or "") if f.lower().endswith((".html", ".htm"))))
        if len(pages) != 1 or not _BUTTON_ASK.search(request):
            return
        self._path, self._request, self._asks_removal = root / pages[0], request, bool(re.search(r"\b(?:маха|изтрива|трие|премахва|(?:re)?moves?|deletes?)\b", request, re.IGNORECASE))
        if text := self._text():
            self._was, self._script = self._dead(text)
            self.name = pages[0]

    def _dead(self, text: str) -> tuple[list[tuple[str, str]], str]:
        from genesis_agent.web_check import dead_buttons
        return dead_buttons(self._path, text)

    def _ready(self, limit: int = _READY_LINES) -> str:
        return ""

    def _in_every_row(self, said: str) -> str:
        """Готовите редове за бутон, който маха своя ред; "" — не се вижда как се прави редът."""
        rows = re.findall(r"(?:const|let|var)\s+([\w$]+)\s*=\s*document\.createElement\(\s*[\"'`](?:li|tr|div|article)[\"'`]", self._text()) if self._asks_removal else []
        if len(rows) != 1:
            return ""
        return f"const del = document.createElement('button'); del.textContent = '{said}'; del.onclick = () => {rows[0]}.remove(); {rows[0]}.appendChild(del);"

    def hint(self) -> str:
        # Без това: `<button class="delete">` в innerHTML и нищо, което маха, или слушател за
        # бутони, които още ги няма (жив qwen3:4b, 2027-01-02, 3 от 4).
        said = re.search(r"бутон\w*\s+[„“\"'`]([^„“”\"'`]{1,30})[“”\"'`]|button\s+[\"'`“]([^\"'`”]{1,30})", self._request, re.IGNORECASE) if self.name else None
        if said and re.search(r"\b(?:всяк\w+|всек\w+|each|every)\b", self._request, re.IGNORECASE) and (how := self._in_every_row(said[1] or said[2])):
            return f"\n\n(Редовете се правят в скрипта, там се прави и бутонът им, след като редът получи текста си: {how})"
        return f"\n\n(Кодът на страницата е в {self._script}: новият бутон иска и ред там.)" if self.name and self._script else ""

    def wrong(self) -> str:
        new = [b for b in self._dead(self._text())[0] if b not in self._was] if self.name else []
        if not new:
            return ""
        said, own = new[0]
        where = f"в {self._script}" if self._script else "в <script> на страницата"
        if not own and (made := self._in_every_row(said)):
            # „дай му id“ не става за бутон във всеки ред.
            how = f"{made} — вместо в innerHTML"
            return f"{self.name} — бутонът „{said}“ не прави нищо: {where} няма код за него. Трябва: {how}"
        how = f"document.getElementById('{own}').onclick = () => {{ … }};" if own else "дай му id и document.getElementById(…).onclick = () => { … };"
        return f"{self.name} — бутонът „{said}“ не прави нищо: {where} няма код за него. Трябва: {how}"


_PULL_ASK = re.compile(r"\b(?:изнеси|извади|отдели|обедини|extract|pull|factor|refactor)\b.{0,120}?\b(?:функция(?:та)?|function|helper)\s+[`'\"„“]?(?P<n>[A-Za-z_]\w*)"
                       r"|\b(?:extract|pull|factor)\b.{0,120}?\binto\s+(?:a\s+|the\s+)?[`'\"]?(?P<n2>[A-Za-z_]\w*)\(\)", re.IGNORECASE)


class PulledCheck(_ListCheck):
    """„Изнеси повтарящия се print('----') във функция line()“. Жив qwen3:4b, 2027-01-02: добави
    line() накрая на файла, трите print останаха, а отговорът — „може да се използва“."""

    warn = UNUSED_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        names = list(dict.fromkeys(f for f in _FILE.findall(request or "") if f.endswith(".py")))
        m = _PULL_ASK.search(request or "")
        if len(names) != 1 or not m:
            return
        self._path, self._def = root / names[0], m["n"] or m["n2"]
        if (text := self._text()) and self._def not in SharedCheck._made(text):
            self.name, self._code = names[0], self._said(request.replace(names[0], " "), text)

    def _said(self, request: str, text: str) -> str:
        """`print('----')` от самата заявка, ако е цял ред поне на две места. Втори опит, същият ден:
        добави и измислени report('x', 'y') накрая на файла; готовият файл идва още с прочитането."""
        for m in re.finditer(r"(?<![\w.])[A-Za-z_][\w.]*\(", request):
            for end in (e.end() for e in re.finditer(r"\)", request[m.start():m.start() + 200])):
                code = request[m.start():m.start() + end]
                try:
                    want = ast.dump(ast.parse(code).body[0])
                except (SyntaxError, ValueError, RecursionError):
                    continue
                if sum(isinstance(n, ast.Expr) and ast.dump(n) == want for n in ast.walk(ast.parse(text))) > 1:
                    return code
                break
        return ""

    def _from_start(self, text: str) -> list[str]:
        """Файлът с новата функция над първата стара и с извикванията на място."""
        first = next((n for n in ast.parse(text).body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)), None)
        if first is None:
            return []
        rows = text.splitlines()
        at = min([first.lineno, *(d.lineno for d in first.decorator_list)]) - 1
        while at and rows[at - 1].startswith("#"):
            at -= 1
        whole = "\n".join([*rows[:at], f"def {self._def}():", f"    {self._code}", "", "", *rows[at:]])
        node = SharedCheck._made(whole)[self._def]
        return self._replaced(whole, node) if isinstance(node, ast.FunctionDef) else []

    def hint(self) -> str:
        return f"\n\n(След това в {self.name} навсякъде вместо повторението се вика {self._def}().)" if self.name else ""

    def _ready(self, limit: int = _READY_LINES) -> str:
        return super()._ready(limit) if self._expected else ""

    def wrong(self) -> str:
        self._expected = []
        if not self.name:
            return ""
        text = self._text()
        node = SharedCheck._made(text).get(self._def)
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            # Без дефиниция файлът може и да е счупен — тогава няма какво да се смята.
            if node is None and self._code and SharedCheck._made(text) and (ready := self._from_start(text)):
                self._expected = ready
                return f"{self.name} — {self._def}() още я няма"
            return ""
        inside = {id(n) for n in ast.walk(node)}
        if any(isinstance(n, ast.Name) and n.id == self._def and id(n) not in inside for n in ast.walk(ast.parse(text))):
            return ""
        self._expected = self._replaced(text, node)
        return f"{self.name} — {self._def}() е добавена, но никъде не се вика; повторенията си стоят"

    def _replaced(self, text: str, node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
        """Файлът с извикване на мястото на всяко повторение — само когато е дословно и без аргументи."""
        a = node.args
        body = node.body[1:] if ast.get_docstring(node) else node.body
        if isinstance(node, ast.AsyncFunctionDef) or node.decorator_list or a.args or a.posonlyargs or a.kwonlyargs or a.vararg or a.kwarg or not body \
                or any(isinstance(n, ast.Return | ast.Assign | ast.AugAssign | ast.AnnAssign | ast.Yield | ast.Global | ast.Nonlocal) for s in body for n in ast.walk(s)):
            return []
        want, rows, spots = [ast.dump(s) for s in body], text.splitlines(), []
        # Местно име в повторението (print(a)) вътре в line() го няма.
        known = {n.id for s in ast.parse(text).body for n in ast.walk(s) if isinstance(n, ast.Name) and isinstance(s, ast.Assign) and isinstance(n.ctx, ast.Store)}
        known |= {*dir(builtins), *SharedCheck._made(text)} | {(x.asname or x.name).split(".")[0] for s in ast.parse(text).body
                                                               if isinstance(s, ast.Import | ast.ImportFrom) for x in s.names}
        if any(isinstance(n, ast.Name) and n.id not in known for s in body for n in ast.walk(s)):
            return []
        own = range(node.lineno, (node.end_lineno or node.lineno) + 1)
        for holder in ast.walk(ast.parse(text)):
            for field in ("body", "orelse", "finalbody"):
                block = getattr(holder, field, None)
                if not isinstance(block, list) or getattr(holder, "name", "") == self._def or isinstance(holder, ast.Module):
                    continue
                i = 0
                while i + len(want) <= len(block):
                    part = block[i:i + len(want)]
                    if [ast.dump(s) for s in part] == want and part[0].lineno not in own:
                        spots.append((part[0].lineno - 1, part[-1].end_lineno or part[-1].lineno, part[0].col_offset))
                        i += len(want)
                    else:
                        i += 1
        if not spots or any(";" in rows[n] or "#" in rows[n] for x, y, _ in spots for n in range(x, y)):
            return []
        for x, y, col in sorted(spots, reverse=True):
            rows[x:y] = [" " * col + f"{self._def}()"]
        return rows


_CONST_ASK = re.compile(r"\b(?:изнеси|извади|премести|замени|extract|pull|move|replace)\b[^\n]{0,80}?\b(?:константа(?:та)?|constant)\s+(?:named\s+|called\s+|с\s+име\s+)?[`'\"„“]?(?P<n>[A-Za-z_]\w*)", re.IGNORECASE)
_LITERAL = re.compile(r"(?<![\w.])(?:\d+\.\d+|\d+)(?![\w.]*\w)|'[^'\n]{1,80}'|\"[^\"\n]{1,80}\"")


def _on_top(rows: list[str], line: str) -> list[str]:
    """`line` под вносовете (или под описанието на модула), с празните редове около нея."""
    body = ast.parse("\n".join(rows)).body
    brought = [n.end_lineno or n.lineno for n in body if isinstance(n, ast.Import | ast.ImportFrom)]
    doc = body[0].end_lineno or 0 if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) else 0
    at = max(brought, default=doc)
    near = bool(brought) and line.startswith(("import ", "from "))
    if not at:
        at = next((i for i, ln in enumerate(rows) if not ln.startswith("#")), 0)
    rest = "\n".join(rows[at:]).strip("\n").split("\n")
    gap = ["", ""] if re.match(r"(?:def|class|async|@|#)", rest[0]) else []
    return [*rows[:at], *([""] if at and not near else []), line, *(gap or ([""] if near else [])), *rest]


class ConstCheck(_ListCheck):
    """„Изнеси 0.2 в p.py в константа VAT“. Жив qwen3:4b, 2027-01-02: `VAT = 0.2` най-отдолу, а и
    двете 0.2 останаха — „константата е успешно изнесена“."""

    warn = CONST_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        names = list(dict.fromkeys(f for f in _FILE.findall(request or "") if f.endswith(".py")))
        m = _CONST_ASK.search(request or "")
        if len(names) != 1 or not m:
            return
        said = _LITERAL.findall(request.replace(names[0], " ").replace(m["n"], " "))
        if len(said) != 1:
            return
        self._path, self._def, self._code = root / names[0], m["n"], said[0]
        self._value = ast.dump(ast.parse(said[0]).body[0].value)  # type: ignore[attr-defined]
        text = self._text()
        spots = self._spots(text) if text else None
        if spots and len(spots) <= 30 and not re.search(rf"\b{re.escape(self._def)}\b", text):
            self.name = names[0]

    def _own(self, tree: ast.Module) -> ast.Assign | None:
        return next((n for n in tree.body if isinstance(n, ast.Assign) and len(n.targets) == 1
                     and isinstance(n.targets[0], ast.Name) and n.targets[0].id == self._def), None)

    def _spots(self, text: str) -> list[ast.Constant] | None:
        """Къде стойността още е написана с цифри; None — счупен файл или f-низ (там мястото не е точно)."""
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError, RecursionError):
            return None
        own = self._own(tree)
        skip = {id(n) for n in ast.walk(own)} if own else set()
        skip |= {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}        # docstring
        found = [n for n in ast.walk(tree) if isinstance(n, ast.Constant) and id(n) not in skip and ast.dump(n) == self._value]
        inside = {id(n) for f in ast.walk(tree) if isinstance(f, ast.JoinedStr) for n in ast.walk(f)}
        return None if any(id(n) in inside or n.end_lineno != n.lineno for n in found) else found

    def hint(self) -> str:
        return f"\n\n({self._def} = {self._code} се слага най-горе в {self.name}, под вносовете, и навсякъде вместо {self._code} стои {self._def}.)" if self.name else ""

    def _ready(self, limit: int = _READY_LINES) -> str:
        return super()._ready(limit) if self._expected else ""

    def wrong(self) -> str:
        self._expected = []
        if not self.name or not (text := self._text()) or (spots := self._spots(text)) is None:
            return ""
        own = self._own(ast.parse(text))
        if own and not spots:
            return ""
        rows = text.splitlines()
        for n in sorted(spots, key=lambda n: (n.lineno, n.col_offset), reverse=True):
            raw = rows[n.lineno - 1].encode()           # колоните в ast са в байтове
            rows[n.lineno - 1] = (raw[:n.col_offset] + self._def.encode() + raw[n.end_col_offset:]).decode()
        line = f"{self._def} = {self._code}"
        if own:
            line = rows[own.lineno - 1]
            del rows[own.lineno - 1:own.end_lineno]
        self._expected = _on_top(rows, line)
        return f"{self.name} — {self._code} още стои на ред {', '.join(str(n.lineno) for n in spots)} вместо {self._def}"


_FAST_ASK = re.compile(r"\b(?:бавн\w+|бърз[аои]?|по-бърз\w*|ускори\w*|забърз\w*|оптимизира\w*|slow|fast|faster|speed\s+up|optimi[sz]e)\b", re.IGNORECASE)


class CacheCheck(_ListCheck):
    """„fib(35) в f.py е много бавна. Направи я бърза“. Жив qwen3:4b, 2027-01-02, 5 проби: веднъж
    fib(34) вместо fib(35), веднъж `memo = {}` вътре във функцията (нулира се при всяко викане) и
    „вече е бърза“, веднъж смята наум до края на времето. `lru_cache` дава същото, с един ред."""

    warn = SLOW_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        names = list(dict.fromkeys(f for f in _FILE.findall(request or "") if f.endswith(".py")))
        if len(names) != 1 or not _FAST_ASK.search(request):
            return
        self._path = root / names[0]
        found = [n for n in self._functions() if self._repeats(n) and self._plain(n)]
        named = [n for n in found if re.search(rf"\b{n.name}\b", request.replace(names[0], " "))]
        if len(named or found) != 1:
            return
        self._def = (named or found)[0].name
        self._before = self._text()
        self.name = names[0]

    def _functions(self) -> list[ast.FunctionDef]:
        try:
            return [n for n in ast.parse(self._text()).body if isinstance(n, ast.FunctionDef)]
        except (SyntaxError, ValueError, RecursionError):
            return []

    @staticmethod
    def _repeats(f: ast.FunctionDef) -> bool:
        """Вика себе си поне два пъти и нищо не помни между виканията."""
        calls = [n for n in ast.walk(f) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == f.name]
        own = {n.id for n in ast.walk(f) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
        kept = any(isinstance(n, ast.Subscript) and not (isinstance(n.value, ast.Name) and n.value.id in own) for n in ast.walk(f))
        return len(calls) > 1 and not f.decorator_list and not f.args.defaults and not kept

    @staticmethod
    def _plain(f: ast.FunctionDef) -> bool:
        """Само числа влизат и само числа излизат: списък в lru_cache гърми, а върнат списък се споделя."""
        args = [a.arg for a in f.args.args]
        if not args or f.args.vararg or f.args.kwarg or f.args.kwonlyargs or f.args.posonlyargs:
            return False
        if any(isinstance(n, ast.List | ast.Dict | ast.Set | ast.ListComp | ast.DictComp | ast.SetComp | ast.GeneratorExp | ast.For
                          | ast.While | ast.Yield | ast.Global | ast.Nonlocal | ast.Attribute | ast.JoinedStr) for n in ast.walk(f)):
            return False
        if any(isinstance(n, ast.Call) and not (isinstance(n.func, ast.Name) and n.func.id in {f.name, "max", "min", "abs"}) for n in ast.walk(f)):
            return False
        less = {n.left.id for n in ast.walk(f) if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Sub | ast.FloorDiv)
                and isinstance(n.left, ast.Name) and isinstance(n.right, ast.Constant)}
        return set(args) <= less

    def hint(self) -> str:
        return (f"\n\n({self._def} смята едно и също много пъти. Най-сигурно: `from functools import lru_cache` най-горе и "
                f"`@lru_cache(maxsize=None)` на реда над def {self._def} — резултатът остава същият.)") if self.name else ""

    def _ready(self, limit: int = _READY_LINES) -> str:
        return super()._ready(limit) if self._expected else ""

    def wrong(self) -> str:
        self._expected = []
        if not self.name:
            return ""
        now = next((n for n in self._functions() if n.name == self._def), None)
        if now is None or not self._repeats(now):
            return ""
        # От файла преди хода: в сменения може вече да има счупен опит.
        rows = self._before.splitlines()
        at = next(n.lineno for n in ast.parse(self._before).body if isinstance(n, ast.FunctionDef) and n.name == self._def)
        rows.insert(at - 1, "@lru_cache(maxsize=None)")
        self._expected = rows if re.search(r"^from functools import .*\blru_cache\b", self._before, re.MULTILINE) else _on_top(rows, "from functools import lru_cache")
        return f"{self.name} — {self._def} още вика себе си по същия начин и не помни вече сметнатото"


_MENU_ASK = re.compile(r"(?=.*\b(?:връзк\w+|линк\w*|links?)\b)(?=.*\b(?:меню\w*|навигаци\w*|nav\w*|menus?)\b)"
                       r".*\b(?:двете|трите|всички(?:те)?|всяка|both|all|every|each)\s+(?:\S+\s+)?(?:страниц\w*|файл\w*|pages?|files?)\b", re.IGNORECASE | re.DOTALL)
_EVERY_PAGE = re.compile(r"\b(?:всички(?:те)?|всяка|all|every|each)\s+(?:\S+\s+)?(?:страниц\w*|pages?)\b", re.IGNORECASE)
_NAV = re.compile(r"<nav\b[^>]*>.*?</nav>", re.IGNORECASE | re.DOTALL)
_NAV_LINK = re.compile(r"<a\b[^>]*\bhref\s*=[^>]*>(?P<t>.*?)</a>", re.IGNORECASE | re.DOTALL)


class MenuCheck(_ListCheck):
    """„Направи about.html … и добави връзка към нея в менюто на двете страници“. Жив qwen3:4b,
    2027-01-02: връзката беше само в новата страница, index.html не беше пипан, а отговорът —
    „връзка към него в менюто на двете страници“, ok:true."""

    warn = MENU_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        self._root, self._pages = root, list[str]()
        pages = [f for f in dict.fromkeys(_FILE.findall(request or "")) if f.lower().endswith((".html", ".htm"))]
        fresh = [f for f in pages if not (root / f).exists()]
        if len(fresh) != 1 or "/" in fresh[0] or not _MENU_ASK.search(request):
            return
        others = [f for f in pages if f != fresh[0]]
        if _EVERY_PAGE.search(request):
            others = sorted({*others, *(p.name for p in root.glob("*.html"))})[:20]
        self._new = self._from = fresh[0]
        self._pages = [*others, fresh[0]]

    def hint(self) -> str:
        return ""

    def _ready(self, limit: int = _READY_LINES) -> str:
        return super()._ready(max(limit, 200)) if self._expected else ""

    def _menu(self, page: str) -> tuple[str, re.Match[str] | None]:
        self._path = self._root / page
        text = self._text()
        menus = list(_NAV.finditer(text))
        return text, menus[0] if len(menus) == 1 else None

    def wrong(self) -> str:
        was, self._expected, self.name = self.name, [], ""
        if not self._pages or not (self._root / self._new).is_file():
            return ""
        link = re.compile(rf"""href\s*=\s*["'](?:\./)?{re.escape(self._new)}["'#?]""", re.IGNORECASE)
        label, missing = "", []
        for page in self._pages:
            text, menu = self._menu(page)
            if menu and (own := next((a for a in _NAV_LINK.finditer(menu[0]) if link.search(a[0])), None)):
                label = label or own["t"]
            elif menu and _NAV_LINK.search(menu[0]):
                missing.append((page, text, menu))
            elif text and page != self._new:
                return ""                   # страница без меню: къде да иде връзката, не е ясно
        if not missing:
            return ""
        if not label and (title := re.search(r"<h1\b[^>]*>(.*?)</h1>|<title>(.*?)</title>", self._menu(self._new)[0], re.IGNORECASE | re.DOTALL)):
            label = re.sub(r"<[^>]+>", "", title[1] or title[2]).strip()
        if not label:
            return ""
        self.name, text, menu = missing[0]
        self._path = self._root / self.name
        if self.name != was:
            self._taken = False
        last = list(_NAV_LINK.finditer(menu[0]))[-1]
        at, end = menu.start() + last.start(), menu.start() + last.end()
        fresh = re.sub(r"""(\bhref\s*=\s*)(?:"[^"]*"|'[^']*')""", lambda m: f'{m[1]}"{self._new}"', last[0].split(">", 1)[0] + ">", count=1)
        fresh = re.sub(r"""\s+(?:aria-current|class)\s*=\s*["'](?:page|active|current)["']""", "", fresh) + label + "</a>"
        item = re.search(r"<li\b[^>]*>\s*$", text[:at])
        if item and (closed := re.match(r"\s*</li>", text[end:])):
            at, end, fresh = item.start(), end + closed.end(), f"<li>{fresh}</li>"
        before = text[text.rfind("\n", 0, at) + 1:at]
        gap = "\n" + before if not before.strip() else ""
        self._expected = (text[:end] + gap + fresh + text[end:]).splitlines()
        return f"{self.name} — в менюто още няма връзка към {self._new}"


_IGNORE_ASK = re.compile(r"\s*(?:моля\s+|please\s+)?(?:добави|сложи|впиши|add|put)\s+(?P<what>[^\n]+?)\s+(?:в|във|към|to|in|into)\s+[`'\"„“]?\.gitignore\b[`'\"“”]?\s*[.!]?\s*", re.IGNORECASE)


class IgnoreCheck(_ListCheck):
    """„Добави .env и node_modules в .gitignore“. Жив qwen3:4b, 2027-01-02: целият файл наново с
    `.__pycache__/` и `.node_modules/` — и старият ред престана да важи, и новият не хваща нищо."""

    warn = IGNORE_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        asked = _IGNORE_ASK.fullmatch(request or "")
        what = [w.strip("`'\"„“”") for w in re.split(r"\s*,\s*|\s+(?:и|and)\s+", asked["what"])] if asked else []
        if not what or len(what) > 30 or not all(re.fullmatch(r"!?[\w.*?/\[\]-]*[\w*][\w.*?/\[\]-]*", w) for w in what) \
                or not all(re.search(r"[./*_]", w) or w.isascii() for w in what):
            return
        self._path = root / ".gitignore"
        self._was = self._text().splitlines()
        if self._path.exists() and not any(ln.strip() for ln in self._was):
            return
        self.name, self._new = ".gitignore", what

    def hint(self) -> str:
        return ""

    def _ready(self, limit: int = _READY_LINES) -> str:
        return super()._ready(limit) if self._expected else ""

    def wrong(self) -> str:
        self._expected = []
        if not self.name:
            return ""
        now = {ln.strip().strip("/") for ln in self._text().splitlines()}
        gone = [ln for ln in self._was if ln.strip() and ln.strip().strip("/") not in now]
        missing = [w for w in self._new if w.strip("/") not in now]
        if not gone and not missing:
            return ""
        have = {ln.strip().strip("/") for ln in self._was}
        self._expected = [*self._was, *(w for w in self._new if w.strip("/") not in have)]
        return f"{self.name} — " + "; ".join([*([f"липсва {', '.join(missing)}"] if missing else []), *([f"изчезна {', '.join(gone)}"] if gone else [])])


_PERCENT_ASK = re.compile(r"\b(?:(?P<up>увеличи|вдигни|повиши|качи|increase|raise)|намали|свали|понижи|reduce|decrease|lower)\b[^\n]*?"
                          r"(?<![\d.,])(?P<n>\d{1,3}(?:[.,]\d+)?)\s*(?:%|процент\w*|percent)", re.IGNORECASE)
_PERCENT_SOME = re.compile(r"\b(?:само|над|под|освен|без|ако|които|който|която|only|except|above|below|over|under|where|if|първ\w*|последн\w*)\b|[„“\"'`]", re.IGNORECASE)
_STEP_ASK = re.compile(r"\b(?:(?P<up>увеличи|вдигни|повиши|качи|increase|raise)|намали|свали|понижи|reduce|decrease|lower)\b[^\n]*?"
                       r"\b(?:с|със|by)\s+(?P<n>\d{1,9}(?:[.,]\d+)?)(?![\w.,]*\d)(?!\s*(?:%|процент|percent|пъти|times|\w*(?:px|em|ms)\b))", re.IGNORECASE)
_PERCENT_VERB = re.compile(r"\b(?:увеличи|вдигни|повиши|качи|намали|свали|понижи|increase|raise|reduce|decrease|lower)\b", re.IGNORECASE)
# Какво има в таблицата — не стеснява кои редове.
_THINGS = re.compile(r"(?<!\w)(?:цен\w*|заплат\w*|стойност\w*|числ\w*|сум\w*|сток\w*|продукт\w*|артикул\w*|клиент\w*|служител\w*|хора\w*|запис\w*|ред(?:ове|овете)?|неща\w*|точно|колона\w*|поле\w*|"
                     r"prices?|salar(?:y|ies)|values?|numbers?|amounts?|items?|products?|customers?|clients?|employees?|people|records?|rows?|column|field|exactly|by|every|each|everyone|everybody|всеки|всяка|всяко|всичко|им|си)(?!\w)", re.IGNORECASE)
_PRICE_KEY = re.compile(r"price|cost|цен[аи]|cena", re.IGNORECASE)


class PercentCheck(_ListCheck):
    """„Увеличи всички цени в p.json с 10%“. Жив qwen3:4b, 2027-01-02: 2.0 стана 2.3 и отговорът
    беше „увеличени с 10%, променен и проверен“. Сметка, която Genesis може да направи точно."""

    warn, percent = PERCENT_WARNING, True
    _times, _plus = Decimal(1), Decimal(0)

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        names = list(dict.fromkeys(_FILE.findall(request or "")))
        said = (request or "").replace(names[0], " ") if len(names) == 1 else ""
        asked = (_PERCENT_ASK if self.percent else _STEP_ASK).search(said)
        if not asked or _PERCENT_SOME.search(said) or len(re.findall(r"\d+(?:[.,]\d+)?", said)) != 1 \
                or Path(names[0]).suffix.lower() not in (".json", ".csv", ".tsv"):
            return
        self._path, self._prices = root / names[0], bool(re.search(r"\b(?:цен\w*|prices?)\b", said, re.IGNORECASE))
        number = Decimal(asked["n"].replace(",", "."))
        if self.percent:
            self._times = 1 + number / 100 if asked["up"] else 1 - number / 100
        else:
            self._plus = number if asked["up"] else -number
        text = self._text()
        self._said = said
        self._field = self._one_field(text)
        self._spots_was = self._numbers(text) if self._field else []
        if not self._spots_was or self._times <= 0:
            return
        which = self._which(said, names[0], root)
        if which is None or which and len(which) != len(self._spots_was):
            return
        out, at = [], 0
        for n, (start, end, value) in enumerate(self._spots_was):
            out += [text[at:start], self._shown_number(value, text[start:end]) if not which or which[n] else text[start:end]]
            at = end
        self._full = ("".join(out) + text[at:]).splitlines()
        self._want = [v for _, _, v in self._numbers("\n".join(self._full))]
        self.name = names[0]

    def _which(self, said: str, name: str, root: Path) -> list[bool] | None:
        """Кои редове се сменят: [] — всички, None — в заявката има условие, което не се разбира.

        „Увеличи sum с 10% за всички клиенти от Русе“: Genesis сам записа +10% и на Варна, и на Пловдив,
        а отговорът беше „за всички клиенти от Русе“ (жив qwen3:4b, 2027-01-02, 80 реда)."""
        from genesis_agent.file_facts import _table
        from genesis_agent.table_check import _FILLER, _named, _Table, _tests
        plain = re.sub(r"(?:\b(?:с|със|by)\s+)?[+-]?\d+(?:[.,]\d+)?\s*(?:%|процент\w*|percent|лв\.?|лева|евро|euros?|€)?(?!\w)", " ", _PERCENT_VERB.sub(" ", said), flags=re.IGNORECASE)
        mark, rows = _table(name, root)
        table = _Table("")
        if len(rows) > 1 and all(len(r) == len(rows[0]) for r in rows):
            table.rows = [[c.strip() for c in r] for r in rows]
            table.head, table.mark = table.rows[0], mark
        left = plain
        for head in {*table.head, self._field}:
            left = re.sub(_named(head), " ", left, flags=re.IGNORECASE)
        for value in {c for r in table.rows[1:] for c in r if len(c) > 2}:
            left = re.sub(rf"(?<!\w){re.escape(value)}(?!\w)", " ", left, flags=re.IGNORECASE)
        if any(not _FILLER.fullmatch(w) and not _THINGS.fullmatch(w) for w in re.findall(r"[^\W\d][\w-]*", left)):
            return None
        tests = _tests(table, _THINGS.sub(" ", plain)) if table.rows else []
        if tests:
            picked = [all(t(r[i]) for i, t in tests) for r in table.rows[1:]]
            return picked if any(picked) else None
        return None if any(len(c) > 2 and re.search(rf"(?<!\w){re.escape(c)}(?!\w)", plain, re.IGNORECASE) for r in table.rows[1:] for c in r) else []

    def _json(self) -> bool:
        return self._path.suffix.lower() == ".json"

    def _one_field(self, text: str) -> str:
        """Единственото поле с числа, за което може да става дума; "" — не е ясно кое е."""
        fields: dict[str, bool] = {}
        if self._json():
            try:
                json.loads(text)
            except (ValueError, RecursionError):
                return ""
            found = [m[1] for m in re.finditer(r'"([^"\\]+)"\s*:\s*-?\d', text)]
        else:
            rows = self._cells(text)
            found = [c.strip() for i, c in enumerate(rows[0]) if len(rows) > 1 and all(len(r) == len(rows[0]) and self._value(r[i]) is not None for r in rows[1:])] if rows else []
        fields = dict.fromkeys(found, True)
        from genesis_agent.table_check import _named
        # „намали sum с 5“ при колони sum и qty: казаната е една.
        named = [f for f in fields if re.search(_named(f), self._said, re.IGNORECASE)]
        fit = [f for f in fields if _PRICE_KEY.search(f)] if self._prices else named if len(named) == 1 else list(fields)
        return fit[0] if len(fit) == 1 else ""

    def _mark(self, text: str) -> str:
        head = text.split("\n", 1)[0]
        return max((",", ";", "\t"), key=head.count)

    def _cells(self, text: str) -> list[list[str]]:
        return [] if '"' in text else [ln.split(self._mark(text)) for ln in text.splitlines() if ln.strip()]

    @staticmethod
    def _value(cell: str) -> Decimal | None:
        cell = cell.strip()
        return Decimal(cell.replace(",", ".")) if re.fullmatch(r"-?\d+(?:[.,]\d+)?", cell) else None

    def _numbers(self, text: str) -> list[tuple[int, int, Decimal]]:
        """(от, до, стойност) за всяко число в полето."""
        if self._json():
            return [(m.start(1), m.end(1), Decimal(m[1])) for m in
                    re.finditer(rf'"{re.escape(self._field)}"\s*:\s*(-?\d+(?:\.\d+)?)(?![\w.])', text)]
        rows, mark = self._cells(text), self._mark(text)
        names = [c.strip() for c in rows[0]] if rows else []
        if self._field not in names:
            return []
        col, out, at = names.index(self._field), [], 0
        for i, line in enumerate(text.splitlines(keepends=True)):
            cells = line.rstrip("\r\n").split(mark)
            if i and len(cells) > col and (value := self._value(cells[col])) is not None:
                start = at + sum(len(c) + 1 for c in cells[:col])
                out.append((start, start + len(cells[col]), value))
            at += len(line)
        return out

    def _shown_number(self, value: Decimal, was: str) -> str:
        fresh = value * self._times + self._plus
        if self._prices:
            fresh = fresh.quantize(Decimal("0.01"), ROUND_HALF_UP)       # цена — до стотинка
        places = len(re.split(r"[.,]", was.strip())[1]) if re.search(r"[.,]", was) else 0
        said = f"{fresh:f}"
        whole, _, rest = said.partition(".")
        rest = rest.rstrip("0").ljust(places, "0")
        return (whole + "." + rest if rest else whole).replace(".", "," if "," in was else ".")

    def hint(self) -> str:
        return ""

    def _ready(self, limit: int = _READY_LINES) -> str:
        return super()._ready(max(limit, 200)) if self._expected else ""

    def wrong(self) -> str:
        self._expected = []
        text = self._text() if self.name else ""
        if not text:
            return ""
        now = [v for _, _, v in self._numbers(text)]
        if len(now) == len(self._want) and all(abs(a - b) <= Decimal("0.01") for a, b in zip(now, self._want, strict=True)):
            return ""
        self._expected = self._full
        pairs = [f"{was[2]:f} → {want:f}" for was, want in zip(self._spots_was, self._want, strict=True)]
        return f"{self.name} — {self._field} трябва да стане: {', '.join(pairs[:12])}" + (", …" if len(pairs) > 12 else "")


class StepCheck(PercentCheck):
    """„Намали sum с 5 за клиентите от Варна в c.csv“ — наум не свърши за 170 s (жив qwen3:4b, 2027-01-02, 80 реда)."""

    percent = False


_MUST_FILL = re.compile(r"\b(?:задължителн\w*|required|mandatory)\b", re.IGNORECASE)
_NOVALIDATE = re.compile(r"(<form\b[^>]*?)\s+novalidate(?:\s*=\s*(?:\"[^\"]*\"|'[^']*'))?(?=[\s>/])", re.IGNORECASE)


class RequiredCheck(_ListCheck):
    """„Всички полета да са задължителни“. Жив qwen3:4b, 2027-01-02: `required` на трите полета и
    `<form … novalidate>`, което го изключва — празната форма се изпраща, а отговорът беше „задължителни са“."""

    warn = REQUIRED_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        pages = [f for f in dict.fromkeys(_FILE.findall(request or "")) if f.lower().endswith((".html", ".htm"))]
        if len(pages) == 1 and _MUST_FILL.search(request) and "novalidate" not in request.lower():
            self._path, self.name = root / pages[0], pages[0]

    def hint(self) -> str:
        return ""

    def _ready(self, limit: int = _READY_LINES) -> str:
        return super()._ready(max(limit, 300)) if self._expected else ""

    def wrong(self) -> str:
        self._expected = []
        text = self._text() if self.name else ""
        # Страница със скрипт може сама да проверява полетата — там novalidate е нарочно.
        if not _NOVALIDATE.search(text) or not re.search(r"\brequired\b", text) or re.search(r"<script\b", text, re.IGNORECASE):
            return ""
        self._expected = _NOVALIDATE.sub(r"\1", text).splitlines()
        return f"{self.name} — novalidate във <form> изключва required: празната форма пак се изпраща"


_DELETE_ASK = re.compile(r"\s*(?:моля\s+|please\s+)?(?:изтрий|премахни|махни|delete|remove)\s+(?P<what>[^\n]+?)"
                         r"(?P<here>\s+(?:тук|оттук|here|(?:от|в|in|from)\s+(?:тази\s+|текущата\s+|this\s+|the\s+)?(?:папка(?:та)?|директория(?:та)?|folder|directory|dir)))?\s*[.!]?\s*", re.IGNORECASE)
_DELETE_KIND = re.compile(r"(?:всички(?:те)?|all(?:\s+the)?)\s+[`'\"„“]?\*?(?P<ext>\.[a-z0-9]{1,8})[`'\"“”]?\s+(?:файлове(?:те)?|files)", re.IGNORECASE)


class DeleteCheck(_ListCheck):
    """„Изтрий всички .tmp файлове тук“. Жив qwen3:4b, 2027-01-02: записа `[]` в двата файла и отговори
    „изтрити са, останал е само keep.txt“, ok:true. Файловете са на диска — това се вижда."""

    warn = DELETE_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        self._root, self._files = root, list[str]()
        self._tried = self._asks = False
        asked = _DELETE_ASK.fullmatch(request or "")
        if not asked:
            return
        if kind := _DELETE_KIND.fullmatch(asked["what"].strip()):
            ext = kind["ext"].lower()
            found = sorted(p.name for p in root.glob("*") if p.is_file() and p.name.lower().endswith(ext))
            # „Всички“ без „тук“ може да значи и подпапките: кои точно, решава операторът.
            if not asked["here"] and any(p.parent != root for p in itertools.islice(root.rglob("*" + ext), 200)):
                return
        else:
            names = re.sub(r"^(?:файл(?:а|овете)?|the\s+files?|files?)\s+", "", asked["what"].strip(), flags=re.IGNORECASE)
            found = [n.strip("`'\"„“”") for n in re.split(r"\s*,\s*|\s+(?:и|and)\s+", names)]
            if not all(re.fullmatch(r"[\w./-]*\.\w{1,8}", n) and ".." not in n and not n.startswith("/") and (root / n).is_file() for n in found):
                return
        if 0 < len(found) <= 30 and all(re.fullmatch(r"[\w./-]+", n) and not n.startswith("-") for n in found):
            self._files, self.name = found, found[0]

    def _command(self, left: list[str]) -> str:
        if os.name == "nt":
            return "[RUN_CMD: del " + " ".join(n.replace("/", "\\") for n in left) + "]"
        return f"[RUN_CMD: rm {' '.join(left)}]"

    def hint(self) -> str:
        return f"\n\n(Изтриването става с {self._command(self._files)}.)" if self._files else ""

    def _ready(self, limit: int = _READY_LINES) -> str:
        return ""

    def after(self, results: list[str]) -> str:
        # Отказаното от оператора или от sandbox-а изтриване не се иска втори път.
        self._tried = self._tried or any(re.match(r"\[RUN_CMD:[^\n]*\b(?:rm|del|erase|unlink|remove|Remove-Item|find)\b", r, re.IGNORECASE) for r in results)
        return ""

    def due(self) -> bool:
        return not self._tried and super().due()

    def waits(self, reply: str) -> bool:
        self._asks = (reply or "").rstrip(" *_`").endswith("?")
        return self._asks

    def warning(self) -> str:
        return "" if self._asks else super().warning()

    def wrong(self) -> str:
        left = [n for n in self._files if (self._root / n).exists()]
        return f"още {'е' if len(left) == 1 else 'са'} на диска: {', '.join(left)}" if left else ""

    def note(self) -> str:
        said, left = self.wrong(), [n for n in self._files if (self._root / n).exists()]
        self._nudged = True
        return f"[Система]: {said}. Празен файл не е изтрит файл. Прати: {self._command(left)}"


class ArgvCheck(_ListCheck):
    """`if len(sys.argv) < 3` в началото отказва `expenses.py total`, която заявката иска.

    Жив qwen3:4b, 2027-01-02: 3 от 3 пъти; след „показва само упътването“ прати целия файл наново
    със същата проверка и 200 s не стигнаха. Мястото се вижда в кода, не трябва да се търси."""

    warn = ARGV_WARNING

    def __init__(self, request: str, root: Path) -> None:
        from genesis_agent.code_check import _WHAT_IT_DOES
        super().__init__("", root)
        files = list(dict.fromkeys(f for f in _FILE.findall(request or "") if f.endswith(".py")))
        self._alone = list(dict.fromkeys(re.findall(
            rf"(?<![\w./-]){re.escape(files[0])}\s+([a-z][a-z0-9_-]*)(?={_WHAT_IT_DOES})", request))) if len(files) == 1 else []
        if self._alone:
            self._path, self.name = root / files[0], files[0]

    def hint(self) -> str:
        return ""

    def _ready(self, limit: int = _READY_LINES) -> str:
        return super()._ready(max(limit, 300)) if self._expected else ""

    @staticmethod
    def _too_strict(tree: ast.Module) -> Iterator[tuple[ast.If, str]]:
        """(проверката, изразът с аргументите) — само в началото, преди да се гледа коя е командата."""
        mains = [n for n in tree.body if isinstance(n, ast.If) and "__name__" in ast.unparse(n.test)]
        for block in [tree.body, *(n.body for n in mains), *(n.body for n in tree.body if isinstance(n, ast.FunctionDef))]:
            names = {"sys.argv": 2}
            for n in block:
                if isinstance(n, ast.Assign) and ast.unparse(n.value) == "sys.argv[1:]" and isinstance(n.targets[0], ast.Name):
                    names[n.targets[0].id] = 1
                if not isinstance(n, ast.If) or not (m := re.fullmatch(r"len\(([\w.]+)\) (<|<=|!=) (\d+)", ast.unparse(n.test))) or m[1] not in names:
                    continue
                have, want = names[m[1]], int(m[3])
                leaves = any(isinstance(x, (ast.Return, ast.Raise)) or re.match(r"(?:sys\.)?exit\(", ast.unparse(x)) for x in n.body)
                if leaves and {"<": have < want, "<=": have <= want, "!=": have != want}[m[2]] and n.test.lineno == n.test.end_lineno:
                    yield n, "sys.argv[1:2]" if have == 2 else f"{m[1]}[:1]"

    def wrong(self) -> str:
        self._expected = []
        text = self._text() if self.name else ""
        try:
            found = next(self._too_strict(ast.parse(text)), None)
        except (SyntaxError, ValueError, RecursionError):
            return ""
        if not found:
            return ""
        check, given = found
        names = [f'["{n}"]' for n in self._alone]
        also = f" and {given} " + (f"!= {names[0]}" if len(names) == 1 else f"not in ({', '.join(names)})")
        rows = text.splitlines()
        # Отместването на ast е в байтове, а тук трябват знаци.
        row = rows[check.test.lineno - 1].encode("utf-8")
        cut = check.test.end_col_offset or 0
        rows[check.test.lineno - 1] = row[:cut].decode("utf-8") + also + row[cut:].decode("utf-8")
        self._expected = rows
        return (f"{self.name} — ред {check.test.lineno} `if {ast.unparse(check.test)}` отказва "
                f"{' и '.join(f'`{self.name} {n}`' for n in self._alone)} и показва само упътването")


_TO_JSON = re.compile(r"\b(?:направи|превърни|конвертирай|преобразувай|обърни|запиши|експортирай|make|convert|turn|export|create)\b", re.IGNORECASE)
_TO_JSON_SOME = re.compile(r"\b(?:само|без|освен|където|които|който|чиито|групир\w*|по\s+\w+|ключ\w*|подреди\w*|сортир\w*|първ\w*|последн\w*|над|под|сбор\w*|"
                           r"only|without|except|where|group\w*|by|keyed|sort\w*|first|last|above|below|rename|преименувай|скрипт\w*|script|програма)\b", re.IGNORECASE)
_PLAIN_NUMBER = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?")


class CsvJsonCheck(_ListCheck):
    """„Направи от u.csv файл u.json — списък от обекти“. Жив qwen3:4b, 2027-01-02: в u.json беше само
    първият от двата реда и дори не в списък, а отговорът — „съдържа двата записа“, ok:true."""

    warn = CSV_JSON_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        names = list(dict.fromkeys(_FILE.findall(request or "")))
        kinds = [Path(n).suffix.lower() for n in names]
        said = request or ""
        for n in names:
            said = said.replace(n, " ")
        if sorted(kinds) != [".csv", ".json"] or not _TO_JSON.search(said) or _TO_JSON_SOME.search(said):
            return
        source, target = names[kinds.index(".csv")], names[kinds.index(".json")]
        if said and (request or "").index(source) > (request or "").index(target) and not re.search(rf"\b(?:от|from)\s+[`'\"„“]?{re.escape(source)}", request):
            return
        self._path = root / source
        rows = self._table(self._text())
        if len(rows) < 2 or (root / target).exists():
            return
        head = [c.strip() for c in rows[0]]
        as_number = [all(_PLAIN_NUMBER.fullmatch(r[i].strip()) for r in rows[1:]) for i in range(len(head))]
        self._typed = {h for h, n in zip(head, as_number, strict=True) if n and re.search(rf"(?<!\w){re.escape(h)}(?!\w)", said, re.IGNORECASE)} \
            if re.search(r"\bчисл[ао]\b|\bnumbers?\b", said, re.IGNORECASE) else set()
        self._rows = [{h: json.loads(c.strip()) if n else c.strip() for h, c, n in zip(head, r, as_number, strict=True)} for r in rows[1:]]
        self._path, self.name, self._from = root / target, target, source

    @staticmethod
    def _table(text: str) -> list[list[str]]:
        head = text.lstrip("\ufeff").split("\n", 1)[0]
        mark = max((",", ";", "\t"), key=head.count)
        try:
            rows = [r for r in csv.reader(io.StringIO(text.lstrip("\ufeff")), delimiter=mark) if any(c.strip() for c in r)]
        except csv.Error:
            return []
        good = rows and len(rows[0]) > 1 and len(set(rows[0])) == len(rows[0]) and all(c.strip() for c in rows[0]) and all(len(r) == len(rows[0]) for r in rows)
        return rows if good else []

    def hint(self) -> str:
        return ""

    def _ready(self, limit: int = _READY_LINES) -> str:
        return super()._ready(max(limit, 400)) if self._expected else ""

    def wrong(self) -> str:
        self._expected = []
        text = self._text() if self.name else ""
        if not text.strip():
            return ""                       # още не е писан: липсващия файл го следи claim_check
        try:
            now = json.loads(text)
            why = "" if isinstance(now, list) else "не е списък"
        except (ValueError, RecursionError):
            now, why = None, "не е валиден JSON"
        if isinstance(now, dict) and any(isinstance(v, list) for v in now.values()):
            return ""                       # {"users": [...]} — друга форма, но съзнателна
        if not why and len(now) != len(self._rows):
            why = f"има {len(now)} записа, а в {self._from} са {len(self._rows)}"
        if not why:
            for i, (have, want) in enumerate(zip(now, self._rows, strict=True), 1):
                if not isinstance(have, dict) or list(map(str, have.values())) != list(map(str, want.values())) and \
                        {str(k).lower(): str(v) for k, v in have.items()} != {k.lower(): str(v) for k, v in want.items()}:
                    why = f"запис {i} не е като реда в {self._from}"
                    break
                if texts := [k for k in self._typed if isinstance(have.get(k), str)]:
                    why = f"{', '.join(texts)} {'е' if len(texts) == 1 else 'са'} текст, а се искат числа"
                    break
        if not why:
            return ""
        self._expected = json.dumps(self._rows, ensure_ascii=False, indent=2).splitlines()
        return f"{self.name} — {why}"


_DATES_ASK = re.compile(r"(?=.*\b(?:дат(?:и|ите|ата|а)|dates?)\b)(?=.*\b(?:смени|промени|превърни|преобразувай|преобърни|направи|да\s+(?:са|бъдат|станат)|change|convert|make|format)\b)"
                        r".*?(?:(?P<iso>ГГГГ-ММ-ДД|YYYY-MM-DD|\bISO\b)|(?P<dot>ДД\.ММ\.ГГГГ|DD\.MM\.YYYY))", re.IGNORECASE | re.DOTALL)
_DOT_DATE = re.compile(r"(?<![\w.])(\d{1,2})\.(\d{1,2})\.(\d{4})(?![\w]|\.\d)")
_DASH_DATE = re.compile(r"(?<![\w-])(\d{4})-(\d{2})-(\d{2})(?![\w-])")


class DatesCheck(_ListCheck):
    """„Смени датите в p.csv във формат ГГГГ-ММ-ДД“ — колоната се преписва наум, ред по ред.
    Само между ДД.ММ.ГГГГ и ГГГГ-ММ-ДД: 03/04/2026 е две различни дати според държавата."""

    warn = DATES_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        asked = _DATES_ASK.fullmatch(request or "") or _DATES_ASK.match(request or "")
        names = list(dict.fromkeys(_FILE.findall((request or "").replace(asked["dot"] or " ", " ")))) if asked else []
        if not asked or len(names) != 1 or Path(names[0]).suffix.lower() not in (*_TYPES, ".json") \
                or only_some(request) or re.search(r"\b(?:само|освен|без|колона|функци\w*|only|except|function)\b|\d{1,4}[./-]\d", request, re.IGNORECASE):
            return
        self._path, self._iso = root / names[0], bool(asked["iso"])
        text = self._text()
        self._want = self._converted(text).splitlines()
        if self._want != text.splitlines():
            self.name = names[0]

    def _converted(self, text: str) -> str:
        def one(m: re.Match[str]) -> str:
            y, mo, d = (m[3], m[2], m[1]) if self._iso else (m[1], m[2], m[3])
            try:
                datetime.date(int(y), int(mo), int(d))
            except ValueError:
                return m[0]
            return f"{y}-{int(mo):02d}-{int(d):02d}" if self._iso else f"{int(d):02d}.{int(mo):02d}.{y}"
        return (_DOT_DATE if self._iso else _DASH_DATE).sub(one, text)

    def hint(self) -> str:
        return ""

    def _ready(self, limit: int = _READY_LINES) -> str:
        return super()._ready(max(limit, 200)) if self._expected else ""

    def wrong(self) -> str:
        self._expected = []
        now = [ln.rstrip() for ln in self._text().splitlines()] if self.name else []
        bad = [i for i, (a, b) in enumerate(itertools.zip_longest(now, [ln.rstrip() for ln in self._want], fillvalue=""), 1) if a != b] if now else []
        if not bad:
            return ""
        self._expected = self._want
        return f"{self.name} — датите още не са както се иска (ред {', '.join(map(str, bad[:8]))}{', …' if len(bad) > 8 else ''})"


_PAGE_TABLE_ASK = re.compile(r"(?=.*\b(?:таблица\w*|table)\b)(?=.*\b(?:покажи|сложи|добави|вмъкни|изведи|направи|show|add|put|insert|display|render)\b).*", re.IGNORECASE | re.DOTALL)


class PageTableCheck(_ListCheck):
    """„Покажи данните от c.csv като таблица в index.html“. Жив qwen3:4b, 2027-01-02: вярната таблица
    беше отказана, защото страницата не е четена, а после — „съдържа таблицата“, без да я запише пак."""

    warn = PAGE_TABLE_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__("", root)
        names = list(dict.fromkeys(_FILE.findall(request or "")))
        kinds = [Path(n).suffix.lower() for n in names]
        if sorted(kinds) not in ([".csv", ".html"], [".csv", ".htm"]) or not _PAGE_TABLE_ASK.fullmatch(request) \
                or re.search(r"\b(?:само|без|първ\w+|най-\w+|над|под|подреде\w*|сортир\w*|fetch|javascript|js|only|without|top|sorted|first)\b", request, re.IGNORECASE):
            return
        source, page = (names[0], names[1]) if kinds[0] == ".csv" else (names[1], names[0])
        self._path = root / source
        self._rows = CsvJsonCheck._table(self._text())
        self._path = root / page
        self._was = self._text()
        places = list(re.finditer(r"[ \t]*</(?:main|body)>", self._was, re.IGNORECASE))
        if not 2 <= len(self._rows) <= 100 or not places or re.search(r"<table\b", self._was, re.IGNORECASE):
            return
        self._at, self._from, self.name = places[0].start(), source, page

    def hint(self) -> str:
        return f"\n\n(Първо прочети {self._from} и {self.name}: таблицата се добавя в страницата, другото остава.)" if self.name else ""

    def _ready(self, limit: int = _READY_LINES) -> str:
        return super()._ready(max(limit, 600)) if self._expected else ""

    def wrong(self) -> str:
        self._expected = []
        text = self._text() if self.name else ""
        if not text or re.search(r"<script\b", text, re.IGNORECASE) and "<script" not in self._was.lower():
            return ""                       # таблицата може да се пълни от скрипт
        plain = html.unescape(re.sub(r"<[^>]+>", "\n", text))
        lost = [c.strip() for r in self._rows for c in r if c.strip() and c.strip() not in plain and c.strip().replace(".", ",") not in plain]
        if not lost and re.search(r"<table\b", text, re.IGNORECASE):
            return ""
        head, *rows = self._rows
        cells = [f"<tr>{''.join(f'<td>{html.escape(c.strip())}</td>' for c in r)}</tr>" for r in rows]
        table = ["<table>", f"  <thead><tr>{''.join(f'<th>{html.escape(c.strip())}</th>' for c in head)}</tr></thead>", "  <tbody>",
                 *(f"    {c}" for c in cells), "  </tbody>", "</table>"]
        self._expected = (self._was[:self._at] + "\n".join(table) + "\n" + self._was[self._at:]).splitlines()
        return f"{self.name} — " + (f"в таблицата липсват: {', '.join(lost[:6])}" if re.search(r"<table\b", text, re.IGNORECASE) else f"още няма таблица с данните от {self._from}")


CHECKS: tuple[type[_ListCheck], ...] = (DupCheck, SortCheck, ExtractCheck, KeyCheck, NumberCheck, SecretCheck, CommentCheck,
                                          TidyCheck, FileMoveCheck, ImportCheck, SectionCheck, SharedCheck,
                                          RowsCheck, PackagesCheck, AddCheck, MutatesCheck, ClassCheck,
                                         MoveDefCheck, PhoneCheck, ButtonCheck, PulledCheck, ConstCheck, CacheCheck, MenuCheck, IgnoreCheck, PercentCheck, StepCheck, RequiredCheck, DeleteCheck, ArgvCheck, CsvJsonCheck, DatesCheck,
                                          PageTableCheck)
