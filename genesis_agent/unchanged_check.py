"""Поискана е промяна в посочен файл, а накрая той е същият — и нищо друго не е правено.

Жив qwen3:4b, 2027-01-01: „размени колоните“, „направи първите букви главни“ и „номерирай
редовете“ — преписваше файла, какъвто си е, и казваше „готово“ (3 от 3, ok:true)."""
from __future__ import annotations

import ast
import os
import re
from pathlib import Path

from genesis_agent.tool_schemas import css_rules, whole_definition

WARNING = "⚠ Поискана е промяна, а файлът е същият"
_FILE = re.compile(r"(?<![\w./\\-])[\w./\\-]*\w\.\w{1,8}\b")
_CHANGE = re.compile(
    r"\b(?:смени|промени|замени|размени|номерирай|подреди|сортирай|добави|махни|премахни|изтрий|изчисти|поправи|оправи|"
    r"преименувай|пренапиши|вмъкни|увеличи|вдигни|свали|намали|закръгли|актуализирай|обнови|форматирай|"
    r"направи(?!\s+(?:\w+\s+){0,2}?(?:резюме|обобщение|анализ|преглед|ревю|списък|таблица|план|превод|копие|описание|"
    r"диаграма|сравнение|проверка))|"
    r"change|replace|swap|raise|increase|decrease|rename|add|remove|delete|fix|sort|update|rewrite|insert|convert|reorder)\b", re.IGNORECASE)
# Молба без заповед: „f в x.py гърми. Да работи и с едно име“, „total в cart.js да отчита qty“.
# Жив qwen3:4b, 2027-01-02: само прочете файла и каза „изпълнено и проверено“, ok:true.
_WISH = re.compile(
    r"(?:(?:^|[.!;:]\s+)(?:нека|да|let(?!\s+(?:me|us)\b)|make)|(?<=\w)\.\w{1,8}[`\"”“']?\s+(?:вече\s+)?(?:(?:трябва|нека)\s+)?(?:да|should|must))\s+(?:се\s+|го\s+|я\s+|ги\s+|it\s+)?"
    r"(?!не\b|not\b|(?:вид|разбер|разгледа|зна[мя]|каж|обясн|провер|прочет|покаж|намер|напиш|преглед|чет|пусн|изпълн|пробва|опиша|"
    r"see|know|look|read|explain|check|show|run|sure)\w*)\w+", re.IGNORECASE)
_NO_CHANGE = re.compile(
    r"^\s*(?:как|какво|каква|какъв|кое|коя|кой|кои|защо|колко|кога|къде|обясни|покажи|провери|прегледай|"
    r"what|how|why|which|where|who|when|explain|show|check|review)\b|\?\s*$|"
    r"\b(?:не\s+(?:го\s+|я\s+|ги\s+)?(?:променяй|пипай|записвай)|само\s+(?:обясни|покажи|кажи)|без\s+да\s+(?:променяш|пипаш|записваш)|"
    r"(?:do\s+not|don't)\s+(?:change|edit|modify|touch|write)|only\s+(?:explain|show|tell))\b", re.IGNORECASE)
# „Ако вече е въведен, уточнете…“ не е „вече е там“ (същия ден, „номерирай редовете“).
_ALREADY = re.compile(r"(?<!\bако\s)(?<!\bif\s)(?<!\bif it is\s)\b(?:вече|already)\b", re.IGNORECASE)
_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_COPY_OK = re.compile(r"\b(?:нов\w*|копи\w*|друг\w*|отдел\w*|new|copy|another|separate|backup)\b", re.IGNORECASE)
_HEAD = re.compile(r"\s*\[([A-Z_]+)")
_READS = frozenset({"READ_FILE", "LIST_DIR", "GLOB", "SEARCH_CODE", "REPO_MAP", "TASK_LIST", "TODO_WRITE"})

# Пробата на кода нищо не променя: „няма коментари“ + `print(c.f())` минаваше за свършена работа.
_TRIED = re.compile(r"""\s*\[RUN_CMD: python3? (?:-m pytest\b[^\n;&|>]*|-c "import (?!os\b|shutil\b|subprocess\b|sys\b|pathlib\b)\w+; print\([^\n;&|>]*\)")\]""")


class UnchangedCheck:
    """Дискът решава: команда, запис в друг файл или отказ от оператора изключват проверката."""

    def __init__(self, request: str, root: Path) -> None:
        self.name, self._nudged, self._worked, self._request = "", False, False, (request or "").strip()
        self._taken, self._copy = False, ""
        names = [n for n in dict.fromkeys(_FILE.findall(self._request)) if (root / n).is_file()]
        # „Защо total връща 5? Поправи го.“: въпросът е отпред, молбата — след него (жив qwen3:4b, 2027-01-01).
        asked = self._request.rpartition("? ")[2]
        if len(names) == 1 and (_CHANGE.search(asked) or _WISH.search(asked)) and not _NO_CHANGE.search(asked):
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
        if self._beside(result):
            return
        idle = head and (head[1] in _READS or head[1] in ("EDIT_FILE", "WRITE_FILE") and (
            "вече е във файла" in result or "❌" not in result and self._about(result)) or _TRIED.match(result))
        if not idle or "[SANDBOX" in result:
            self._worked = True

    def _beside(self, result: str) -> bool:
        """emp_modified.csv вместо emp.csv — копие, което никой не е искал (жив qwen3:4b, 2027-01-01)."""
        said = re.match(r"\s*\[WRITE_FILE: ([^\n]*?)\] ✓", result or "")
        if not self.name or not said or _COPY_OK.search(self._request):
            return False
        other = Path(said[1].replace("\\", "/"))
        if other.suffix.lower() != self._path.suffix.lower() or other.stem == self._path.stem or \
                self._path.stem.casefold() not in re.split(r"[_\-. ]", other.stem.casefold()) or other.name in self._request:
            return False
        self._copy = other.name
        return True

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

    def shown(self, reply: str) -> str:
        """Редакцията, ако отговорът показва новия вид на функция или CSS правило, но не го е пратил.

        Жив qwen3:4b, 2027-01-01, `area` във файл с 60 функции: „промяната е извършена:
        ```python def area…```“, а на „прати целия файл“ преписваше 180 реда над 144 s, до
        края на времето. Един блок, само неща, които файлът има; пише се по обичайния път."""
        blocks = re.findall(r"^```[\w-]*[ \t]*\n(.*?)^```", reply or "", re.DOTALL | re.MULTILINE)
        if self._taken or len(blocks) != 1 or not self._same(reply) or os.environ.get("GENESIS_LOCAL_ONLY") != "1":
            return ""
        block, source = blocks[0].strip("\n"), (self._before or b"").decode("utf-8", "replace").replace("\r\n", "\n")
        suffix = self._path.suffix.lower()
        if suffix == ".py":
            try:
                mine, theirs = ({n.name for n in ast.parse(t).body if isinstance(n, _DEFS)} for t in (block, source))
            except (SyntaxError, ValueError, RecursionError):
                return ""
            ready = bool(mine) and mine <= theirs and whole_definition(block, source) is not None
        else:
            ready = suffix in (".css", ".scss", ".less") and css_rules(block, source) is not None
        if not ready:
            return ""
        self._taken = True
        return f"[EDIT_FILE: {self.name}]\n{block}\n[END_EDIT]"

    def note(self) -> str:
        self._nudged = True
        if self._copy:
            return (f"[Система]: Записа {self._copy}, а заявката е за самия {self.name} — той е същият като в началото. Прати промененото "
                    f"съдържание в него:\n[WRITE_FILE: {self.name}]\n(съдържанието на {self._copy})\n[END_WRITE]")
        if (self._before or b"").count(b"\n") > 60:
            # Целият файл наново е минути на процесор; частта стига.
            whole = "функция" if self._path.suffix.lower() == ".py" else "част"
            return (f"[Система]: {self.name} е същият като в началото — нищо не е сменено. Заявката е: „{self._request[:400]}“. "
                    f"Прати само сменената {whole}, не целия файл:\n[EDIT_FILE: {self.name}]\n(точният стар текст)\n"
                    "---GENESIS-REPLACE-WITH---\n(новият текст)\n[END_EDIT]\n"
                    "Само ако наистина няма какво да се сменя, кажи защо.")
        return (f"[Система]: {self.name} е същият като в началото — нищо не е сменено. Заявката е: „{self._request[:400]}“. "
                f"Прати целия файл, както трябва да стане СЛЕД промяната:\n[WRITE_FILE: {self.name}]\n(новото съдържание)\n[END_WRITE]\n"
                "Само ако наистина няма какво да се сменя, кажи защо.")

    def warning(self, reply: str) -> str:
        return f"{WARNING}: {self.name}" if self._nudged and not _ALREADY.search(reply or "") and self._same(reply) else ""
