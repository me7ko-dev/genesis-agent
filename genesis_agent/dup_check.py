"""„Махни повтарящите се редове от X“: останало ли е повторение, изгубено ли е нещо.

Жив qwen3:4b, 2027-01-01, „без да гледаш големи и малки букви“: в names.txt останаха
„Ана“ и „ана“, а отговорът беше „задачата е изпълнена“ (2 от 2). Кои редове се
повтарят, се вижда от файла — казва се преди хода и се проверява след него."""
from __future__ import annotations

import re
from pathlib import Path

WARNING = "⚠ Повторенията не са махнати както трябва"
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
_MAX_BYTES, _READY_LINES = 200_000, 60


class DupCheck:
    def __init__(self, request: str, root: Path) -> None:
        self.name, self._nudged = "", False
        request = request or ""
        names = list(dict.fromkeys(_FILE.findall(request)))
        if not _ASK.search(request) or _OTHER.search(request) or len(names) != 1:
            return
        self._path = root / names[0]
        self._fold = bool(_ANY_CASE.search(request)) and not _SAME_CASE.search(request)
        if self._path.suffix.lower() not in _TYPES or not (lines := self._lines()):
            return
        seen: set[str] = set()
        self._extra: list[tuple[int, str]] = []
        self._expected: list[str] = []
        for number, line in lines:
            if self._key(line) in seen:
                self._extra.append((number, line))
            else:
                seen.add(self._key(line))
                self._expected.append(line)
        if self._extra:
            self.name = names[0]

    def _lines(self) -> list[tuple[int, str]]:
        from genesis_agent import sandbox
        try:
            if not self._path.is_file() or self._path.stat().st_size > _MAX_BYTES or sandbox.file_secret_reason(self._path):
                return []
            text = self._path.read_text(encoding="utf-8")
        except (OSError, ValueError):
            return []
        return [(i, ln.strip()) for i, ln in enumerate(text.splitlines(), 1) if ln.strip()]

    def _key(self, line: str) -> str:
        return line.casefold() if self._fold else line

    def hint(self) -> str:
        """Преди хода, само за локален модел; "" — няма такава заявка или повторенията са много."""
        if not self.name or len(self._extra) > 20:
            return ""
        rows = ", ".join(f"ред {n} „{ln[:60]}“" for n, ln in self._extra)
        return f"\n\n(Повторени редове в {self.name}: {rows}. Махни точно тях, другите остават.)"

    def wrong(self) -> str:
        """Какво не е наред във файла сега; "" — всичко е, както трябва."""
        if not self.name:
            return ""
        now = [ln for _, ln in self._lines()]
        keys = [self._key(ln) for ln in now]
        twice = list(dict.fromkeys(ln for i, ln in enumerate(now) if keys[i] in keys[:i]))
        lost = [ln for ln in self._expected if self._key(ln) not in keys]
        said = [f"още се повтаря {', '.join(twice[:5])}"] if twice else []
        said += [f"изчезна {', '.join(lost[:5])}"] if lost else []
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
        return f"{WARNING}: {wrong}" if (wrong := self.wrong()) else ""
