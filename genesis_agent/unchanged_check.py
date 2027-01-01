"""Поискана е промяна в посочен файл, а накрая той е същият — и нищо друго не е правено.

Жив qwen3:4b, 2027-01-01: „размени колоните“, „направи първите букви главни“ и „номерирай
редовете“ — преписваше файла, какъвто си е, и казваше „готово“ (3 от 3, ok:true)."""
from __future__ import annotations

import os
import re
from pathlib import Path

WARNING = "⚠ Поискана е промяна, а файлът е същият"
_FILE = re.compile(r"(?<![\w./\\-])[\w./\\-]*\w\.\w{1,8}\b")
_CHANGE = re.compile(
    r"\b(?:смени|промени|замени|размени|номерирай|подреди|сортирай|добави|махни|премахни|изтрий|изчисти|поправи|оправи|"
    r"преименувай|пренапиши|вмъкни|увеличи|намали|закръгли|актуализирай|обнови|форматирай|"
    r"направи(?!\s+(?:\w+\s+){0,2}?(?:резюме|обобщение|анализ|преглед|ревю|списък|таблица|план|превод|копие|описание|"
    r"диаграма|сравнение|проверка))|"
    r"change|replace|swap|rename|add|remove|delete|fix|sort|update|rewrite|insert|convert|reorder)\b", re.IGNORECASE)
_NO_CHANGE = re.compile(
    r"^\s*(?:как|какво|каква|какъв|кое|коя|кой|кои|защо|колко|кога|къде|обясни|покажи|провери|прегледай|"
    r"what|how|why|which|where|who|when|explain|show|check|review)\b|\?\s*$|"
    r"\b(?:не\s+(?:го\s+|я\s+|ги\s+)?(?:променяй|пипай|записвай)|само\s+(?:обясни|покажи|кажи)|без\s+да\s+(?:променяш|пипаш|записваш)|"
    r"(?:do\s+not|don't)\s+(?:change|edit|modify|touch|write)|only\s+(?:explain|show|tell))\b", re.IGNORECASE)
# „Ако вече е въведен, уточнете…“ не е „вече е там“ (същия ден, „номерирай редовете“).
_ALREADY = re.compile(r"(?<!\bако\s)(?<!\bif\s)(?<!\bif it is\s)\b(?:вече|already)\b", re.IGNORECASE)
_HEAD = re.compile(r"\s*\[([A-Z_]+)")
_READS = frozenset({"READ_FILE", "LIST_DIR", "GLOB", "SEARCH_CODE", "REPO_MAP", "TASK_LIST", "TODO_WRITE"})


class UnchangedCheck:
    """Дискът решава: команда, запис в друг файл или отказ от оператора изключват проверката."""

    def __init__(self, request: str, root: Path) -> None:
        self.name, self._nudged, self._worked, self._request = "", False, False, (request or "").strip()
        names = [n for n in dict.fromkeys(_FILE.findall(self._request)) if (root / n).is_file()]
        if len(names) == 1 and _CHANGE.search(self._request) and not _NO_CHANGE.search(self._request):
            self._path = root / names[0]
            self._before = self._bytes()
            self.name = names[0] if self._before is not None else ""

    def _bytes(self) -> bytes | None:
        try:
            return self._path.read_bytes() if self._path.stat().st_size <= 5_000_000 else None
        except OSError:
            return None

    def observe(self, result: str) -> None:
        head = _HEAD.match(result or "")
        # И записът на самия файл: сменил ли го е, казва дискът.
        idle = head and (head[1] in _READS or head[1] in ("EDIT_FILE", "WRITE_FILE") and (
            "вече е във файла" in result or "❌" not in result and self._about(result)))
        if not idle or "[SANDBOX" in result:
            self._worked = True

    def _about(self, result: str) -> bool:
        said = re.match(r"\s*\[[A-Z_]+: ([^\n]*?)\]", result)
        if not self.name or not said:
            return False
        try:
            return (self._path.parent / said[1]).resolve() == self._path.resolve()
        except (OSError, ValueError):
            return False

    def _same(self, reply: str) -> bool:
        return bool(self.name) and not self._worked and not (reply or "").rstrip().endswith("?") and (self._bytes() or b"").rstrip() == (self._before or b"").rstrip()

    def due(self, reply: str, asked: bool = False) -> bool:
        """`asked` — друга проверка вече го е върнала в този ход; само малкият има нужда и от тази."""
        # „Вече е там“ от голям модел е честен отговор; малкият го казва и за старото съдържание.
        trusted = os.environ.get("GENESIS_LOCAL_ONLY") != "1" and (asked or _ALREADY.search(reply or ""))
        return not self._nudged and not trusted and self._same(reply)

    def note(self) -> str:
        self._nudged = True
        return (f"[Система]: {self.name} е същият като в началото — нищо не е сменено. Заявката е: „{self._request[:400]}“. "
                f"Прати целия файл, както трябва да стане СЛЕД промяната:\n[WRITE_FILE: {self.name}]\n(новото съдържание)\n[END_WRITE]\n"
                "Само ако наистина няма какво да се сменя, кажи защо.")

    def warning(self, reply: str) -> str:
        return f"{WARNING}: {self.name}" if self._nudged and not _ALREADY.search(reply or "") and self._same(reply) else ""
