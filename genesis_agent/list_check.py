"""„Махни повтарящите се редове от X“ и „подреди редовете в X“: така ли е във файла.

Жив qwen3:4b, 2027-01-01, „без да гледаш големи и малки букви“: в names.txt останаха
„Ана“ и „ана“, а отговорът беше „задачата е изпълнена“ (2 от 2). Кои редове се
повтарят, се вижда от файла — казва се преди хода и се проверява след него.
Същия ден „подреди редовете по номера отпред“: прати файла, какъвто си беше, и прие
„вече е във файла“ за „вече са подредени“ — ok:true, нищо не е сменено."""
from __future__ import annotations

import re
from pathlib import Path

DUP_WARNING = "⚠ Повторенията не са махнати както трябва"
SORT_WARNING = "⚠ Редовете не са подредени както трябва"
_ASK = re.compile(r"\b(?:(?:пре)?махн\w*|изтри\w*|изчисти\w*|remove|delete|drop)\b[^.\n]{0,40}?"
                  r"\b(?:повтарящ\w*|повторени\w*|дублира\w*|дубликат\w*|duplicates?|duplicated|repeated)\b", re.IGNORECASE)
_ANY_CASE = re.compile(r"(?:големи\w*\s+(?:и|или)\s+малки|малки\w*\s+(?:и|или)\s+големи|главни\w*\s+(?:и|или)\s+малки|"
                       r"регистър|case[- ]?insensitive|ignor\w+\s+(?:the\s+)?case|regardless\s+of\s+case)", re.IGNORECASE)
_SAME_CASE = re.compile(r"\b(?:различни|различават|case[- ]sensitive)\b", re.IGNORECASE)
# Код, друг файл за резултата или повторение по колона не са „същият ред два пъти“.
_OTHER = re.compile(r"\b(?:функци\w*|скрипт\w*|програм\w*|напиши|направи|function|script|write|нов\w*\s+файл|new\s+file|"
                    r"колон\w*|поле\w*|column|field|еднакъв|еднаква|еднакви|същи[ят]\w*\s+(?!ред)\w+|by|по\s+(?!ред)\w+)\b",
                    re.IGNORECASE)
_FILE = re.compile(r"(?<![\w./\\-])[\w./\\-]*\w\.\w{1,8}\b")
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
_NUMBER = re.compile(r"\s*(?:[-*]\s+)?(-?\d+(?:[.,]\d+)?)")


class _ListCheck:
    """Файл с редове, за който от самата заявка се знае какъв трябва да стане."""

    warn = ""

    def __init__(self, request: str, root: Path) -> None:
        self.name, self._nudged = "", False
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

    def _lines(self) -> list[tuple[int, str]]:
        from genesis_agent import sandbox
        try:
            if not self._path.is_file() or self._path.stat().st_size > _MAX_BYTES or sandbox.file_secret_reason(self._path):
                return []
            text = self._path.read_text(encoding="utf-8")
        except (OSError, ValueError):
            return []
        return [(i, ln.strip()) for i, ln in enumerate(text.splitlines(), 1) if ln.strip()]

    def _shown(self) -> str:
        """Верните редове, ако са малко; иначе моделът си смята сам."""
        short = len(self._expected) <= _HINT_LINES and all(len(ln) <= 80 for ln in self._expected)
        return " | ".join(self._expected) if short else ""

    def wrong(self) -> str:
        """Какво не е наред във файла сега; "" — всичко е, както трябва."""
        said = self._wrong([ln for _, ln in self._lines()]) if self.name else []
        return f"{self.name} — {'; '.join(said)}" if said else ""

    def due(self) -> bool:
        return not self._nudged and bool(self.wrong())

    def note(self) -> str:
        self._nudged = True
        ready = ""
        if len(self._expected) <= _READY_LINES:
            ready = f" Прати точно това:\n[WRITE_FILE: {self.name}]\n" + "\n".join(self._expected) + "\n[END_WRITE]"
        return f"[Система]: {self.wrong()}. Заявката не е изпълнена — поправи файла СЕГА.{ready}"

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
        left = f" Остават: {shown}" if (shown := self._shown()) else ""
        return f"\n\n(Повторени редове в {self.name}: {rows}. Махни точно тях.{left})"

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
        shown = self._shown() if self.name else ""
        return f"\n\n({self.name} още не е подреден. Верният ред на редовете: {shown})" if shown else ""

    def _wrong(self, now: list[str]) -> list[str]:
        lost = [ln for ln in self._expected if ln not in now]
        keys = [self._key(ln) for ln in now]
        said = ["редовете не са подредени"] if keys != sorted(keys, reverse=self._down) else []
        return said + ([f"изчезна {', '.join(lost[:5])}"] if lost else [])
