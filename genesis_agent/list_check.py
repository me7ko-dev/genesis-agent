"""„Махни повтарящите се редове от X“ и „подреди редовете в X“: така ли е във файла.

Жив qwen3:4b, 2027-01-01, „без да гледаш големи и малки букви“: в names.txt останаха
„Ана“ и „ана“, а отговорът беше „задачата е изпълнена“ (2 от 2). Кои редове се
повтарят, се вижда от файла — казва се преди хода и се проверява след него.
Същия ден „подреди редовете по номера отпред“: прати файла, какъвто си беше, и прие
„вече е във файла“ за „вече са подредени“ — ok:true, нищо не е сменено. А „извади
всички ERROR редове от app.log в errors.txt“ записа само „Error lines from app.log:“."""
from __future__ import annotations

import ast
import io
import json
import os
import re
import sys
import tokenize
from collections.abc import Iterator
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
WARNINGS = (DUP_WARNING, SORT_WARNING, EXTRACT_WARNING, KEY_WARNING, NUMBER_WARNING, SECRET_WARNING, COMMENT_WARNING, TIDY_WARNING,
            MOVED_WARNING, IMPORT_WARNING, SECTION_WARNING, SHARED_WARNING,
            ROWS_WARNING, PACKAGES_WARNING, ADD_WARNING, MUTATES_WARNING, CLASS_WARNING)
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


class _ListCheck:
    """Файл с редове, за който от самата заявка се знае какъв трябва да стане."""

    warn = ""

    def __init__(self, request: str, root: Path) -> None:
        self.name, self._nudged, self._reminded = "", False, 0
        self._from, self._taken = "", False
        self._expected: list[str] = []
        names = list(dict.fromkeys(_FILE.findall(request or "")))
        if len(names) != 1:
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
        if len(names) != 1 or not _ADDS.match(request) or _ADD_CHANGES.search(request):
            return
        self._path = root / names[0]
        self._was = self._text().splitlines()
        if self._path.suffix.lower() in _TYPES - {".md"} and any(ln.strip() for ln in self._was):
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
        return f"{self.name} — при добавянето изчезнаха: " + " | ".join(ln.strip()[:60] for ln in gone[:8]) + (" | …" if len(gone) > 8 else "")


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


CHECKS: tuple[type[_ListCheck], ...] = (DupCheck, SortCheck, ExtractCheck, KeyCheck, NumberCheck, SecretCheck, CommentCheck,
                                          TidyCheck, FileMoveCheck, ImportCheck, SectionCheck, SharedCheck,
                                          RowsCheck, PackagesCheck, AddCheck, MutatesCheck, ClassCheck)
