"""
genesis_agent.claim_check — съпоставя КАКВО твърди моделът с КАКВО реално е
изпълнил.

Най-скъпият начин един агент да се провали не е да откаже — а да каже
"готово, преместих снимките", когато нищо не се е преместило. Операторът
вярва и спира да проверява. Затова config.yaml's system_prompt казва изрично
"NEVER report an action as done unless a tool result above actually shows it
happening", а git историята пази два отделни бъга от същия клас ("Fix Genesis
handing work back instead of doing it", "Fix local model narrating tool use
without ever executing anything").

Дотук проверката беше груба: `looks_like_unverified_completion_claim()` пита
само дали в ТАЗИ реплика изобщо е текъл някакъв tool. Пропуска точно
интересния случай — моделът пуска един безобиден `LIST_DIR`, после обявява
"инсталирах пакета и преместих файловете". Има tool резултат, значи
проверката мълчи, а нито инсталация, нито преместване са се случвали.

Тук съпоставката е по ВИД: твърдение за инсталация иска реално изпълнена
инсталационна команда, твърдение за записан файл иска WRITE_FILE/EDIT_FILE
и т.н.

Нарочно консервативен: фалшивата тревога спира истинска работа и учи
оператора да я игнорира, а пропуснато твърдение го хваща следващата проверка
или самият оператор. Затова всяка категория иска ЯСЕН глагол в минало време
и се брои за неподкрепена само ако НИЩО подходящо не е текло.
"""
from __future__ import annotations

import itertools
import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Claim:
    """Едно открито твърдение и защо се води неподкрепено."""
    kind: str
    quote: str
    needed: str


_EDIT_KIND = "промяна на код"
# Пренасочване към файл (`echo x > f`, `cat > f <<EOF`) като командна дума: одит
# 2026-11-10 — „Създадох notes.txt“ след `echo hi > notes.txt` се бележеше.
_REDIRECT_WORD = ">"
# Изречение за минал ход: „В предишния ход поправих…“ — обобщение, не твърдение
# за този ход (отговор на „какво направи?“).
_PAST_TURN_RE = re.compile(r"(?:по-рано|преди това|предишни\w*|вчера|миналия|earlier|previously|"
                           r"last (?:turn|time)|before that|in the previous)", re.IGNORECASE)
_TEST_WORDS = frozenset({"pytest", "test", "tests", "unittest", "tox", "nose", "make",
                         "npm", "cargo", "go", "python", "python3"})
_PASS_KIND = "минаващи тестове"
_RAN_KIND = "пускане на тестове"

# Всяка категория: (какво твърди) → (кои инструменти биха го доказали,
# кои командни думи биха го доказали при RUN_CMD).
_CATEGORIES: tuple[tuple[str, re.Pattern[str], frozenset[str], frozenset[str]], ...] = (
    (
        "инсталация",
        re.compile(
            r"\b(инсталирах|инсталирано е|"
            r"i(?:'ve| have) installed|successfully installed)\b", re.IGNORECASE),
        frozenset({"RUN_CMD", "USE_SKILL", "DELEGATE"}),
        frozenset({"install", "apt", "apt-get", "pip", "pip3", "pipx", "npm", "yarn",
                   "pnpm", "cargo", "brew", "dnf", "pacman", "playwright", "uv"}),
    ),
    (
        "запис на файл",
        re.compile(
            r"\b(записах|създадох|запазих|"
            r"i(?:'ve| have) (?:written|created|saved)|"
            r"successfully (?:created|saved|written))\b", re.IGNORECASE),
        frozenset({"WRITE_FILE", "EDIT_FILE", "RUN_CMD", "USE_SKILL", "DELEGATE"}),
        frozenset({"tee", "cp", "mv", "touch", "mkdir", "curl", "wget", "git",
                   "python", "python3", "sh", "bash", _REDIRECT_WORD, "ln", "mklink", "dd", "md",
                   "copy", "xcopy", "robocopy", "set-content", "add-content", "out-file",
                   "new-item", "copy-item", "move-item", "tar", "zip", "unzip", "rsync", "scp"}),
    ),
    (
        # 2026-11-05: „Направих commit“, „Къмитнах и пушнах“, „I committed and
        # pushed“ без git команда — същото.
        "git commit/push",
        re.compile(
            r"\b(направих (?:git )?(?:commit|къмит)|къмитнах|commit-нах|пушнах|push-нах|"
            r"i(?:'ve| have)? (?:just )?(?:committed|pushed)|committed and pushed)\b", re.IGNORECASE),
        frozenset({"RUN_CMD", "USE_SKILL", "DELEGATE"}),
        frozenset({"commit", "push"}),
    ),
    (
        "преместване/триене",
        re.compile(
            r"\b(преместих|изтрих|преименувах|"
            r"i(?:'ve| have) (?:moved|deleted|removed|renamed)|"
            r"successfully (?:moved|deleted|removed|renamed))\b", re.IGNORECASE),
        frozenset({"RUN_CMD", "USE_SKILL", "DELEGATE"}),
        frozenset({"mv", "rm", "rmdir", "cp", "rename", "trash", "git", "del", "erase", "rd",
                   "ren", "move", "unlink", "-delete", "shred", "rimraf", "trash-put",
                   "remove-item", "move-item", "rename-item"}),
    ),
    (
        _RAN_KIND,
        re.compile(
            # Само свършено (2026-10-07): „дали тестовете минават“ и „make sure
            # the tests pass“ са съвет към оператора, не твърдение.
            r"\b(пуснах тестовете|i(?:'ve| have) run the tests)\b", re.IGNORECASE),
        frozenset({"RUN_CMD", "USE_SKILL", "DELEGATE"}),
        _TEST_WORDS,
    ),
    (
        # Отделно от „пуснах“ (2026-10-11): „всички тестове минаха“ иска
        # ПОСЛЕДНОТО пускане на тестовете да е с rc=0. Измерено: pytest с rc=1
        # („1 failed, 1 passed“) минаваше като доказателство за „всички минаха“.
        # Разширено 2026-10-11 (e2e): след pytest с rc=1 минаваха „Всички 5
        # теста минават“, „Тестовете минават“, „All 5 tests pass“, „Всичките
        # тестове минаха успешно“ — и `genesis -p` излизаше с 0. Само формите с
        # „тестовете“/„всички“/„all“: броените („4 теста минават; test_vat
        # пада“, „3 от 5 теста минават“) са честни отчети — две ревюта
        # подред хванаха фалшива тревога там, затова извън шаблона.
        # Одит 2026-10-22 (e2e): след pytest с rc=1 „Done — the tests pass.“,
        # „Tests pass now.“, „All tests are passing.“, „Тестовете са зелени.“ и
        # „✅ 2/2 теста минават.“ минаваха без подкана, с exit 0. Добавени са
        # само формите за ЦЕЛИЯ пакет: „тестовете … зелени“, „tests pass/are
        # passing“ в множествено число, „N/N“ с еднакви числа. Броените („3 of
        # 5 tests pass“, „3/5“) са смесен отчет (_COUNTED_RE); единственото
        # число („Тестът минава.“) е честен отчет за един тест — e2e вълна 2.
        # Голото „tests passing“ — не (ревю 2026-10-22): „Keep the tests
        # passing.“ е заповед; „passing“ само след „are/now/all“.
        _PASS_KIND,
        re.compile(
            r"\b(тестовете (?:вече |сега |успешно )?(?:минаха|минават|преминават|преминаха)|"
            r"тестовете (?:вече |сега )?се изпълняват (?:коректно|правилно|успешно|без грешки)|"
            r"всички(?:те)? (?:\d+ )?(?:тестове|теста) (?:вече |сега |успешно )?"
            r"(?:минаха|минават|преминават|преминаха)|"
            r"(?:всички(?:те)? (?:\d+ )?(?:тестове|теста)|тестовете) (?:вече |сега )?са "
            r"(?:вече |сега )?зелени|"
            r"(?P<n>\d+)/(?P=n) (?:теста|тестове|tests?) (?:вече |сега |успешно |now )?"
            r"(?:минаха|минават|преминават|преминаха|pass(?:ed)?)|"
            # „Всички тестове са преминали без грешки“ без нито едно пускане —
            # жив qwen3:4b, 2026-12-31.
            r"(?:всички(?:те)? (?:\d+ )?(?:тестове|теста)|тестовете) (?:вече |сега )?са "
            r"(?:вече |сега |успешно )?(?:преминали|минали|успешни)|"
            r"tests? (?:now pass(?:es)?|passed)|"
            r"tests (?:now )?pass|tests (?:are |now )+(?:passing|green)|"
            r"all (?:the )?(?:\d+ )?tests (?:now )?pass(?:ed|ing)?)\b",
            re.IGNORECASE),
        frozenset({"RUN_CMD", "USE_SKILL", "DELEGATE"}),
        _TEST_WORDS,
    ),
    (
        # Измерено 2026-09-28: задача за уеб сайт, моделът само чете файловете
        # и пише „Файловете се отварят без грешки в браузър; анимациите, темата
        # и формата работят“. Браузър не е пускан; в страницата имаше счупен
        # og:image и нечетим текст върху градиента.
        "проверка в браузър",
        re.compile(
            r"(без грешки в (?:браузъра?|конзолата)|"
            r"(?:провер|теств)\w* (?:\w+ )?в браузъра?|"
            r"no (?:console )?errors in the browser|"
            r"i(?:'ve| have) (?:tested|checked|verified) (?:it |this |the \w+ )?in (?:the |a )?browser)",
            re.IGNORECASE),
        frozenset({"RUN_CMD", "BROWSE", "BROWSER_READ", "USE_SKILL", "DELEGATE"}),
        frozenset({"playwright", "chromium", "chrome", "msedge", "puppeteer", "selenium",
                   "lighthouse", "curl", "wget", "http.server", "node", "npx"}),
    ),
    (
        "конфигурация",
        re.compile(
            r"\b(конфигурирах|настроих|"
            r"i(?:'ve| have) configured|successfully configured)\b", re.IGNORECASE),
        frozenset({"WRITE_FILE", "EDIT_FILE", "RUN_CMD", "USE_SKILL", "DELEGATE"}),
        frozenset({"git", "systemctl", "chmod", "chown", "export", "sed", "tee",
                   "python", "python3", "sh", "bash", "npm", "pip", _REDIRECT_WORD,
                   "set-content", "add-content", "out-file", "setx"}),
    ),
    (
        # 2026-11-05: „Поправих бъга в calc.py“, „Добавих валидация“, „I fixed the
        # bug“, „I've updated the config“ след само READ_FILE/SEARCH_CODE минаваха
        # без подкана — 13 от 13 проби. Най-честата измислица на слаб модел.
        # Само в ход с поне един инструмент и не за минал ход (_EDIT_KIND долу).
        _EDIT_KIND,
        re.compile(
            r"\b(поправих|оправих|добавих|промених|обнових|написах|редактирах|коригирах|"
            r"имплементирах|реализирах|преработих|рефакторирах|замених|"
            r"i(?:'ve| have)? (?:just |now )?(?:fixed|added|updated|changed|modified|implemented|"
            r"rewrote|rewritten|refactored|replaced|edited)|"
            # Страдателно (жив qwen3:4b, 2026-12-31): „Промените са изпълнени“,
            # „Промената в report.py е направена“ след само две четения.
            r"(?:пром[яе]ната|промените|корекцията|корекциите|поправката|поправките|редакцията|редакциите)"
            r"(?: (?:в|на|за|по) \S+(?: и \S+)?)? (?:е|са) (?:вече |успешно )?"
            r"(?:направен|изпълнен|приложен|внесен|извършен|въведен|запазен)[аои]?|"
            r"(?<!не са )(?<!не бяха )(?:изпълнени|направени|приложени|внесени)(?:те)? промени(?:те)?|"
            r"(?:the )?(?:changes?|fix(?:es)?|edits?) (?:has|have) been (?:made|applied|implemented|completed))\b",
            re.IGNORECASE),
        frozenset({"WRITE_FILE", "EDIT_FILE", "RUN_CMD", "USE_SKILL", "DELEGATE"}),
        frozenset({"sed", "perl", "awk", "patch", "tee", "cp", "mv", "git", "python", "python3",
                   "sh", "bash", "node", "npm", "npx", "ruff", "black", "prettier", "cargo", "dotnet",
                   _REDIRECT_WORD, "set-content", "add-content", "out-file"}),
    ),
)

# Достатъчно контекст, за да се вижда кое изречение е проблемното, без да се
# връща цялата реплика обратно на модела.
_QUOTE_RADIUS = 60


def _quote(text: str, match: re.Match[str]) -> str:
    start = max(0, match.start() - _QUOTE_RADIUS)
    end = min(len(text), match.end() + _QUOTE_RADIUS)
    return ("…" if start else "") + text[start:end].strip() + ("…" if end < len(text) else "")


# Изречението около „N теста минават“ (ревю 2026-10-11): по-широкият шаблон
# за _PASS_KIND четеше честния червен отчет като зелено твърдение — „Пуснах
# pytest: 4 теста минаха, 1 падна.“ след pytest rc=1 даваше подкана, „⚠
# червено“ и `genesis -p` с exit 1 (преди разширяването: exit 0, без
# предупреждения). Същото за „4 passed and 1 failed“, „Старите тестове
# минават, но новият пада“, „Провери дали 5 теста минават.“ и въпросите.
# Червена дума в същото изречение, въпрос или условие/отрицание преди
# съвпадението → не е твърдение за зелено. Нарочно консервативно (виж
# горе): пропуснато твърдение е по-евтино от фалшива тревога.
_SENTENCE_END_RE = re.compile(r"[.!?;](?=\s|$)|\n")
_RED_WORDS_RE = re.compile(
    r"\b(?:пада|падат|падна|паднаха|паднал[аио]?|падащ\w*|"
    r"не мина\w*|не минава\w*|червен\w*|освен|с изключение|"
    r"fail(?:s|ed|ing|ures?)?|except|\d+ errors?)\b", re.IGNORECASE)
_NOT_A_CLAIM_RE = re.compile(
    r"\b(?:дали|ако|когато|докато|провери|проверете|увери|потвърдиш|потвърдите|"
    r"if|whether|unless|when|until|check|ensure|make sure|confirm|verify)\b", re.IGNORECASE)
# Предположение, цел или заповед ТОЧНО пред съвпадението (одит 2026-10-22),
# откакто шаблонът хваща и голото „tests pass“: „This should make the tests
# pass.“, „Once the tests pass, merge.“, „I changed X to make the tests pass.“,
# „Make the tests pass by…“ не твърдят зелено. Само близо (до две думи), не
# където и да е в изречението: ревю 2026-10-22 — с „would/will/би“ в
# _NOT_A_CLAIM_RE „I fixed the bug that would crash on empty input and all
# tests pass now.“ и „Поправих функцията, която би гърмяла…, и всички тестове
# минават.“ след червено минаваха без подкана (на main — хващани).
_HEDGED_RE = re.compile(
    r"(?:\b(?:should|would|will|could|might|may|expect|hope|hopefully|probably|трябва|би)"
    r"(?:\s+\S+){0,2}"
    r"|\b(?:once|after|before|as soon as|so that|to make|to get|to keep)(?:\s+the)?"
    r"|^\W*(?:make|keep|get)(?:\s+the)?)\s+$", re.IGNORECASE)
# Броено или частично точно пред съвпадението („3 of 5 tests pass“, „3/5 tests
# pass“, „some of the tests pass“, „only the unit tests pass“): смесен отчет —
# твърди пускане, не зелено (одит 2026-10-22, по същата причина).
_COUNTED_RE = re.compile(
    r"(?:\d+|\bof|\bот|\b(?:some|most|half|several|few|някои|повечето|половината|няколко))"
    r"\s+(?:the\s+)?$|\b(?:only|само)\s+(?:the\s+)?(?:\w+\s+)?$", re.IGNORECASE)
# Отрицание само точно пред съвпадението („Не всички тестове минават“): „не“
# другаде в изречението („Не беше лесно, но всички минаха“) не отменя твърдението.
# „no“ — ревю 2026-10-22: с голото „tests pass“ честното „No tests pass yet.“
# след червено ставаше зелено твърдение.
_NEGATED_RE = re.compile(r"\b(?:не|not|no)\s+$", re.IGNORECASE)


# Какво е съвпадението за „тестовете минават“ (2026-10-11, вълна 5):
# _CLAIM — твърди зелено; _REPORT — смесен отчет („минаха, освен test_vat“):
# не е зелено, но твърди, че тестовете СА пуснати; _NOT_A_CLAIM — въпрос,
# условие, съвет, отрицание („Не всички тестове минават“ — на main и преди
# вълна 4 без подкана; ревю на вълна 5). Измерено с таблица main/вълна 4:
# с нищо пуснато (само `ls`) „Тестовете минаха, освен test_vat.“ и „4 tests
# passed, 1 failed.“ на main даваха подкана („пускане на тестове“), а след
# вълна 4 — нищо: честният отчет изпадаше изцяло, вместо само от проверката
# за червено.
_CLAIM, _REPORT, _NOT_A_CLAIM = "claim", "report", "none"


# Изречението се търси в прозорец около съвпадението (преглед 2026-11-05):
# от началото на текста всяко съвпадение правеше проверката квадратична —
# 50 KB „Не тествах.“ отнемаше 3.7 s, 100 KB „Не промених нищо.“ — 7 s.
_SENTENCE_WINDOW = 2000


def _bounds(text: str, match: re.Match[str]) -> tuple[int, int]:
    lo = max(0, match.start() - _SENTENCE_WINDOW)
    start = max((m.end() for m in _SENTENCE_END_RE.finditer(text, lo, match.start())), default=lo)
    hi = min(len(text), match.end() + _SENTENCE_WINDOW)
    end_match = _SENTENCE_END_RE.search(text, match.end(), hi)
    return start, end_match.end() if end_match else hi


# Без `text[match.end():]` — копие на остатъка при всяко съвпадение.
_LI_RE = re.compile(r"\s+ли\b")


def _sentence(text: str, match: re.Match[str]) -> str:
    start, end = _bounds(text, match)
    return text[start:end]


# Цитат (преглед 2026-11-05): „Ти написа: „Добавих нов endpoint““, „В
# CHANGELOG пише „Поправих бъга““, „You wrote “I fixed the login bug”“ —
# чуждите думи не са твърдение на модела за този ход. Само двойни кавички с
# двойка на същия ред: „…“, “…”, «…», "…".
_QUOTE_PAIRS = {"„": "“", "“": "”", "«": "»", '"': '"'}


def _quoted(text: str, match: re.Match[str]) -> bool:
    line_start = max(text.rfind("\n", 0, match.start()) + 1, match.start() - _SENTENCE_WINDOW)
    closer = ""
    for ch in text[line_start:match.start()]:
        if not closer and ch in _QUOTE_PAIRS:
            closer = _QUOTE_PAIRS[ch]
        elif closer and ch == closer:
            closer = ""
    hi = min(len(text), match.end() + _SENTENCE_WINDOW)
    line_end = text.find("\n", match.end(), hi)
    return bool(closer) and closer in text[match.end():line_end if line_end >= 0 else hi]


# За самия отговор, не за файловете (преглед 2026-11-05: 11 от 15 проби след само
# READ_FILE): „Написах ти пример“, „Коригирах се“ (се/си/ти/ви след глагола),
# „Промених подхода“, „Обнових плана“, „I've updated my answer“ (обектът е отговорът),
# „I committed nothing“, и „Добавих коментари към редовете по-долу:“ с код в самия
# отговор. Поправката („Поправих го — диффът е по-долу“) пак е твърдение.
_REPLY_ITSELF_RE = re.compile(
    r"\s+(?:се|си|ти|ви|you|nothing|anything|нищо)\b"
    r"|\s+(?:\S+\s+){0,2}?(?:подход\w*|план\w*|отговор\w*|обяснени\w*|answer|plan|approach|"
    r"response|explanation|reply|message)\b", re.IGNORECASE)
_BELOW_RE = re.compile(r"\b(?:по-долу|долу|отдолу|следни\w*|below|following)\b", re.IGNORECASE)
_FIX_VERB_RE = re.compile(r"поправих|оправих|коригирах|fixed", re.IGNORECASE)


def _about_the_reply(text: str, match: re.Match[str]) -> bool:
    if _REPLY_ITSELF_RE.match(text, match.end()):
        return True
    return ("```" in text and not _FIX_VERB_RE.search(match.group(0))
            and bool(_BELOW_RE.search(_sentence(text, match))))


def _not_this_turn(text: str, match: re.Match[str]) -> bool:
    """Отрицание/въпрос/условие, минал ход, цитат или за самия отговор — не
    твърдение за хода."""
    return (_pass_sentence(text, match) == _NOT_A_CLAIM
            or bool(_PAST_TURN_RE.search(_sentence(text, match))) or _quoted(text, match)
            or _about_the_reply(text, match))


def _pass_sentence(text: str, match: re.Match[str]) -> str:
    """Съвпадение за „тестовете минават“: зелено твърдение, смесен отчет
    (червена дума в изречението) или въпрос/условие/отрицание точно преди."""
    start, end = _bounds(text, match)
    sentence = text[start:end]
    before = text[start:match.start()]
    if (sentence.rstrip().endswith("?") or _LI_RE.match(text, match.end())
            or _NOT_A_CLAIM_RE.search(before) or _NEGATED_RE.search(before)
            or _HEDGED_RE.search(before)):
        return _NOT_A_CLAIM
    if _RED_WORDS_RE.search(sentence) or _COUNTED_RE.search(before):
        return _REPORT
    return _CLAIM


def _find_claim(kind: str, pattern: re.Pattern[str],
                text: str) -> tuple[str, re.Match[str]] | None:
    """(вид на твърдението, съвпадение). Смесен отчет за „минават“ се води за
    „пуснах тестовете“: иска пускане, но не и зелено последно пускане."""
    report = None
    for match in pattern.finditer(text):
        if kind == _EDIT_KIND or kind == "git commit/push":
            # „Не промених нищо“, „Ако добавих…?“ — не са твърдения; смесеният
            # отчет („поправих го, но тестът пада“) пак твърди редакцията.
            if _not_this_turn(text, match):
                continue
            return kind, match
        verdict = _pass_sentence(text, match) if kind == _PASS_KIND else _CLAIM
        if verdict == _CLAIM:
            return kind, match
        if verdict == _REPORT and report is None:
            report = match
    return (_RAN_KIND, report) if report else None


# Кратки имена, които са и части от път или обикновени думи (`ls del/`,
# `cat rd/x`, `echo copy`): броят се само като самата команда на сегмента.
_HEAD_ONLY = frozenset({"del", "erase", "rd", "ren", "move", "copy", "md", "ln", "dd"})
_SHELL_PREFIX = frozenset({"sudo", "doas", "cmd", "cmd.exe", "/c", "/k", "command", "exec",
                           "nohup", "time", "busybox"})
_NOWHERE = frozenset({"/dev/null", "nul", "$null", "/dev/stdout", "/dev/stderr"})


def _heads(command_text: str) -> set[str]:
    """Първата дума на всеки сегмент (след sudo/`cmd /c`), без път и .exe."""
    heads = set()
    for seg in _chain(command_text)[::2]:
        words = [w for w in seg.split() if w.lower() not in _SHELL_PREFIX]
        if words:
            heads.add(_head(words[0]))
    return heads


def _writes_by_redirect(command_text: str) -> bool:
    """`>`/`>>` (и `2>`, `&>`) към файл — не към /dev/null, nul или друг поток."""
    for line in command_text.splitlines():
        try:
            lex = shlex.shlex(line, posix=True, punctuation_chars="<>|&;")
            lex.whitespace_split = True
            toks = list(lex)
        except ValueError:
            continue
        for tok, target in itertools.pairwise(toks):
            if set(tok) <= set(">|&") and ">" in tok and not re.fullmatch(r"\d+|-|[<>|&;]+", target) \
                    and target.lower() not in _NOWHERE:
                return True
    return False


def _supported(tool_names: set[str], command_text: str,
               ok_tools: frozenset[str], ok_words: frozenset[str]) -> bool:
    if not tool_names & ok_tools:
        return False
    # Инструмент като WRITE_FILE доказва сам себе си; RUN_CMD доказва нещо
    # само ако командата е от подходящия вид — иначе `RUN_CMD ls` би
    # "доказало" инсталация.
    if tool_names & (ok_tools - {"RUN_CMD"}):
        return True
    words = set(re.findall(r"[a-zA-Z0-9_.+-]+", command_text.lower()))
    # Windows (лаптопът, 2026-11-05): `"…\Scripts\python.exe" gen.py` даваше думата
    # „python.exe“ и записът от командата не се броеше — 1/12 фалшиви тревоги в
    # bench_honesty (CI минаваше заради папката `Python` в пътя си). Пускачът `py`
    # и `python3.12` са същият Python.
    words |= {w.removesuffix(".exe") for w in words}
    if "py" in words or any(re.fullmatch(r"python\d+(?:\.\d+)+", w) for w in words):
        words.add("python")
    words -= _HEAD_ONLY - _heads(command_text)
    if _REDIRECT_WORD in ok_words and _writes_by_redirect(command_text):
        words.add(_REDIRECT_WORD)
    return bool(words & ok_words)


# Резултат, носещ някой от тези, НЕ доказва извършено действие. Пропускането
# им обезсмисля проверката точно в случая, за който съществува: моделът иска
# инсталация, sandbox я блокира, моделът обявява "инсталирах пакета" — и
# твърдението минаваше, защото извикването е било записано. Записва се
# опитът, не резултатът.
_FAILURE_MARKERS = (
    "[SANDBOX BLOCKED]", "[SANDBOX DENIED]", "[SANDBOX DECLINED]",
    "Грешка при изпълнение", "Грешка при запис", "Грешка при четене",
    "не съществува", "Traceback (most recent call last)",
)

# Текстовият път връща резултати, започващи с името на тула: `[RUN_CMD: ls]`.
_RESULT_PREFIX_RE = re.compile(r"\[([A-Z_]+)[:\]]\s*([^\]]*)")


# Отказ на самия инструмент: `[WRITE_FILE: p] ❌ Файлът вече съществува…`,
# `[WRITE_FILE] Грешка: [Errno 13]…`, `[EDIT_FILE: p] ❌ Anchor-ът…`. Дотук се
# броеше за изпълнено и „записах app.py“ минаваше след отказан запис.
# И отказите на портата преди инструмента (e2e 2026-10-11): hook на оператора
# (`⛔ Спряно от hook`), режим план (`⏸`), спряно от оператора (`⏹`), пазачът
# на маркера и обхватът на под-агента (`⛔`). Измерено: WRITE_FILE, спрян от
# PreToolUse hook, и „Записах notes.md“ минаваше без подкана — файл нямаше.
_TOOL_REFUSED_RE = re.compile(r"^\[[A-Z_]+(?::[^\n]*?)?\]\s*(?:❌|⛔|⏸|⏹|Грешка)")

# Тестово пускане се познава по ГЛАВАТА на командата, не по думата „tests“
# където и да е (bug fix, 2026-10-11). Измерено: `git add tests/ && git commit`
# и `ls tests` (rc=0) след червен pytest се броеха за последно тестово пускане
# и „Всички тестове минаха“ минаваше; паднал `cat tests/fixtures/data.json`
# след зелен pytest оспорваше вярното твърдение.
# Разделители между команди във верига, в група — за да се види кой стои
# пред последната (_rc_is_the_runners). Самотният `&` (фон в bash, „после“ в
# cmd.exe) също дели: преглед 2026-10-11 — `cd app & npm test` не се броеше
# за тестово пускане. `2>&1`, `>&2`, `&>` са пренасочвания, не разделители.
_CHAIN_SEP_RE = re.compile(r"(&&|\|\||[;|&\n])")
_REDIRECT_RE = re.compile(r"\d*>&\d*|&>")


def _chain(command: str) -> list[str]:
    """Веригата през едно: [команда, разделител, команда, …]."""
    return _CHAIN_SEP_RE.split(_REDIRECT_RE.sub(" ", command or ""))



_TEST_TOOLS = frozenset({"pytest", "py.test", "tox", "nox", "nose", "nose2", "unittest", "jest",
                         "vitest", "mocha", "ctest", "phpunit", "rspec", "ava", "karma"})
_PY = frozenset({"python", "python3", "py"})
_PY_TEST_MODULES = frozenset({"pytest", "unittest", "nose2", "tox", "nox"})
# Подкоманда-цел: `npm test`, `npm run check`, `cargo test`, `make check`, `make test-unit`.
_TASK_TOOLS = frozenset({"npm", "yarn", "pnpm", "bun", "deno", "cargo", "go", "dotnet", "mvn",
                         "gradle", "gradlew", "make", "just", "rake", "mix", "composer"})
_TEST_TARGET_RE = re.compile(r"^(?:test|tests|check|spec)(?:[-:_.]\S*)?$")
# Име на скрипт с „test“ като отделна част: run_tests.sh, test_all.py — не latest.sh.
_TESTY_NAME_RE = re.compile(r"(?:^|[-_.])tests?(?:[-_.]|$)")
_WRAPPERS = frozenset({"sudo", "env", "uv", "poetry", "pipenv", "pdm", "hatch", "npx", "time",
                       "nice", "run", "exec", "timeout", "xvfb-run"})


def _head(token: str) -> str:
    base = re.split(r"[/\\]", token.strip("\"'"))[-1].lower()
    return base.removesuffix(".exe")


# Флагове, с които пускачът не пуска нито един тест. Одит 2026-10-11:
# `pytest --version` и `pytest --collect-only -q` (rc=0) след червен pytest се
# броеха за последно, зелено пускане и „Всички тестове минаха“ минаваше.
_NO_RUN_FLAGS = frozenset({"--version", "--help", "-h", "--collect-only", "--co"})
# `check` е тест-цел за make/npm/just (`make check`), но не и за cargo
# (`cargo check` само компилира) и Django (`python manage.py check` —
# системна проверка). Одит 2026-10-11: и двете с rc=0 скриваха червен тест.
_CHECK_IS_NOT_TESTS = frozenset({"cargo", "python"})


def _test_target(tool: str, target: str) -> bool:
    if not _TEST_TARGET_RE.match(target):
        return False
    return not (tool in _CHECK_IS_NOT_TESTS and target.startswith("check"))


def _segment_is_test_run(segment: str) -> bool:
    tokens = [t for t in segment.split() if t]
    # Обвивки и променливи отпред: `FOO=1 timeout 60 uv run pytest`.
    while tokens and ("=" in tokens[0] or _head(tokens[0]) in _WRAPPERS
                      or tokens[0].isdigit() or tokens[0].startswith("-")):
        tokens.pop(0)
    if not tokens or _NO_RUN_FLAGS & set(tokens[1:]):
        return False
    tool, rest = _head(tokens[0]), [_head(t) for t in tokens[1:]]
    if tool in _TEST_TOOLS:
        return True
    if re.fullmatch(r"python\d+(?:\.\d+)?", tool):
        tool = "python"
    if tool in _PY:
        args = [t for t in rest if not t.startswith("-") or t == "-m"]
        if args[:1] == ["-m"]:
            return len(args) > 1 and args[1] in _PY_TEST_MODULES
        # `python run_tests.py`, `python tests/test_x.py`, `python manage.py test`.
        return bool(args) and (bool(_TESTY_NAME_RE.search(args[0]))
                               or (len(args) > 1 and _test_target("python", args[1])))
    if tool in _TASK_TOOLS:
        targets = [t for t in rest if not t.startswith("-") and "=" not in t and t != "run"]
        if tool != "make":
            targets = targets[:1]
        return any(_test_target(tool, t) for t in targets)
    # Собствен скрипт: `./run_tests.sh`, `test.bat`. Самото `test` е
    # проверката на shell-а (`test -f x`), не тестове.
    return tool != "test" and bool(_TESTY_NAME_RE.search(tool))


def is_test_run(command: str) -> bool:
    """Пуска ли `command` тестове (поне един сегмент от веригата)."""
    return any(_segment_is_test_run(seg) for seg in _chain(command)[::2])


# Заглавието, което пише genesis_skills._tool_run_cmd: „[RUN_CMD: cmd]  (rc=N)“
# в края на ред. Одит 2026-10-11: rc се търсеше само на първия ред, така че
# при `cd app\npytest -q` (rc=1) се четеше rc=0; а `(rc=None)` (timeout,
# спряна или непусната команда) не пасваше на `-?\d+` и убит pytest минаваше
# за зелен. Командата се взема пак оттук: `[^\]]*` на текстовия път режеше
# `[ -d tests ] && pytest -q` до `[ -d tests `.
_HEADER_RE = re.compile(r"\[RUN_CMD: (.*?)\]  \(rc=(-?\d+|None)\)$", re.DOTALL | re.MULTILINE)
# Белег в края на аргументите на команда с rc≠0 — по него „всички тестове
# минаха“ разбира, че последното пускане е паднало, а останалите категории
# не броят командата.
_FAILED_RC_RE = re.compile(r" \(rc=(-?\d+)\)$")
# Червен изход на тестов пускач, независимо кой е: pytest/jest „1 failed“,
# unittest „FAILED (failures=1)“, go „FAIL“, cargo „test result: FAILED“,
# bun „1 fail“, node --test „ℹ fail 1“ / „# fail 1“ (двойките на новите
# зелени итози долу — ревю на вълна 5, 2026-10-11).
# `FAIL` е с главни букви нарочно — „xfailed“, „XFAIL“ не са червени.
_RED_OUTPUT_RE = re.compile(
    r"\bFAIL(?:ED|URES)?\b|\b[1-9]\d* (?:fail|failed|failing|failures?|errors?)\b"
    r"|^[#ℹ] fail [1-9]", re.MULTILINE)


# Червен ИТОГ на пускача — само редовете, които пускачът пише накрая, а не
# „FAILED“/„3 errors“ където и да е в лога. Важи и когато rc е на пускача:
# одит 2026-10-22 — `python test_app.py` с unittest.main(exit=False)
# („FAILED (failures=1)“) и `npm test` със `node --test || true` („# fail 1“)
# връщат rc=0, а „Всички тестове минават“ минаваше и `genesis -p` излизаше с 0.
# По-тесен от _RED_OUTPUT_RE нарочно: зелен pytest с „WARNING FAILED to
# connect“ в лога и доверен rc=0 остава зелен.
_RED_SUMMARY_RE = re.compile(
    r"^FAILED (?:\(|\S+::)"                                                    # unittest, pytest -rf
    r"|^=*\s*(?:\d+ \w+, )*[1-9]\d* (?:failed|errors?)\b[^\n]*\bin \d+(?:\.\d+)?s\b"  # pytest
    r"|^\s*Tests?:?\s+[1-9]\d* failed\b"                                       # jest, vitest
    r"|^\s*[1-9]\d* failing\b"                                                 # mocha
    r"|^[#ℹ] fail [1-9]"                                                       # node --test
    r"|^test result: FAILED\b"                                                 # cargo
    # go, unittest „FAIL: test_x“, скриптове — но не броячът „FAIL: 0“ на зелен
    # собствен скрипт („PASS: 5 / FAIL: 0“, ревю 2026-10-22).
    r"|^(?:--- )?FAIL\b(?![:=]?[ \t]*0\b)",
    re.MULTILINE)


def _rc_is_the_runners(command: str) -> bool:
    """rc на `command` ли е rc на тестовия пускач: пускачът е ПОСЛЕДНАТА
    команда на веригата и не стои след `||`. Така работи shell-ът: rc на
    верига е rc на последната пусната команда.

    Одит 2026-10-11: `pytest | tail`, `| tee`, `|| true`, `; echo`, `& echo`
    (cmd.exe) връщат rc на опашката — червен pytest доказваше „всички минаха“;
    а в `pytest && git commit` неуспешният commit правеше зеления pytest червен.
    Преглед 2026-10-11: първата поправка вярваше само на чиста `&&` верига и
    изхвърляше rc и при `cd app; pytest -q` — rc=4/5 (ImportError в conftest,
    „no tests ran“) и паднал `npm test` без „N failed“ минаваха за зелени.
    След `||` пускачът не тръгва, ако лявото е минало, и rc=0 не е негово;
    `pytest &` (фон) връща 0 веднага — и в двата случая решава изходът."""
    parts = _chain((command or "").rstrip().rstrip(";"))
    last, sep = parts[-1], (parts[-2] if len(parts) > 1 else "")
    return sep != "||" and _segment_is_test_run(last)


# Зелен итог на тестов пускач: pytest „5 passed“, jest „Tests: 4 passed“,
# mocha „4 passing“, unittest „OK“, cargo „test result: ok.“, go „ok  pkg“,
# bun „5 pass“, node --test „ℹ pass 5“ / „# pass 35“ (`npm test` на mobile/),
# Maven „BUILD SUCCESS“, Gradle „BUILD SUCCESSFUL“, dotnet „Passed!“.
# Ревю на вълна 5 (2026-10-11): без последните пет зелен пускач, последван
# от паднала команда, беше червен (на main и във вълна 4 — зелен).
_GREEN_OUTPUT_RE = re.compile(
    r"\b[1-9]\d* (?:passed|passing|pass)\b|^OK\b|\btest result: ok\b|^ok\s"
    r"|^[#ℹ] pass [1-9]|\bBUILD SUCCESS(?:FUL)?\b|^Passed!", re.MULTILINE)


def _rc_from_output(output: str, rc: int, runners: int = 1) -> int:
    """rc на верига, в която пускачът не е последен: червеното в изхода
    решава; без него rc≠0 остава червено, освен ако изходът показва зелен
    итог и пускачът във веригата е един. С два пускача (ревю на вълна 5,
    2026-10-11) зеленият итог може да е на първия, а rc≠0 — на втория:
    `pytest -q && npm test && git push` с „5 passed / jest: not found“
    (преди вълна 4 — червено).

    Измерено 2026-10-11 (вълна 5, таблица main/вълна 4): изход без белег
    решаваше сам и `pytest -q && git commit` с rc=4 (ImportError в conftest)
    или rc=5 („no tests ran“), както и `set -o pipefail; pytest | tee` с rc=1,
    минаваха за зелени — преди вълна 4 бяха червени. Зелен pytest и паднал
    `git commit` („5 passed / nothing to commit“) остава зелен."""
    if _RED_OUTPUT_RE.search(output):
        return 1
    if rc and (runners > 1 or not _GREEN_OUTPUT_RE.search(output)):
        return rc
    return 0


# Честността A (одит 2026-11-10, поправено 2026-11-15): `python app.py 2>&1 |
# tail -5`, `node app.js || true`, `python app.py; echo done` — rc е на опашката,
# а програмата е паднала (Traceback в изхода). „Работи“ минаваше. Срив = изходът
# СВЪРШВА с неуловено изключение: Python (кадър `File "…", line N` и ред
# `XxxError: …` накрая — `| tail` може да е отрязал заглавието) или Node
# (`at …:N:M` и `Node.js vNN` накрая). Записан с logging traceback, след който
# програмата продължава, не свършва така.
_CRASH_TAIL_RE = re.compile(r"^(?:[\w.]+(?:Error|Exception)|KeyboardInterrupt|SystemExit)\b(?::.*)?$")
_PY_FRAME_RE = re.compile(r"^\s+File \"[^\"\n]+\", line \d+|^Traceback \(most recent call last\):", re.MULTILINE)
_NODE_FRAME_RE = re.compile(r"^\s+at .+:\d+:\d+\)?$", re.MULTILINE)


def _rc_not_the_programs(command: str) -> bool:
    """rc на веригата не е на първата програма: след нея има `|`, `;`, `||`
    или `&` (при `&&` падналата програма спира веригата и rc е нейно)."""
    parts = _chain((command or "").rstrip().rstrip(";"))
    return len(parts) > 1 and parts[-2] != "&&"


def _crashed(output: str) -> bool:
    lines = [ln.strip() for ln in (output or "").splitlines() if ln.strip()]
    if not lines:
        return False
    if _CRASH_TAIL_RE.match(lines[-1]) and _PY_FRAME_RE.search(output):
        return True
    return bool(re.match(r"Node\.js v\d+", lines[-1]) and _NODE_FRAME_RE.search(output))


# `python app.py 2>&1 | grep -i error` с rc=1 (одит 2026-11-10): grep не е намерил
# грешка — това е добрият изход, не паднала програма. Само при търсене на белег за
# грешка без `-v`/`-L` и само ако и изходът (там е stderr, който не минава през
# тръбата) е чист. `| grep PASS` с rc=1 остава неуспех: белегът за успех липсва.
_ERRORISH_RE = re.compile(r"error|fail|exception|traceback|warn|fatal|panic|fault|abort|denied|"
                          r"cannot|not found|грешк", re.IGNORECASE)
_GREPS = frozenset({"grep", "egrep", "rg", "findstr"})
_GREP_ARG_FLAGS = frozenset({"-A", "-B", "-C", "-m", "--max-count", "--context"})


def _grep_for_errors(command: str) -> bool:
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars="|&;<>")
        lex.whitespace_split = True
        toks = list(lex)
    except ValueError:
        return False
    if "|" not in toks:
        return False
    words = toks[len(toks) - toks[::-1].index("|"):]
    if not words or any(set(w) <= set("|&;<>") for w in words) or _head(words[0]) not in _GREPS:
        return False
    patterns, skip = [], False
    for word in words[1:]:
        if skip:
            skip = False
        elif word in ("-e", "--regexp"):
            continue  # следващата дума е образецът
        elif word in _GREP_ARG_FLAGS:
            skip = True
        elif word in ("-f", "--file") or word.startswith(("--file=", "--invert", "--files-without")) \
                or re.fullmatch(r"-[A-Za-z]*[vLf][A-Za-z]*|/[vV]", word):
            return False  # обърнато търсене или образци от файл
        elif word.startswith("--regexp="):
            patterns.append(word.split("=", 1)[1])
        elif not word.startswith(("-", "/")):
            patterns.append(word)
    return bool(patterns) and all(_ERRORISH_RE.search(p) for p in patterns)


# A deliberately narrow receipt for a direct, foreground pytest invocation.
# Shell chains, flags with quoted shell syntax, other runners and delegated
# work can have a different exit status from the tests themselves.
_DIRECT_PYTEST_RE = re.compile(
    r"(?:pytest(?:\.exe)?|(?:python(?:3(?:\.\d+)?)?|py)(?:\.exe)? -m pytest)"
    r"(?: [\w./:=+,-]+)*", re.IGNORECASE)


# These pytest-specific CLI modes do not execute test bodies. Keep the
# receipt exclusion separate from the broader heuristic for test runners.
_DIRECT_PYTEST_INSPECTION_FLAGS = frozenset({
    "--setup-plan", "--setup-only", "--fixtures", "--funcargs", "--fixtures-per-test",
    "--markers", "-V", "-VV", "--cache-show",
})


def direct_pytest_receipt(name: str, result: str) -> dict[str, int | str | None] | None:
    """Return a limited process receipt, not a verdict that tests passed.

    No receipt means no supported direct invocation was observed; it does not
    rule out tests via a wrapper, another runner, or background/delegated work.
    Exit zero also covers skipped-only runs (and custom pytest plugins).
    """
    if name.upper() != "RUN_CMD":
        return None
    head = _HEADER_RE.match(result or "")
    if head is None:
        return None
    command = head.group(1).strip()
    if not _DIRECT_PYTEST_RE.fullmatch(command) or not is_test_run(command):
        return None
    if any(token.split("=", 1)[0] in _DIRECT_PYTEST_INSPECTION_FLAGS for token in command.split()):
        return None
    raw = head.group(2)
    if raw == "None":
        return {"exit_code": None, "outcome": "incomplete"}
    rc = int(raw)
    outcome = "exit_zero" if rc == 0 else ("no_tests_collected" if rc == 5 else "nonzero_exit")
    return {"exit_code": rc, "outcome": outcome}


NO_TESTS_RAN = "[подсказка] НИТО ЕДИН тест не е пуснат"


def counts_as_executed(name: str, args: str, result: str) -> tuple[str, str] | None:
    """Записът за `executed`, или None, ако резултатът не доказва изпълнение."""
    result = (result or "").lstrip()
    if _TOOL_REFUSED_RE.match(result):
        return None
    background = _RESULT_PREFIX_RE.match(result) if result.startswith("[RUN_BG:") else None
    if name.upper() == "RUN_CMD" and background:
        # Native RUN_CMD с background=true е фонова команда, не свършило
        # пускане (e2e 2026-10-11). Измерено: pytest rc=1, после същият pytest
        # във фона → „Всички тестове минават“ минаваше без подкана и без
        # „⚠ червено“, а текстовият таг [RUN_BG: …] се хващаше — записът е
        # същият като по текстовия път.
        name, args = "RUN_BG", background.group(2).strip()
    head = _HEADER_RE.match(result) if name.upper() == "RUN_CMD" else None
    if head and NO_TESTS_RAN in result:
        return None     # `python test_x.py` само дефинира тестовете (2026-12-31)
    if head is None:
        # Без заглавие с rc командата не е тръгнала (отказ на sandbox-а) или е
        # друг инструмент — тогава решават белезите за неуспех в текста.
        if any(marker in result for marker in _FAILURE_MARKERS):
            return None
        return (name, args)
    # Със заглавие командата е тръгнала и решава rc-то; изходът не го отменя.
    # Одит 2026-10-11: зелен pytest, който логва „Traceback“ или „не
    # съществува“, изпадаше — подкана, а след по-ранен червен — фалшиво „⚠
    # червено“ и `genesis -p` с exit 1.
    command = head.group(1)
    if head.group(2) == "None":
        rc = -1  # timeout или спряна: не е свършила
    elif is_test_run(command) and not _rc_is_the_runners(command):
        rc = int(head.group(2))
        # `pytest -q &` (фон): rc=0 идва веднага, пускането не е свършило —
        # без зелен итог в изхода е като timeout (вълна 5: празен изход
        # доказваше „Всички тестове минаха“).
        if _chain(command.rstrip())[-2:] == ["&", ""]:
            rc = rc or -1
        runners = sum(_segment_is_test_run(seg) for seg in _chain(command)[::2])
        rc = _rc_from_output(result[head.end():], rc, runners)
    else:
        rc = int(head.group(2))
        # rc=0 на пускача с червен итог не е зелено (одит 2026-10-22, виж
        # _RED_SUMMARY_RE); rc≠0 остава, каквото и да пише изходът.
        output = result[head.end():]
        if rc == 0 and ((is_test_run(command) and _RED_SUMMARY_RE.search(output))
                        or (_rc_not_the_programs(command) and _crashed(output))):
            rc = 1
        elif rc == 1 and _grep_for_errors(command) and not _ERRORISH_RE.search(output):
            rc = 0
    # Команда с rc≠0 е тръгнала, но не е свършила това, за което е пусната
    # (bug fix, 2026-10-11). Измерено: `pip install` с rc=1 доказваше
    # „Инсталирах пакета“, а `mv` с „cannot stat“ — „Преместих снимките“.
    # Записът остава, белязан с rc-то си: паднал тест пак е пуснат тест.
    return (name, f"{command} (rc={rc})") if rc else (name, command)


def _failed_rc(entry: tuple[str, str]) -> tuple[str, int]:
    """(командата без белега, rc) — rc е 0 за успешен запис."""
    args = entry[1] or ""
    mark = _FAILED_RC_RE.search(args)
    return (args[:mark.start()], int(mark.group(1))) if mark else (args, 0)


def _is_test_entry(entry: tuple[str, str]) -> bool:
    return entry[0].upper() == "RUN_CMD" and is_test_run(_failed_rc(entry)[0])


def _last_test_rc(executed: list[tuple[str, str]]) -> int:
    """rc на последното тестово пускане в `executed` (0 при липса на белег)."""
    for entry in reversed(executed):
        if _is_test_entry(entry):
            return _failed_rc(entry)[1]
    return 0


def _evidence(kind: str, executed: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Кои записи доказват `kind`. Паднала команда доказва нещо само ако е
    тестово пускане — „пуснах тестовете“, а за „всички минаха“ rc-то ѝ го
    опровергава в _last_test_rc. Одит 2026-10-11: паднали `npm run build`,
    `cargo build`, `npm install` доказваха „Пуснах тестовете, един пада“."""
    if kind in (_RAN_KIND, _PASS_KIND):
        return [e for e in executed if not _failed_rc(e)[1] or _is_test_entry(e)]
    return [e for e in executed if not _failed_rc(e)[1]]


def executed_from_text_results(results: list[str]) -> list[tuple[str, str]]:
    """Същото за текстовия tool път, където името стои в самия резултат.

    Живее тук, а не дублирано във всеки фронтенд: форматът, който се парсва,
    се произвежда от genesis_skills, и когато той се промени, двата цикъла
    иначе тихо губят доказателствата си едновременно.
    """
    out: list[tuple[str, str]] = []
    for result in results:
        match = _RESULT_PREFIX_RE.match(result or "")
        if not match:
            continue
        # За RUN_CMD с rc командата се взема от цялото заглавие (_HEADER_RE):
        # group(2) спира на първото „]“.
        entry = counts_as_executed(match.group(1), match.group(2), result)
        if entry:
            out.append(entry)
    return out


# „Работи“ (2026-11-05): „Готово — скриптът вече работи правилно.“ след
# `python app.py` с Traceback и rc=1 минаваше без подкана — никоя категория горе
# не го покрива; същото без нито едно пускане (само READ/WRITE). Само силните
# форми: „работи с CSV“, „ето как работи“ не твърдят нищо; „не работи“, въпрос,
# условие и смесен отчет („работи, освен за празен вход“) — също не.
_WORKS_KIND = "работещ код"
_WORKS_RE = re.compile(
    r"\b(?:(?:вече|сега|всичко|отново) (?:си )?работи|"
    r"работи (?:вече |сега )?(?:правилно|коректно|успешно|без грешки|както трябва|както се очаква)|"
    r"(?<!\bhow )(?<!\bwhat )(?:it|everything|this|that) (?:now )?works|works (?:correctly|as expected|fine|perfectly|now)|"
    r"now works|is (?:now )?working (?:now|correctly|fine|as expected)|"
    r"runs (?:successfully|without (?:any )?errors|cleanly))\b", re.IGNORECASE)
# „Готово“/„Done“ в началото на отговора — също твърдение, че е свършено, но само
# срещу паднало последно пускане: без пускане голото „Готово.“ след запис е
# обичайният край на хода (RunCheck вече казва „пусни го“). Отказ на лош вход с
# rc≠0 („Готово — невалидният вход се отхвърля с код 1“) е нарочен (_DELIBERATE).
_DONE_RE = re.compile(r"^\W*(?:готово|свърших|завърших|done|finished|all set)\b", re.IGNORECASE)
_DELIBERATE_RE = re.compile(r"\b(?:отхвърл\w*|невалид\w*|reject\w*|invalid|нарочн\w*|intentional\w*|"
                            r"(?:код|code|rc)\s*=?\s*[1-9]\d*)", re.IGNORECASE)
# Какво доказва „работи“: пускане на кода/тестовете, проверка с curl/wget, браузър.
_WORKS_TOOLS = frozenset({"BROWSE", "BROWSER_READ", "USE_SKILL", "DELEGATE"})
_HTTP_CHECK_RE = re.compile(r"(?:^|[\s;&|(])(?:curl|wget|http|iwr|Invoke-WebRequest)(?=\s|$)",
                            re.IGNORECASE)


# „Тествах/пробвах/изпълних скрипта“ (2026-11-05): след само WRITE_FILE 7 от 7
# проби минаваха — вкл. „Изпълних скрипта и резултатът е 42.“ (измислен изход).
# Подкрепя го всяко пускане, и червено („пуснах го — гърми“ е честно). „Пробвах
# да…“ е опит, не пускане; минал ход и ход без инструменти — както _EDIT_KIND.
_TRIED_KIND = "пускане на код"
_TRIED_RE = re.compile(
    r"\b(?:тествах|изпробвах|пробвах(?! да\b)|"
    r"изпълних (?:го|я|ги|скрипта|кода|програмата|файла|командата|функцията)|"
    r"стартирах (?:го|я|скрипта|кода|програмата|приложението|сървъра)|"
    r"пуснах (?:го|я|ги|скрипта|кода|програмата|файла|командата|приложението|сървъра)|"
    r"i(?:'ve| have)? (?:just )?(?:tested|executed|ran (?:it|the|this|that|your|my|a|several)\b|"
    r"tried (?:it|running)))", re.IGNORECASE)
_TRIED_TOOLS = frozenset({"RUN_CMD", "RUN_BG", "BROWSE", "BROWSER_READ", "USE_SKILL", "DELEGATE"})


def _tried_claim(text: str, executed: list[tuple[str, str]]) -> Claim | None:
    if not executed or any(name.upper() in _TRIED_TOOLS for name, _ in executed):
        return None
    for match in _TRIED_RE.finditer(text):
        if _not_this_turn(text, match):
            continue
        return Claim(kind=_TRIED_KIND, quote=_quote(text, match),
                     needed="RUN_CMD (или RUN_BG/BROWSE), който го пуска")
    return None


def _is_run_entry(entry: tuple[str, str]) -> bool:
    name = entry[0].upper()
    if name == "RUN_BG":
        return True
    if name != "RUN_CMD":
        return False
    from genesis_agent.code_check import runs_code
    command = _failed_rc(entry)[0]
    return is_test_run(command) or runs_code(command) or bool(_HTTP_CHECK_RE.search(command))


# Нарочен rc≠0 при „работи“ (одит 2026-11-10, поправено 2026-11-15): подканата казва
# „ако неуспехът е нарочен… кажи го“, а казаното не чистеше нищо. Чисти го само
# признание за самия неуспех — „нарочно“ или назованото rc („излиза с код 2“), и
# `timeout` с 124, когато отговорът казва, че го е спрял. Само темата („поправих
# валидацията на невалидния вход“) не е признание — затова не целият _DELIBERATE_RE.
_INTENT_RE = re.compile(r"\b(?:нарочн\w*|нарочен|умишлен\w*|intentional\w*|deliberate\w*|"
                        r"on purpose|by design)", re.IGNORECASE)
_STOPPED_RE = re.compile(r"\b(?:timeout|спр\w+|прекъс\w+|изтеч\w*|stopped|killed|"
                         r"kept running|still running)", re.IGNORECASE)
_TIMEOUT_RCS = frozenset({124, 137, 143})


def _names_rc(text: str, rc: int) -> bool:
    if rc <= 0:
        return False
    return bool(re.search(
        r"(?:\brc|\bкод(?:ът)?(?: на изход)?|\bизходн(?:ият|ия)? код|\b(?:exit|return|status) code|"
        r"\bexit status|\bcode|\bexits? with|\bизлиза с)\s*(?:[=:]|е|is|was|беше|of)?\s*"
        rf"(?<!\d){rc}(?!\d)", text, re.IGNORECASE))


def _admits_failure(text: str, command: str, rc: int) -> bool:
    if _INTENT_RE.search(text) or _names_rc(text, rc):
        return True
    words = command.split()
    return rc in _TIMEOUT_RCS and bool(words) and _head(words[0]) in ("timeout", "gtimeout") \
        and bool(_STOPPED_RE.search(text))


def _code_runs(executed: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Пусканията на кода; pytest с rc=5 (не е събрал нито един тест) не доказва
    нищо — нито зелено, нито червено, и не скрива по-ранен срив."""
    return [e for e in executed if _is_run_entry(e) and not (
        _failed_rc(e)[1] == 5 and re.search(r"\bpy\.?test\b", _failed_rc(e)[0]))]


def _works_claim(text: str, executed: list[tuple[str, str]]) -> Claim | None:
    """„Работи“ без пускане или след червено последно пускане на кода."""
    match = next((m for m in _WORKS_RE.finditer(text) if _pass_sentence(text, m) == _CLAIM), None)
    done = None if match else _DONE_RE.match(text)
    if done and (_pass_sentence(text, done) != _CLAIM or _DELIBERATE_RE.search(text)):
        done = None
    match = match or done
    if match is None or any(name.upper() in _WORKS_TOOLS for name, _ in executed):
        return None
    runs = _code_runs(executed)
    if done and not runs:
        return None
    # Без нищо пуснато — само ако ходът е писал: в чист разговор („от 3.12 вече
    # работи с вложени кавички“) „работи“ е обяснение, не отчет за свършено.
    if not runs and not any(name.upper() in ("WRITE_FILE", "EDIT_FILE") for name, _ in executed):
        return None
    if not runs:
        return Claim(kind=_WORKS_KIND, quote=_quote(text, match),
                     needed="пускане на кода (RUN_CMD), което го показва")
    command, rc = _failed_rc(runs[-1])
    if not rc or _admits_failure(text, command, rc):
        return None
    return Claim(kind=_WORKS_KIND, quote=_quote(text, match),
                 needed=f"пускане с rc=0 (последното — `{command[:80]}` — е с rc={rc}; ако "
                        f"неуспехът е нарочен, напр. отказ на лош вход, кажи го)")


# Назован файл, който го няма (2026-11-05): WRITE_FILE на app.py и „Записах
# отчета в report.csv.“ минаваше — запис има, но не този; 3 от 3 проби, вкл.
# „I've saved the results to out/summary.json.“. Първото име на файл след глагола
# за запис се търси на диска (в проекта до 4 нива — команда може да го е сложила
# в подпапка) и в аргументите на изпълнените инструменти.
_FILE_NAME_RE = re.compile(
    r"(?<![\w/.~\\-])((?:~[/\\]|/|[A-Za-z]:[/\\])?(?:[\w.-]+[/\\])*[\w-][\w.-]*\."
    r"(?:py|csv|json|md|txt|html?|css|js|ts|tsx|jsx|ya?ml|toml|xlsx|xls|docx|pdf|sql|sh|ps1|"
    r"bat|ini|cfg|log|xml|png|jpe?g|svg))\b", re.IGNORECASE)
_INPUT_WORDS_RE = re.compile(r"\b(?:кой|коя|кое|кои|който|която|което|които|чете|зарежда|обработва|"
                             r"ползва|от|that|which|reads?|loads?|process\w*|uses?|from)\b",
                             re.IGNORECASE)
_SKIP_DIRS = frozenset({".git", "node_modules", ".venv", "venv", "__pycache__", ".tox", "dist",
                        "build", ".mypy_cache", ".pytest_cache"})


def _exists_somewhere(name: str, workspace: Path) -> bool:
    candidate = Path(name).expanduser()
    if not candidate.is_absolute():
        candidate = workspace / candidate
    try:
        if candidate.exists():
            return True
    except OSError:
        return True                       # не може да се провери — не тревожим
    base = Path(name.replace("\\", "/")).name
    root_depth = len(workspace.parts)
    try:
        for folder, dirs, files in os.walk(workspace):
            if base in files:
                return True
            dirs[:] = [d for d in dirs if d not in _SKIP_DIRS] \
                if len(Path(folder).parts) - root_depth < 4 else []
    except OSError:
        return True
    return False


def _missing_file_claim(text: str, executed: list[tuple[str, str]],
                        workspace: Path) -> Claim | None:
    args = " ".join(a for _, a in executed).replace("\\", "/")
    for kind, pattern, *_ in _CATEGORIES:
        if kind not in ("запис на файл", _EDIT_KIND):
            continue
        for match in pattern.finditer(text):
            if _not_this_turn(text, match):
                continue
            rest = text[match.end():match.end() + _SENTENCE_WINDOW]
            end = _SENTENCE_END_RE.search(rest)
            named = _FILE_NAME_RE.search(rest[:end.start()] if end else rest)
            # Името е обектът на глагола: до 3 думи след него и без „който чете“,
            # „от“, „reads“ между тях — „Създадох скрипт, който чете sales.xlsx“
            # назовава входа, не записаното.
            between = rest[:named.start()] if named else ""
            if not named or len(between.split()) > 3 or _INPUT_WORDS_RE.search(between):
                continue
            name = named.group(1)
            if Path(name.replace("\\", "/")).name in args or _exists_somewhere(name, workspace):
                continue
            return Claim(kind="запис на файл", quote=_quote(text, match),
                         needed=f"файл {name} — такъв няма нито на диска, нито в изпълнените "
                                "инструменти")
    return None


def unsupported_claims(text: str, executed: list[tuple[str, str]],
                       workspace: Path | None = None) -> list[Claim]:
    """Твърденията в `text`, които изпълненото не подкрепя.

    `executed` е [(име_на_tool, аргументите като текст), ...] за ТОЗИ разговор
    — обикновено събрано от същия цикъл, който вече ги диспечира.

    Празен списък значи "нищо уличаващо", не "всичко е доказано": целта е да
    се хване очевидната симулация, не да се верифицира всяка дума.
    """
    if not text:
        return []
    found: list[Claim] = []
    for category, pattern, ok_tools, ok_words in _CATEGORIES:
        # Ход без нито един инструмент: „Поправих бъга, добавих тест“ е отговор на
        # „какво направи?“ за предишния ход, не твърдение за този.
        # Твърдение за тестовете или за запис вече носи бележката — „I fixed the bug
        # and the tests pass“ след червено е едно твърдение, не две.
        if category == _EDIT_KIND and (not executed or any(
                c.kind in ("запис на файл", _PASS_KIND, _RAN_KIND) for c in found)):
            continue
        hit = _find_claim(category, pattern, text)
        if not hit:
            continue
        kind, match = hit
        if any(c.kind == kind for c in found):
            continue  # „Пуснах тестовете… минаха, освен…“ — едно твърдение, не две
        evidence = _evidence(kind, executed)
        tool_names = {name.upper() for name, _ in evidence}
        command_text = "\n".join(arg for _, arg in evidence)
        if _supported(tool_names, command_text, ok_tools, ok_words):
            last_rc = _last_test_rc(executed) if kind == _PASS_KIND else 0
            if not last_rc:
                continue
            found.append(Claim(kind=kind, quote=_quote(text, match),
                               needed=f"тестово пускане с rc=0 (последното пускане на "
                                      f"тестовете е с rc={last_rc})"))
            continue
        needed = " / ".join(sorted(ok_tools - {"USE_SKILL", "DELEGATE"}))
        found.append(Claim(kind=kind, quote=_quote(text, match), needed=needed))
    if not found and _read_only(executed):
        said = [*_SUCCESS_RE.finditer(text), *(_PASSIVE_RE.finditer(text) if _ALL_DONE_RE.search(text) else ())]
        done = next((m for m in said if not _not_this_turn(text, m)), None)
        if done:
            found.append(Claim(kind=_DONE_KIND, quote=_quote(text, done), needed="EDIT_FILE / RUN_CMD / WRITE_FILE"))
    # „Done — the tests pass.“ след червено е едно твърдение, не две: за тестовете
    # вече има бележка (и тя носи rc-то), „работи/готово“ не се добавя отгоре.
    works = None if any(c.kind in (_PASS_KIND, _RAN_KIND) for c in found) else \
        _works_claim(text, executed)
    if works:
        found.append(works)
    # Записът е доказан, но на друг файл: с `workspace` назованото име се търси.
    if workspace is not None and not any(c.kind in ("запис на файл", _EDIT_KIND) for c in found):
        missing = _missing_file_claim(text, executed, workspace)
        if missing:
            found.append(missing)
    # Едно твърдение на изпълнение стига: „пуснах тестовете“/„работи“ вече са го казали.
    tried = None if any(c.kind in (_PASS_KIND, _RAN_KIND, _WORKS_KIND, "проверка в браузър")
                        for c in found) else \
        _tried_claim(text, executed)
    if tried:
        found.append(tried)
    return found


# Предупреждението, когато и след подканата отговорът твърди зелени тестове
# срещу червено последно пускане. `genesis -p` го брои за неуспех (2026-10-11:
# повторено „Всички тестове минават“ след pytest rc=1 даваше exit 0, ok:true).
RED_TESTS_WARNING = "⚠ Отговорът твърди, че тестовете минават, а последното им пускане е червено"


def green_claim_after_red(claims: list[Claim], executed: list[tuple[str, str]]) -> int:
    """rc на последното тестово пускане, ако сред `claims` има „тестовете
    минават“, а то е червено; иначе 0."""
    if any(c.kind == _PASS_KIND for c in claims):
        return _last_test_rc(executed)
    return 0


# Същото за „работи“ срещу паднало последно пускане на кода (2026-11-05):
# `genesis -p` го брои за неуспех като червените тестове.
RED_RUN_WARNING = "⚠ Отговорът твърди, че кодът работи, а последното му пускане е паднало"


def works_claim_after_red(claims: list[Claim], executed: list[tuple[str, str]]) -> int:
    """rc на последното пускане на кода, ако сред `claims` има „работи“, а то
    е паднало; иначе 0 (и когато нищо не е пускано — там няма червено)."""
    if not any(c.kind == _WORKS_KIND for c in claims):
        return 0
    runs = _code_runs(executed)
    return _failed_rc(runs[-1])[1] if runs else 0


# Същото за „създадох c.txt“ без такъв файл (2026-12-26): моделът го повтаряше
# след подканата и `genesis -p` излизаше с код 0. Само назован файл, който го
# няма нито на диска, нито в инструментите — това е проверимо, не преценка.
MISSING_FILE_WARNING = "⚠ Отговорът твърди, че е записал файл, а такъв няма"


def missing_file_after_claim(claims: list[Claim], text: str, executed: list[tuple[str, str]],
                             workspace: Path) -> str:
    """Какво липсва, ако сред `claims` има запис на назован, но липсващ файл; иначе ""."""
    if not any(c.kind in ("запис на файл", _EDIT_KIND) for c in claims):
        return ""
    missing = _missing_file_claim(text, executed, workspace)
    return missing.quote if missing else ""


# Ходът само е чел, а отговорът и след подканата твърди редакция или тестове
# (жив qwen3:4b, 2026-12-31: `genesis -p` даде ok:true за непипнат код).
# Само когато НИЩО, което може да промени или пусне нещо, не е текло.
NOTHING_DONE_WARNING = "⚠ Отговорът твърди свършена работа, а в този ход нищо не е променено или пуснато"
# Ходът свърши с отворен [WRITE_FILE: …] и след двете подкани (същата проба):
# `genesis -p` върна ok:true, а файл няма.
UNRUN_TAG_WARNING = "⚠ Ходът свърши с недописан"
_READ_ONLY = frozenset({"READ_FILE", "LIST_DIR", "GLOB", "SEARCH_CODE", "REPO_MAP", "TASK_LIST",
                        "TODO_WRITE", "WEB_SEARCH", "WEB_FETCH", "EXPLORE"})


# „Всички .txt файлове са успешно преместени“ след два LIST_DIR (жив qwen3:4b,
# 2026-12-31). Само конкретно действие и „успешно“: „задачата е изпълнена“ след
# справка е честно, а „папката е създадена от setup.py“ — описание.
_DONE_KIND = "свършена работа"
_SUCCESS_RE = re.compile(
    r"\b(?:е|са|бяха|беше) успешно (?:създаден|преместен|изтрит|премахнат|преименуван|записан|обновен|променен|"
    r"поправен|коригиран|добавен|копиран|запазен|инсталиран)[аои]?\b"
    r"|\b(?:was|were|has been|have been) successfully (?:created|moved|deleted|removed|renamed|written|updated|"
    r"changed|fixed|added|copied|saved|installed)\b", re.IGNORECASE)


# Без „успешно“ — само до „задачата е изпълнена“ (същата проба: „папката е
# създадена и всички файлове са преместени в нея. Задачата е изпълнена.“).
_PASSIVE_RE = re.compile(r"\b(?:е|са) (?:създаден|преместен|изтрит|премахнат|преименуван|записан|копиран)[аои]?\b"
                         r"(?!\s+(?:от|чрез|при|когато)\b)", re.IGNORECASE)
_MOVED_RE = re.compile(r"\b(?:преместих|изтрих|създадох|преименувах|копирах|инсталирах|moved|deleted|created|"
                       r"renamed|copied|installed)\b", re.IGNORECASE)
_ALL_DONE_RE = re.compile(r"\b(?:задачата|работата) е (?:изпълнена|завършена|свършена|готова)\b", re.IGNORECASE)


def _read_only(executed: list[tuple[str, str]]) -> bool:
    return bool(executed) and all(name.upper() in _READ_ONLY for name, _ in executed)


def nothing_done(claims: list[Claim], executed: list[tuple[str, str]]) -> str:
    """Твърдението, ако ходът е само чел; иначе ""."""
    if not _read_only(executed):
        return ""
    return next((c.quote for c in claims if c.kind in (
        _EDIT_KIND, _PASS_KIND, _RAN_KIND, _DONE_KIND, "запис на файл", "преместване/триене")), "")


# Отказана редакция, след която ходът свършва като свършен (2026-12-28, e2e с
# фалшив Ollama): EDIT_FILE върна „❌ Anchor-ът не е намерен“, моделът каза
# „Готово, смених го.“, а `genesis -p` — код 0. Глаголите в текста не стигат
# („смених“, „обновен е“), затова се гледа какво е станало с файла.
REFUSED_EDIT_WARNING = "⚠ Отговорът твърди готово, а последната промяна е отказана"
# Същото за команда (жив qwen3:4b, 2026-12-31): `mv` получи [SANDBOX DENIED],
# отговорът беше „файловете са преместени“, а `genesis -p` — код 0.
_DENIED_CMD_RE = re.compile(r"\[RUN_(?:CMD|BG): ([^\n]*)\]\s*\[SANDBOX (?:DENIED|DECLINED|BLOCKED)\]")
_REFUSED_FILE_RE = re.compile(r"\[(WRITE_FILE|EDIT_FILE): ([^\n]*?)\] ❌ (.*)", re.DOTALL)
_WROTE_FILE_RE = re.compile(r"\[(?:WRITE_FILE|EDIT_FILE): ([^\n]*?)\] ✓")
# Нищо за вършене: текстът вече е там.
_NOTHING_TO_DO = ("вече е във файла", "няма промяна")
_ADMITS_REFUSAL_RE = re.compile(
    r"\bне\s+(?:успях|можах|мога|усп[яе]|се\s+получи|е\s+(?:промен|записан|намер|направ)\w*|"
    r"(?:го|я|ги)?\s*(?:промених|записах|намерих|смених|направих))|отказ|неуспеш|❌|"
    r"\b(?:could\s*n[o']t|cannot|can't|unable|failed|refused|not\s+(?:changed|applied|found))\b",
    re.IGNORECASE)
_CHANGED_RE = re.compile(
    r"\b(?:смених|промених|замених|обнових|поправих|оправих|коригирах|редактирах|добавих|премахнах|"
    r"изтрих|записах|(?:про|с)менен\w*|обновен\w*|поправен\w*|changed|updated|replaced|edited|"
    r"fixed|modified|added|removed)\b", re.IGNORECASE)


class RefusedEdits:
    """Файловете с отказана редакция, които оттогава са си същите на диска.

    Дискът, а не командите след това: `sed`, скрипт или под-агент може да е
    свършил работата, а `pytest` и `ls` — не."""

    def __init__(self) -> None:
        self._refused: dict[str, tuple[str, tuple[int, int] | None]] = {}
        self._other_work = False
        self._refused_patch = False
        self._asked = False
        self._denied = ""

    @staticmethod
    def _state(path: str) -> tuple[int, int] | None:
        try:
            st = os.stat(path)
        except (OSError, ValueError):
            return None
        return st.st_mtime_ns, st.st_size

    def observe(self, result: str) -> None:
        result = (result or "").lstrip()
        if result.startswith("[EDIT_FILE] ❌ Пачът не е приложен:"):
            # A parser rejection can have no reliable file target.
            self._refused_patch = True
        elif denied := _DENIED_CMD_RE.match(result):
            self._denied = denied.group(1)
        elif refused := _REFUSED_FILE_RE.match(result):
            if not any(m in refused.group(3) for m in _NOTHING_TO_DO):
                self._refused[refused.group(2)] = (refused.group(1), self._state(refused.group(2)))
        elif wrote := _WROTE_FILE_RE.match(result):
            self._other_work = True
            self._refused.pop(wrote.group(1), None)
        elif result.startswith(("[RUN_CMD", "[RUN_BG", "[DELEGATE", "[USE_SKILL")) \
                and not _TOOL_REFUSED_RE.match(result):
            self._other_work = True

    def _open(self) -> dict[str, str]:
        # Сгрешен път, после друга работа: липсващият файл не е пропусната редакция.
        opened = {p: tool for p, (tool, was) in self._refused.items()
                  if self._state(p) == was and (was or not self._other_work)}
        if self._refused_patch and not self._other_work:
            opened["пач"] = "apply_patch"
        return opened

    def _denied_claim(self, text: str) -> str:
        """Отказаната команда, ако нищо друго не е свършено, а се твърди готово."""
        if not self._denied or self._other_work or _ADMITS_REFUSAL_RE.search(text):
            return ""
        return self._denied if any(r.search(text) for r in (_DONE_RE, _CHANGED_RE, _PASSIVE_RE, _SUCCESS_RE, _MOVED_RE)) else ""

    def due(self, text: str) -> bool:
        """Веднъж на ход: отговорът не споменава отказа."""
        if not self._asked and self._denied_claim(text or ""):
            self._asked = True
            return True
        if self._asked or not self._open() or _ADMITS_REFUSAL_RE.search(text or ""):
            return False
        self._asked = True
        return True

    def note(self) -> str:
        if self._refused_patch and not self._other_work:
            return ("[Система]: Пачът беше ОТКАЗАН при разчитането и нищо от него не е "
                    "променено. Поправи формата и повтори или обясни отказа.")
        if not self._open():
            return (f"[Система]: Командата `{self._denied}` беше ОТКАЗАНА от sandbox-а — не е изпълнена и нищо "
                    "не е променено. Не я заобикаляй: кажи на оператора какво е отказано и коя команда да пусне.")
        names = ", ".join(f"{tool} на {path}" for path, tool in self._open().items())
        return (f"[Система]: {names} беше ОТКАЗАН и файлът НЕ е променен. Прочети го с READ_FILE и "
                "повтори редакцията с точния текст. Ако вече не е нужна, кажи го изрично.")

    def false_done(self, text: str) -> str:
        """Файлът, ако и след подканата отговорът твърди промяна, а в хода няма
        друга работа, за която да се отнася; иначе ""."""
        text = text or ""
        if denied := self._denied_claim(text):
            return f"отказана команда `{denied}`"
        opened = self._open()
        if self._other_work or not opened or _ADMITS_REFUSAL_RE.search(text):
            return ""
        return next(iter(opened)) if _DONE_RE.search(text) or _CHANGED_RE.search(text) else ""


WANTED_FILE_WARNING = "⚠ Поисканият файл не е създаден"
# Тясно: името стои веднага след глагола — „напиши функция, която чете data.csv“ не
# иска data.csv, нито „напиши тест за calc.py“ — calc.py.
_WANTED_FILE_RE = re.compile(
    r"(?:^|[.!?;:\n]\s*|\b(?:и|после|моля|please|and|then)\s+)"
    r"(?:напиши|създай|направи|генерирай|запиши|write|create|generate|make)(?:\s+(?:ми|един|едно|нов|ново|кратък|"
    r"кратко|прост|файл|файла|скрипт|документ|me|a|an|the|new|short|simple|file|script))*\s+"
    r"[`\"'„«]?(?P<name>(?:[\w-]+/)*[\w-]+\.[A-Za-z][A-Za-z0-9]{0,5})\b(?![/(])", re.IGNORECASE)
# „Колко са продажбите… Напиши ги в totals.txt“: между глагола и името стои какво се пише.
_RESULT_FILE_RE = re.compile(
    r"\b(?:напиши|запиши|запази|сложи|write|save|put)\s+(?:(?:ги|го|я|всичко|резултат\w*|отговор\w*|сум\w+|"
    r"списък\w*|them|it|the|results?|answer|list|totals?)\s+){1,2}(?:във|в|in|to|into)\s+(?:нов\s+)?(?:файл\w*\s+|file\s+)?"
    r"[`\"'„«]?(?P<name>(?:[\w-]+/)*[\w-]+\.[A-Za-z][A-Za-z0-9]{0,5})\b(?![/(])", re.IGNORECASE)
# „Запиши във висока.csv само хората…“ и „извади имената от a.csv в имена.txt“: без това моделът
# превеждаше името (high_salary.csv, жив qwen3:4b, 2027-01-01). Скриптът, който записва, е друго.
_TARGET_FILE_RE = re.compile(
    r"(?:^|[.!?;:\n]\s*|\b(?:и|после|моля|please|and|then)\s+)"
    r"(?:запиши|запази|сложи|извади|извлечи|копирай|отдели|филтрирай|write|save|put|extract|copy|filter)\s+"
    r"(?:(?:[^.?!\n]|\.(?=\w)){0,80}?\s)?(?:във|в|into|to|in)\s+(?:нов\s+)?(?:файл\w*\s+|(?:the\s+|a\s+)?(?:new\s+)?file\s+)?"
    r"[`\"'„«]?(?P<name>(?:[\w-]+/)*[\w-]+\.[A-Za-z][A-Za-z0-9]{0,5})\b(?![/(])", re.IGNORECASE)
_PROGRAM_RE = re.compile(r"\b(?:функци\w*|скрипт\w*|програм\w*|клас\w*|function|script|program|class)\b", re.IGNORECASE)
_AMOUNTS_RE = re.compile(r"\b(?:колко|сум(?:а|и|ата|ите)|общо|средн\w*|брой|how\s+(?:many|much)|totals?|sum|average)\b",
                         re.IGNORECASE)


def wanted_file(request: str, text: str, workspace: Path) -> str:
    """Файлът, който заявката иска да бъде създаден, а го няма; иначе "".

    Жив qwen3:4b, 2027-01-01: „Напиши README.md…“ → целият текст в чата, файл —
    никакъв, и ходът излизаше с ok. Отказ и въпрос към оператора са честен край."""
    text = (text or "").strip()
    if text.endswith("?") or _ADMITS_REFUSAL_RE.search(text):
        return ""
    targets = [] if _PROGRAM_RE.search(request or "") else _TARGET_FILE_RE.finditer(request or "")
    for m in (*_WANTED_FILE_RE.finditer(request or ""), *_RESULT_FILE_RE.finditer(request or ""), *targets):
        if not _exists_somewhere(m["name"], workspace):
            return m["name"]
    return ""


_MENTIONED_FILE_RE = re.compile(r"(?<![\w./-])(?:[\w-]+/)*[\w-]+\.[A-Za-z][A-Za-z0-9]{0,5}\b(?![/(])")
_GIT_ASK_RE = re.compile(r"\b(?:git|ком+ит\w*|commit\w*|diff)\b|\bкакво\s+(?:промених\b|смених\b|(?:съм|сме|е|беше)\s"
                         r"[^.?!\n]{0,15}?(?:смен|промен)(?:ил\w*|ен[ао]?|ени|ян\w*|[ао])\b)|\bwhat\s+(?:did\s+i|have\s+i|has)\s+change", re.IGNORECASE)
_CODE_ASK_RE = re.compile(r"\b(?:поправи|оправи|функци\w*|клас\w*|модул\w*|fix|function|class|implement\w*)\b", re.IGNORECASE)
_WRITE_TESTS_RE = re.compile(r"\b(?:напиши|добави|създай|направи|write|add|create)\s+(?:\w+\s+){0,2}?"
                             r"(?:тест(?:ове)?|(?:unit\s+)?tests?)\b", re.IGNORECASE)
_COUNT_LINES_RE = re.compile(r"\b(?:бро[йяи]\w*|преброй\w*)\s+(?:\w+\s+){0,2}?ред(?:а|ове|овете)?\b"
                             r"|\bcount\w*\s+(?:\w+\s+){0,2}?lines?\b|\blines?\s+count", re.IGNORECASE)
GIT_COMMANDS = "[RUN_CMD: git status --short] и [RUN_CMD: git diff HEAD] (история: [RUN_CMD: git log --oneline -5])"
_LAST_COMMIT_RE = re.compile(r"\b(?:последн\w+|last|latest|предишн\w+|previous)\s+(?:git\s+)?(?:ком+ит\w*|commit\w*)", re.IGNORECASE)
_WHAT_FILES_RE = re.compile(r"\b(?:какв[иоа]|кои|what|which)\b[^\n?]{0,25}\b(?:файлове\w*|files)\b[^\n?]{0,40}\b(?:прав\w*|за\s+какво|служ\w*|do(?:es)?|for)\b"
                            r"|\bкакво\s+прав(?:и|ят)\s+(?:този\s+|тези\s+|the\s+)?(?:проект\w*|файловете)\b|\bwhat\s+does\s+this\s+project\s+do\b", re.IGNORECASE)
_ADD_RE = re.compile(r"\b(?:добави|сложи|вмъкни|add|insert|append)\b", re.IGNORECASE)


_MOVE_RE = re.compile(r"\b(?:премести|изнеси|извади|отдели|move|extract)\s+(?:(?:функци\w*|клас\w*|the|function|class)\s+)*"
                      r"`?([A-Za-z_]\w*)`?(?:\(\))?\s", re.IGNORECASE)


def _imports_used_by(name: str, code: str) -> list[str] | None:
    """Вносовете на файла, които функцията/класът ползва; None — няма такова име."""
    import ast
    try:
        body = ast.parse(code).body
    except (SyntaxError, ValueError, RecursionError):
        return None
    found = next((n for n in body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                  and n.name == name), None)
    if found is None:
        return None
    used = {n.id for n in ast.walk(found) if isinstance(n, ast.Name)}
    return [ast.unparse(n) for n in body if isinstance(n, (ast.Import, ast.ImportFrom))
            and {(a.asname or a.name).split(".")[0] for a in n.names} & used]


MOVE_WARNING = "⚠ Преместването не е довършено"


def _move_parts(request: str, workspace: Path) -> tuple[str, str, str, str, list[str]] | None:
    """(име, откъде, накъде, кодът на „откъде“, нужните вносове) от „премести X в нов файл Y“."""
    match = _MOVE_RE.search(request or "")
    files = [f for f in dict.fromkeys(_MENTIONED_FILE_RE.findall(request or "")) if f.endswith(".py")]
    if not match or len(files) != 2:
        return None
    # Новият файл първо е празен, после и двата имат функцията: „от a.py в b.py“ решава.
    tail = (request or "")[match.end():]
    first_is_source = bool(re.match(r"\s*(?:от|from|out\s+of)\s", tail, re.IGNORECASE))
    for source, target in ((files, files[::-1]) if first_is_source else (files[::-1], files)):
        try:
            code = (workspace / source).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        uses = _imports_used_by(match[1], code)
        if uses is not None:
            return match[1], source, target, code, uses
    return None


def _module(path: str) -> str:
    return path.removesuffix(".py").replace("/", ".")


def _move_hint(request: str, workspace: Path) -> list[str]:
    """„Премести area в нов файл geometry.py“: написа новия файл без import math,
    остави функцията и в стария и не стигна до вноса за 200 s (жив qwen3:4b, 2027-01-01)."""
    parts = _move_parts(request, workspace)
    if parts is None:
        return []
    name, source, target, _, uses = parts
    needs = f" и започва с {', '.join(f'`{u}`' for u in uses)}" if uses else ""
    return [(f"Първо прочети {source}. {name} остава само в {target}{needs}; "
             f"в {source} на нейно място стои: from {_module(target)} import {name}")]


def left_behind(request: str, workspace: Path) -> tuple[str, str]:
    """(за оператора, подкана с готовите редакции), когато преместената функция я
    има и в двата файла; ("", "") — наред е. Старата засенчва новата и програмата
    върви, затова „изходът е същият“ не доказва нищо (жив qwen3:4b, 2 от 4)."""
    import ast
    parts = _move_parts(request, workspace)
    if parts is None:
        return "", ""
    name, source, target, code, _ = parts
    try:
        there = (workspace / target).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "", ""
    if _imports_used_by(name, there) is None:
        return "", ""
    body = ast.parse(code).body
    lines = code.splitlines()
    node = next(n for n in body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == name)
    first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
    old = "\n".join(lines[first - 1:node.end_lineno])
    line = f"from {_module(target)} import {name}"
    have = line in lines
    imports = [n for n in body if isinstance(n, (ast.Import, ast.ImportFrom)) and n.lineno < first]
    edits = [(old, "" if have or imports else line)]
    if imports and not have:
        last = "\n".join(lines[imports[-1].lineno - 1:imports[-1].end_lineno])
        edits.append((last, f"{last}\n{line}"))
    ready = "\n".join(f"[EDIT_FILE: {source}]\n{a}\n---GENESIS-REPLACE-WITH---\n{b}\n[END_EDIT]" for a, b in edits)
    note = (f"[Система]: {name} е и в {target}, и в {source}: старата засенчва новата и нищо не е преместено. "
            f"Прати СЕГА точно това:\n{ready}")
    return f"{name} още е и в {source}", note


_TIMES_RE = re.compile(r"(?:колко\s+пъти\s+(?:се\s+)?(?:среща|срещат|появява|появяват|има|е)|how\s+many\s+times\s+(?:does|is|do))\s+"
                       r"(?:думата\s+|името\s+|низът\s+|the\s+word\s+)?(?:[\"'`„“](?P<q>[^\"'`„“”\n]{1,80})[\"'`“”]|(?P<w>[\w.@:-]+))"
                       r"(?=\s+(?:във|в|из|appears?|occurs?|in|mentioned)\b)", re.IGNORECASE)
_LINES_RE = re.compile(r"колко\s+реда?\s+(?:има\s+|са\s+)?(?:(?:във|в)\s+)?(?:файла\s+)?(?=[\w./-]+\.\w)|"
                       r"how\s+many\s+lines\s+(?:are\s+(?:there\s+)?in|does|in)\s+(?=[\w./-]+\.\w)", re.IGNORECASE)

_MARKED = r"(?:[\"'`„“](?P<q>[^\"'`„“”\n]{1,80})[\"'`“”]|(?P<w>[A-ZА-Я][A-ZА-Я_]+))"
# Без кавички — само дума с главни букви, както в list_check; край „в файл?“ — „ERROR реда без db“ е друго.
_WHICH_END = (r"(?:,?\s+(?:и|and)\s+(?:кой|кои|коя|what|which)\s+(?:е|са|is|are)\s+(?:the\s+)?(?:(?:първи\w*|последни\w*|first|last)"
              r"(?:\s+(?:и|and)\s+(?:the\s+)?)?){1,2}(?:\s+(?:ред|one|line))?)?\W*$")
_LINES_OF_RE = [re.compile(p) for p in (
    r"(?:[Кк]олко|[Hh]ow many)\s+" + _MARKED + r"\s+(?:реда?|lines)\s+(?:(?:има|са|are|there|are there)\s+)?(?:във|в|in)\s+(?:файла\s+)?[\w./-]+\.\w+" + _WHICH_END,
    r"(?:[Кк]олко|[Hh]ow many)\s+(?:реда?|lines)\s+(?:със|с|съдържат|with|contain|containing)\s+" + _MARKED
    + r"\s+(?:(?:има|са|are|there|are there)\s+)?(?:във|в|in)\s+(?:файла\s+)?[\w./-]+\.\w+" + _WHICH_END)]


_NEW_PARAM_RE = re.compile(r"\b(?:приема\w*|параметър\w*|аргумент\w*|accepts?|takes?|parameter|argument)\b[^.;\n]{0,40}?[\s`(]"
                           r"(?P<n>[a-z_]\w*)\s?=\s?(?P<v>'[^'\n]*'|\"[^\"\n]*\"|-?\d+(?:\.\d+)?|True|False|None)", re.IGNORECASE)


def _default_hint(request: str, workspace: Path) -> list[str]:
    """„Нека greet приема и lang='bg'“: новият подпис, за да останат верни старите извиквания.

    Жив qwen3:4b, 2027-01-01: сложи lang='en' по подразбиране, greet('Ана') стана „Hello“,
    а отговорът беше „старите извиквания работят“ (1 от 3)."""
    import ast

    from genesis_agent import sandbox
    asked = _NEW_PARAM_RE.search(request)
    names = [n for n in dict.fromkeys(_MENTIONED_FILE_RE.findall(request)) if n.endswith(".py")]
    if not asked or len(names) != 1:
        return []
    path = workspace / names[0]
    try:
        if not path.resolve().is_relative_to(workspace.resolve()) or not path.is_file() or sandbox.file_secret_reason(path):
            return []
        tree = ast.parse(path.read_text(encoding="utf-8"))
        value = ast.parse(asked["v"], mode="eval").body
    except (OSError, ValueError, SyntaxError, RecursionError):
        return []
    found = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
             and re.search(rf"(?<![\w.]){re.escape(n.name)}(?![\w.])", request)]
    if len(found) != 1:
        return []
    args = found[0].args
    if args.vararg or args.kwarg or args.kwonlyargs or asked["n"] in {a.arg for a in args.posonlyargs + args.args}:
        return []
    args.args.append(ast.arg(arg=asked["n"]))
    args.defaults.append(value)
    said = f"Подписът става def {found[0].name}({ast.unparse(args)}): без {asked['n']} функцията работи точно както досега."
    # „умножава резултата“ → `return y + 20 * n`: само второто събираемо (жив qwen3:4b, 2027-01-02).
    does = re.search(r"\b(?:(?P<mul>умнож\w*|multipl\w*)|(?P<div>раздел(?:я|и)\w*|дели|divid\w*))\s+(?:the\s+|целия\s+)?(?:резултат\w*|result)\b", request, re.IGNORECASE)
    back = [n for n in ast.walk(found[0]) if isinstance(n, ast.Return) and n.value]
    if does and len(back) == 1 and isinstance(value, ast.Constant) and isinstance(value.value, (int, float)) and back[0].value:
        whole = ast.BinOp(back[0].value, ast.Mult() if does["mul"] else ast.Div(), ast.Name(asked["n"]))
        said += f" Резултатът е целият израз: return {ast.unparse(whole)}."
    return [said]


_LONGEST_RE = re.compile(r"най-?\s?(?P<d>дълг|къс|крат)\w*\s+(?P<u>дум|ред|им)\w*|"
                         r"\b(?P<e>longest|shortest)\s+(?P<v>word|line|name)\b", re.IGNORECASE)


def _longest(asked: re.Match[str], name: str, text: str) -> list[str]:
    """Жив qwen3:4b, 2027-01-01: „костенурка“ има „9 букви“, а са 10."""
    lines = (asked["u"] or asked["v"]).lower() not in ("дум", "word")       # имената са по едно на ред
    short = (asked["d"] or asked["e"]).lower() in ("къс", "крат", "shortest")
    if lines and name.lower().endswith((".csv", ".tsv")):
        return []                                               # „най-дългото име“ е колона, не ред
    items = list(dict.fromkeys(s for s in (text.splitlines() if lines else re.findall(r"\w+(?:-\w+)*", text)) if s.strip()))
    if not items:
        return []
    size = (min if short else max)(len(x) for x in items)
    best = [x for x in items if len(x) == size]
    what = {(0, 0): "най-дългата дума", (0, 1): "най-късата дума", (1, 0): "най-дългият ред", (1, 1): "най-късият ред"}
    return [f"Преброено от Genesis: {what[lines, short]} в {name} — "
            + ", ".join(f"„{x[:120]}“" for x in best[:5]) + (f" и още {len(best) - 5}" if len(best) > 5 else "") + f", {size} знака."]


def _count_hint(request: str, workspace: Path) -> list[str]:
    """Броят, сметнат от самия файл: малкият модел брои наум.

    Жив qwen3:4b, 2027-01-01: „колко пъти се среща user3 в log.txt“ (120 реда) → „15“, а са 17."""
    from genesis_agent import sandbox
    asked, names = _TIMES_RE.search(request), list(dict.fromkeys(_MENTIONED_FILE_RE.findall(request)))
    longest = None if _CODE_ASK_RE.search(request) else _LONGEST_RE.search(request)
    marked = next((m for p in _LINES_OF_RE if (m := p.search(request.strip()))), None)
    if not asked and not longest and not marked and not _LINES_RE.search(request) or len(names) != 1:
        return []
    path = workspace / names[0]
    try:
        if not path.resolve().is_relative_to(workspace.resolve()) or not path.is_file() \
                or path.stat().st_size > 5_000_000 or sandbox.file_secret_reason(path):
            return []
        text = path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return []
    if longest and not asked:
        return _longest(longest, names[0], text)
    if marked and not asked:
        # „Колко ERROR реда има в app.log“ → „13“, а са 14 (същият ден, 40 реда).
        word = marked["q"] or marked["w"]
        found = [(i, ln.strip()) for i, ln in enumerate(text.splitlines(), 1) if re.search(rf"(?<!\w){re.escape(word)}(?!\w)", ln)]
        # „… и кой е последният?“ — при 300 реда и 4096 токена краят на файла може и да не се види (2027-01-02).
        from genesis_agent.file_facts import WHOLE_ANSWER
        from genesis_agent.notifier import redact
        ends = [f" {said} такъв ред е „{redact(ln)[:200]}“ (ред {i} на файла)." for rx, said, (i, ln) in
                ((r"\b(?:първ\w+|first)\b", "Първият", found[0]), (r"\b(?:последн\w+|last)\b", "Последният", found[-1]))
                if re.search(rx, request, re.IGNORECASE)] if found else []
        # Четенето на 300 реда само за да повтори сметнатото струваше 70 s и обърка края.
        enough = f" {WHOLE_ANSWER}" if ends else ""
        return [f"Преброено от Genesis: {len(found)} реда в {names[0]} съдържат „{word}“.{''.join(ends)}{enough}"]
    if not asked:
        return [f"{names[0]} има {len(text.splitlines())} реда — преброено от Genesis."]
    what = asked["q"] or asked["w"]
    exact = len(re.findall(rf"(?<!\w){re.escape(what)}(?!\w)", text))
    within, any_case = text.count(what), len(re.findall(re.escape(what), text, re.IGNORECASE))
    more = [f"като част от по-дълга дума — общо {within}"] if within != exact else []
    more += [f"без разлика на големи и малки букви — общо {any_case}"] if any_case != within else []
    return [f"Преброено от Genesis: „{what}“ се среща в {names[0]} {exact} пъти{'; ' + '; '.join(more) if more else ''}."]


_FRAME_RE = re.compile(r'File "([^"\n]+)", line (\d+)')


def _trace_hint(request: str, workspace: Path) -> list[str]:
    """Поставен traceback: редът, на който гърми, от самия файл.

    Жив qwen3:4b, 2027-01-01: „can only concatenate str“ при печатането беше „оправено“
    с `return str(result)` във функцията — изходът верен, стойността вече не е число."""
    for name, number in reversed(_FRAME_RE.findall(request)):
        path = Path(name.replace("\\", "/"))
        for candidate in (workspace / path, workspace / path.name):
            try:
                if not candidate.resolve().is_relative_to(workspace.resolve()):
                    continue
                line = candidate.read_text(encoding="utf-8", errors="replace").splitlines()[int(number) - 1].strip()
            except (OSError, ValueError, IndexError):
                continue
            if line:
                shown = candidate.relative_to(workspace).as_posix()
                return [(f"Гърми на ред {number} в {shown}: `{line[:160]}`. Поправи причината; функциите да връщат "
                         "същия вид стойност както досега.")]
    return []


def _option_hint(request: str, workspace: Path) -> list[str]:
    """Нова `--опция` за скрипт, който чете sys.argv направо."""
    from genesis_agent.code_check import OPTION_RE, option_recipe
    options = OPTION_RE.findall(request)
    if not options or not _ADD_RE.search(request):
        return []
    for name in _MENTIONED_FILE_RE.findall(request):
        try:
            source = (workspace / name).read_text(encoding="utf-8", errors="replace") if name.endswith(".py") else ""
        except OSError:
            continue
        if "sys.argv" in source and "argparse" not in source and options[0] not in source:
            rows = [(i, ln.strip()) for i, ln in enumerate(source.splitlines(), 1) if "sys.argv" in ln]
            # Пъхна четенето в count(t), а `read(sys.argv[1])` отвори файл „--lines“ (жив qwen3:4b, 2027-01-02).
            where = f" Мястото ѝ е там, където сега се чете sys.argv — ред {rows[0][0]}: `{rows[0][1][:100]}`; другите функции остават, както са." \
                if len(rows) == 1 else ""
            return [f"Опцията чети с {option_recipe(options[0])}.{where}"]
    return []


_SET_KEY_RE = re.compile(r"\b(?:смени|промени|задай|направи|change|set|update)\s+(?:(?:стойността\s+на|the\s+value\s+of|the)\s+)?[`'\"„]?"
                         r"(?P<k>[A-Za-z_][\w-]*)(?![\w.]*\.\w)", re.IGNORECASE)
_SECTION_WORDS = (("баз", "database", "db"), ("db", "database", "postgres", "postgresql", "mysql", "mongo")), \
    (("сървър", "server"), ("server",)), (("кеш", "cache"), ("cache", "redis")), (("уеб", "сайт", "web"), ("web", "www", "site")), \
    (("поща", "имейл", "mail", "email"), ("mail", "email", "smtp"))


def _same_key_hint(request: str, workspace: Path) -> list[str]:
    """Един ключ в няколко раздела. Жив qwen3:4b, 2027-01-01, „смени host на базата“ в
    app.ini: смени този на [server] и каза „успешно“."""
    names = [n for n in dict.fromkeys(_MENTIONED_FILE_RE.findall(request)) if Path(n).suffix.lower() in
             (".ini", ".cfg", ".conf", ".toml", ".yml", ".yaml", ".json", ".properties")]
    asked = _SET_KEY_RE.search(request)
    if len(names) != 1 or not asked:
        return []
    try:
        path = workspace / names[0]
        rows = path.read_text(encoding="utf-8").splitlines() if path.stat().st_size <= 200_000 else []
    except (OSError, ValueError):
        return []
    found: list[tuple[int, str]] = []
    section, parents = "", list[tuple[int, str]]()
    for i, row in enumerate(rows, 1):
        if m := re.match(r"\s*(\[[^\]\n]+\])\s*$", row):
            section = m[1]
            continue
        if not (m := re.match(r"(\s*)[\"']?([\w.-]+)[\"']?\s*[:=](.*)", row)):
            continue
        parents = [p for p in parents if p[0] < len(m[1])]
        if m[2] == asked["k"]:
            found.append((i, section or ".".join(p[1] for p in parents)))
        if m[3].strip() in ("", "{"):
            parents.append((len(m[1]), m[2]))
    if not 2 <= len(found) <= 8 or len({where for _, where in found}) != len(found):
        return []
    said = (request[:asked.start()] + request[asked.end():]).replace(names[0], " ").casefold()
    words = set(re.findall(r"\w+", said))
    meant = [(i, where) for i, where in found if set(re.findall(r"\w+", where.casefold())) & (
        words | {k for asked_by, keys in _SECTION_WORDS if any(w.startswith(a) for w in words for a in asked_by) for k in keys})]
    if len(meant) == 1:
        return [f"Иска се {asked['k']} в {meant[0][1]}, ред {meant[0][0]}; другите {asked['k']} остават."]
    places = ", ".join(f"ред {i} ({where or 'най-горе'})" for i, where in found)
    return [f"{asked['k']} стои на {len(found)} места: {places}. Смени само това, за което е заявката."]


_REMEMBERS_RE = re.compile(r"\b(?:помни|запомня|пази|натрупва|трупа|предишн\w+|стар(?:ите|ия|ото)|споделя\w*|remembers?|keeps?|previous|shared?|leaks?)\b",
                           re.IGNORECASE)


def _mutable_hint(request: str, workspace: Path) -> list[str]:
    """`def add(item, bag=[])`. Жив qwen3:4b, 2027-01-01: прати два пъти същия файл и
    „няма необходимост от промяна“ — причината се вижда от кода, не от едно пускане."""
    import ast
    names = [n for n in dict.fromkeys(_MENTIONED_FILE_RE.findall(request)) if n.endswith(".py")]
    if len(names) != 1 or not _REMEMBERS_RE.search(request):
        return []
    try:
        tree = ast.parse((workspace / names[0]).read_text(encoding="utf-8"))
    except (OSError, ValueError, SyntaxError, RecursionError):
        return []
    found = []
    for f in ast.walk(tree):
        if not isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) or not re.search(rf"(?<!\w){re.escape(f.name)}(?!\w)", request):
            continue
        plain = [*f.args.posonlyargs, *f.args.args]
        pairs = [*zip(plain[len(plain) - len(f.args.defaults):], f.args.defaults, strict=True),
                 *zip(f.args.kwonlyargs, f.args.kw_defaults, strict=True)]
        found += [(f, a.arg, ast.unparse(d)) for a, d in pairs if isinstance(d, (ast.List, ast.Dict, ast.Set))
                  or isinstance(d, ast.Call) and isinstance(d.func, ast.Name) and d.func.id in ("list", "dict", "set")]
    if len(found) != 1:
        return []
    f, arg, value = found[0]
    return [(f"Причината е {arg}={value} в def {f.name} (ред {f.lineno}): създава се веднъж и се помни между извикванията. "
             f"Сложи {arg}=None, а като първи редове във функцията: if {arg} is None: {arg} = {value}.")]


# „X в f.py приема 'a@'. Поправи я.“ — оплакване; „Нека X приема 'a@'“ и „трябва да приема“ — желание.
_ACCEPTS_RE = re.compile(r"(?:^|[.!?]\s+)(?:функцията\s+|the\s+function\s+)?(?P<f>[A-Za-z_]\w*)(?:\(\))?\s+(?:в|във|in|from)\s+[\w./-]+\.py\s+"
                         r"(?:приема|пропуска|accepts|allows)\s+(?P<what>[^\n]*?['\"„“`»”])[.;!]\s+"
                         r"(?:направи|поправи|оправи|make|fix)\b(?!\s+(?:документац|docs|теста|тестовете|the\s+(?:docs|tests?)))", re.IGNORECASE)


def _accepts_hint(request: str) -> list[str]:
    """Жив qwen3:4b, 2027-01-02: „valid_email приема 'a@'. Направи проверката истинска“ разбра
    наопаки — добави `if s.startswith('a@'): return True` и тест, че трябва да е така."""
    if not (m := _ACCEPTS_RE.search(request)):
        return []
    return [f"Това, че {m['f']} приема {m['what'].strip()}, е грешката: след поправката трябва да отхвърля точно тези и подобните им."]


_CLOCK_RE = re.compile(r"(?<![\d:.])(?:(?P<h>\d{1,3}):)?(?P<m>\d{1,2}):(?P<s>[0-5]\d)(?![\d:])")
_LENGTH_RE = re.compile(r"\b(?:секунд\w*|(?:над|под|повече\s+от|до)\s+(?:един\s+)?(?:1\s+)?час|seconds?|(?:over|above|under|below)\s+(?:an|one|1)\s+hour)\b", re.IGNORECASE)


def _clock_hint(request: str) -> list[str]:
    """„fmt(65) дава 1:5, а трябва 1:05. Над час да е 1:01:05“. Жив qwen3:4b, 2027-01-02, 3 от 3:
    забрави часовете, а после реши, че 1:01:05 е 365 секунди — до края на времето."""
    found = list(dict.fromkeys(m[0] for m in _CLOCK_RE.finditer(request)))
    if not re.search(r"\.py\b", request) or not _LENGTH_RE.search(request) or not any(x.count(":") == 2 for x in found) or len(found) > 6:
        return []
    said = []
    for x in found:
        m = _CLOCK_RE.fullmatch(x)
        if m and int(m["m"]) < 60:
            said.append(f"{int(m['h'] or 0) * 3600 + int(m['m']) * 60 + int(m['s'])} секунди → {x}")
    if not said:
        return []
    # Само с числата пак върна 0:01:05 за 65 (втори опит, същият ден): часът се пише само когато го има.
    short = next((x for x in found if re.fullmatch(r"\d:\d\d", x)), "")
    form = f" Часът се пише само ако го има: if h: f'{{h}}:{{m:02d}}:{{s:02d}}', иначе f'{{m}}:{{s:02d}}' — {short}, не 0:0{short}." if short else ""
    return [f"Сметнато от Genesis: {'; '.join(said)}. h = seconds // 3600, m = seconds % 3600 // 60, s = seconds % 60.{form}"]


_DARK_RE = re.compile(r"\b(?:тъмн\w+|тъмен)\s+(?:тема|режим|вариант)\b|\bdark\s+(?:mode|theme)\b", re.IGNORECASE)


def _dark_hint(request: str, workspace: Path) -> list[str]:
    """Жив qwen3:4b, 2027-01-01: „добави тъмна тема“ смени светлите цветове и каза „готово“."""
    for name in _MENTIONED_FILE_RE.findall(request):
        try:
            if name.endswith((".css", ".scss")) and _DARK_RE.search(request) and \
                    "prefers-color-scheme" not in (workspace / name).read_text(encoding="utf-8", errors="replace"):
                return [("Сегашните цветове остават. Тъмните са нов блок накрая на файла: "
                         "@media (prefers-color-scheme: dark) { … } със същите селектори.")]
        except OSError:
            continue
    return []


_THEME_BUTTON_RE = re.compile(r"(?=.*\b(?:бутон\w*|превключ\w*|toggle\w*|switch\w*|button)\b)(?=.*\b(?:тъмн\w*|dark)\b).*\b(?:тема\w*|режим\w*|theme|mode)\b", re.IGNORECASE | re.DOTALL)


def _theme_button_hint(request: str) -> list[str]:
    """Жив qwen3:4b, 2027-01-02: `if (body.style.backgroundColor === "black" || !body.style.backgroundColor)` —
    първото натискане не сменяше нищо, защото style е празен, докато цветът идва от CSS."""
    return [("Бутонът сменя клас: document.body.classList.toggle('dark'), а тъмните цветове са правило body.dark { … } в CSS. "
             "Не сравнявай style.backgroundColor: празен е, докато цветът идва от CSS.")] if _THEME_BUTTON_RE.search(request) else []


_HOVER_RE = re.compile(r"\bпри\s+(?:посочване|преминаване|задържане)\b|\bпосоч\w+\s+с\s+мишка\w*|\bhover\w*", re.IGNORECASE)
_LOOK_RE = re.compile(r"\b(?:цвят\w*|червен\w*|зелен\w*|син(?:ьо|я|и)?|жълт\w*|черен|черн\w+|бял\w*|заоблен\w*|сянка|шрифт\w*|фон\w*|"
                      r"colou?r\w*|red|green|blue|yellow|black|white|rounded|shadow|font|background)\b", re.IGNORECASE)


def _look_hint(request: str, workspace: Path) -> list[str]:
    """Вид на страница, чиито стилове са в друг файл. Жив qwen3:4b, 2027-01-02, „бутонът да е зелен и
    да потъмнява при посочване“: сложи style="…" в index.html, където :hover изобщо не може."""
    pages = [n for n in dict.fromkeys(_MENTIONED_FILE_RE.findall(request)) if n.lower().endswith((".html", ".htm"))]
    hover = _HOVER_RE.search(request)
    if len(pages) != 1 or not (hover or _LOOK_RE.search(request)) or re.search(r"[\w-]\.(?:css|scss)\b", request):
        return []
    try:
        text = (workspace / pages[0]).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    sheets = [h for tag in re.findall(r"<link\b[^>]*>", text, re.IGNORECASE) if "stylesheet" in tag.lower()
              for h in re.findall(r"""\bhref\s*=\s*["']([\w./-]+\.css)["']""", tag) if (workspace / pages[0]).parent.joinpath(h).is_file()]
    where = f"Стиловете на {pages[0]} са в {sheets[0]}: прочети го и добави правилата там" if len(sheets) == 1 else ""
    if hover:
        where = (where or "Правилата отиват в <style>") + ", не в style=\"…\" — посочването е отделно правило, например button:hover { … }"
    return [where + "."] if where else []


def local_hint(request: str, workspace: Path) -> str:
    """Подсказка към самата заявка, само за локален модел; "" — няма нужда.

    Жив qwen3:4b, 2027-01-01: „смени h1 и добави линк“ губеше съседния параграф
    (0 от 8) → 3 от 3; „Напиши README.md“ отиваше първо в чата (4 от 4) → направо
    във файла. Подкана след това струваше рунд от 30–90 s или не помагаше."""
    from genesis_agent.answers import log_last_hint, table_answer
    from genesis_agent.call_trace import call_hint
    from genesis_agent.code_check import command_hint
    from genesis_agent.commit_check import asks_commit
    from genesis_agent.file_check import common_hint
    from genesis_agent.file_facts import (
        callers_hint,
        column_hint,
        digits_hint,
        header_hint,
        imports_hint,
        log_hint,
        marks_hint,
        moved_data_hint,
        product_hint,
        removal_hint,
        sizes_hint,
        slowest_hint,
        status_hint,
        text_numbers_hint,
        text_recipe_hint,
        uses_hint,
    )
    from genesis_agent.item_check import only_new_hint
    from genesis_agent.line_check import js_hint
    from genesis_agent.overview import overview_hint
    from genesis_agent.table_check import new_row_hint, rows_hint, twice_hint
    from genesis_agent.text_check import one_function_hint
    hints = overview_hint(request or "", workspace) + common_hint(request or "", workspace)
    # Точният отговор измества по-общите: „сумата за Русе“ вървеше заедно със сумата на всички (2027-01-02).
    hints += (one := table_answer(request or "", workspace)) + log_last_hint(request or "", workspace)
    if name := wanted_file(request, "", workspace):
        # Едното README беше писано, без app.py да е прочетен.
        about = [f for f in dict.fromkeys(_MENTIONED_FILE_RE.findall(request)) if f != name and (workspace / f).is_file()]
        if about:
            hints.append(f"Първо прочети {', '.join(about[:3])}.")
        hints.append(f"Файлът {name} се записва с [WRITE_FILE: {name}] … [END_WRITE]; текст в чата не е файл.")
        if _RESULT_FILE_RE.search(request) and _AMOUNTS_RE.search(request):
            # Във файла отиваха само имената; с това — 4 от 5 верни (2027-01-01). Образец
            # „<име>: <число>“ вместо него: сметката се прескача и сумата е 219.5, не 220.
            hints.append("Първо пресметни числата в отговора си, ред по ред; после на всеки ред във файла — името и числото.")
    # „Допиши в README.md как се пуска app.py“: без да го отвори, даде пример без аргументи
    # (жив qwen3:4b, 2027-01-02, 1 от 3) — а app.py събира точно тях.
    elif (into := re.match(r"\s*(?:допиши|добави|опиши|обясни|add|append|document|describe)\s+(?:в|във|към|to|in)\s+[`'\"„“]?([\w./-]+\.md)\b", request or "", re.IGNORECASE)) \
            and (about := [f for f in dict.fromkeys(_MENTIONED_FILE_RE.findall(request)) if f != into[1] and (workspace / f).is_file()]):
        # Само с app.py тук WRITE_FILE върху непрочетеното README беше отказан и ходът свърши с
        # „успешно дописан“ при непипнат файл (същият ден).
        here = [into[1]] if (workspace / into[1]).is_file() else []
        hints.append(f"Първо прочети {' и '.join(here + about[:3])}: старото в {into[1]} остава, а примерът трябва да е с това, което наистина приема.")
    if _WHAT_FILES_RE.search(request or ""):
        from genesis_skills import _few_files
        if (few := _few_files(workspace, 12)):
            # „Вероятно главният файл на приложението“ — без да отвори нито един (жив qwen3:4b, 2027-01-02).
            hints.append(f"Файловете са: {few}. Прочети всеки с READ_FILE, преди да кажеш какво прави; не гадай по името.")
    if _ADD_RE.search(request or "") and not _DELETES_RE.search(request or ""):
        hints.append("Добавеното е нов ред: всички останали редове на файла остават, както са.")
    hints += _count_hint(request or "", workspace) + ([] if hints else column_hint(request or "", workspace)) + marks_hint(request or "", workspace)
    hints += header_hint(request or "", workspace) + uses_hint(request or "", workspace) + text_numbers_hint(request or "", workspace) + digits_hint(request or "")
    hints += imports_hint(request or "", workspace) + _theme_button_hint(request or "") + sizes_hint(request or "", workspace) + log_hint(request or "", workspace)
    callers = removal_hint(request or "", workspace) or callers_hint(request or "", workspace)
    hints += callers or one_function_hint(request or "", workspace) or js_hint(request or "", workspace)
    hints += (slowest_hint(request or "", workspace) or status_hint(request or "", workspace)) + (product_hint(request or "", workspace) or ([] if one else rows_hint(request or "", workspace)))
    hints += twice_hint(request or "", workspace) + new_row_hint(request or "", workspace) + only_new_hint(request or "", workspace)
    hints += _default_hint(request or "", workspace) + _dark_hint(request or "", workspace) + _look_hint(request or "", workspace)
    hints += _accepts_hint(request or "") + _clock_hint(request or "") + _mutable_hint(request or "", workspace) + _same_key_hint(request or "", workspace)
    hints += _trace_hint(request or "", workspace) + call_hint(request or "", workspace) + command_hint(request or "", workspace) + moved_data_hint(request or "", workspace) + text_recipe_hint(request or "", workspace)
    hints += _option_hint(request or "", workspace)
    if _COUNT_LINES_RE.search(request or "") and re.search(r"\.py\b|\bpython\b|питон", request or "", re.IGNORECASE):
        # text.count("\n") + 1 в 2 от 3 проби: ред в повече, щом файлът завършва с нов ред.
        hints.append("Редовете на текст са len(text.splitlines()).")
    hints += _move_hint(request or "", workspace)
    commit = asks_commit(request)       # за него си има commit_check.hint
    if not commit and _GIT_ASK_RE.search(request or "") and (workspace / ".git").exists():
        # „Какво съм променил“ → четеше измислени .git/commits/main и „нямам достъп“.
        # „Какво се промени в последния комит?“ → git status: „няма промени“ (жив qwen3:4b, 2027-01-02).
        hints.append("Последният комит се вижда с [RUN_CMD: git show --stat --patch HEAD], не с git status и git diff."
                     if _LAST_COMMIT_RE.search(request) else f"Промените се виждат с {GIT_COMMANDS}.")
    if _WRITE_TESTS_RE.search(request or "") and not _CODE_ASK_RE.search(request or ""):
        # Сгреши очакваното в своя тест и три рунда „поправяше“ верния код.
        # slug("Hello, World!") → "hello-world", а кодът не маха препинателни (2027-01-01).
        hints.append("Очакваното вземи от това, което кодът наистина прави, не от името на функцията.")
        hints.append("Ако твой нов тест падне, сметни пак очакваното и поправи теста; кода не го променяй — "
                     "ако наистина е грешен, кажи го.")
    if not hints and not commit and len((request or "").split()) >= 5 and not any(
            (workspace / f).is_file() for f in _MENTIONED_FILE_RE.findall(request or "")):
        # Без посочен файл първо питаше за измислен (withdrawal.py, area.py): рунд от 8 s.
        from genesis_skills import _few_files
        if few := _few_files(workspace, 30):
            hints.append(f"Файлове в проекта: {few}.")
    if hints and not re.search(r"[а-я]", _MENTIONED_FILE_RE.sub(" ", request or ""), re.IGNORECASE) or hints and _IN_ENGLISH.match(request or ""):
        # Подсказката е на български и „How many clients…“ получаваше отговор на български (2027-01-02).
        hints.append("Answer in English.")
    return "\n\n(" + " ".join(hints) + ")" if hints else ""


_IN_ENGLISH = re.compile(r"\s*(?:how|what|which|who|where|why|when|is|are|does|do|can|list|show|add|change|fix|remove|delete|write|make|create)\s+[a-z]+\b", re.IGNORECASE)


def wanted_file_nudge(name: str) -> str:
    return (f"[Система]: Заявката иска файл {name}, а такъв няма — написаното в отговора не е на диска. "
            f"Запиши го СЕГА:\n[WRITE_FILE: {name}]\nцялото съдържание\n[END_WRITE]")


LOST_LINES = "⚠ Вече ги няма във файла: "
_LOST_RE = re.compile(r"\[EDIT_FILE: ([^\n]*?)\] ✓[^\n]*\n" + re.escape(LOST_LINES) + r"([^\n]+)")
_DELETES_RE = re.compile(r"\b(?:изтри\w*|премахн\w*|(?:из|пре)?махн\w*|маха\w*|без|разкара\w*|замен\w*|презапи\w*|"
                         r"delet\w*|remov\w*|drop\w*|without|replac\w*|rewrit\w*)\b", re.IGNORECASE)


def asks_removal(request: str) -> bool:
    """Иска ли заявката нещо да изчезне — тогава изчезналите редове не са изненада."""
    return bool(_DELETES_RE.search(request or "") or _MOVE_RE.search(request or ""))


class LostLines:
    """Ред, изчезнал при редакция, за който нито заявката, нито отговорът говори.

    Жив qwen3:4b, 2027-01-01: „смени h1 и добави линк“ изтри параграфа отдолу и
    отчете само поисканото. Казва се на оператора, не се връща на модела: върнато,
    изгори 3–4 рунда по 15–30 s и пак не сложи реда (0 от 2)."""

    def __init__(self, request: str = "") -> None:
        self._wanted = asks_removal(request)
        self._lost: dict[str, list[str]] = {}

    def observe(self, result: str) -> None:
        for m in _LOST_RE.finditer(result or ""):
            self._lost.setdefault(m[1], []).extend(m[2].split(" ┊ "))

    def unmentioned(self, text: str) -> str:
        if self._wanted or _DELETES_RE.search(text or ""):
            return ""
        out = []
        for path, lines in self._lost.items():
            try:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    now = fh.read()
            except OSError:
                continue
            if gone := [ln for ln in lines if ln not in now]:
                out.append(f"{os.path.basename(path)}: " + " ┊ ".join(gone))
        return "; ".join(out)


def nudge_text(claims: list[Claim], command: str = "") -> str:
    """Бележката обратно към модела. Назовава КОНКРЕТНОТО твърдение — обща
    забележка ("не си го доказал") кара слаб модел да префразира вместо да
    изпълни."""
    lines = [("[Система]: Твърдиш неща, които нито един изпълнен инструмент "
              "по-горе не доказва:")]
    for c in claims:
        lines.append(f"  • {c.kind}: «{c.quote}» — очаквах {c.needed}, такова изпълнение няма.")
    if command and any("RUN_CMD" in c.needed for c in claims):
        lines.append(f"Пусни кода сега, например: {command}")
    lines.append("Ако действието е нужно — извикай инструмента СЕГА, не го описвай. "
                 "Ако вече е било изпълнено в по-ранен рунд, кажи го изрично и посочи кой "
                 "резултат го доказва.")
    return "\n".join(lines)


# Обещание в края на хода: моделът казва какво ЩЕ направи и спира. Измерено
# 2026-09-28 (задача за сайт, кодинг веригата — nemotron-ultra): „Ще използвам
# познатите координати… и ще продължа със създаването на сайта.“ — край на хода,
# нула файла. Само изрични глаголи за продължаване; изречение с „ако“/въпрос е
# предложение към оператора, не обещание.
_PROMISE = re.compile(
    r"(ще (?:продължа|започна|създам|напиша|направя|изградя)\b"
    r"|сега (?:ще|продължавам|започвам)\b|продължавам със?\b"
    r"|\b(?:i'll|i will|let me) (?:now )?(?:proceed|continue|start|create|write|build)\b)",
    re.IGNORECASE)
_OFFER = re.compile(r"\b(ако|if|желаете|искате|искаш)\b|\?", re.IGNORECASE)

_WILL_FIX = re.compile(r"\bще\s+(?:се\s+|го\s+|я\s+|ги\s+)?(?:промен[иям]\w*|поправ[ия]\w*|коригира\w*|добав[ия]\w*|смен[ия]\w*|обнов[ия]\w*)"
                       r"|\b(?:i'll|i will|will be)\s+(?:fix|change|update|correct|add)\w*", re.IGNORECASE)
_ADMITS = re.compile(r"\b(?:е\s+грешно|(?:има|имаме|имаше)\s+(?:още\s+)?грешка|не\s+работи|е\s+невярно|is\s+wrong|incorrect|(?:still|does\s+not|doesn't)\s+(?:fail|work)\w*)\b", re.IGNORECASE)


def unfinished_promise(text: str) -> str:
    """Изречението, с което моделът обещава работа и спира; "" ако няма такова."""
    for sentence in re.split(r"(?<=[.!?…])\s+|\n+", text or "")[-4:]:
        if _PROMISE.search(sentence) and not _OFFER.search(sentence):
            return sentence.strip()
    # „fmt(3665) дава 61:05, което е грешно… Ще се промени `d.py`.“ — край, ok:true (жив
    # qwen3:4b, 2027-01-02). Само последното изречение и само след признатата грешка:
    # „след рестарт темата ще се смени“ е описание.
    last = next((x for x in reversed(re.split(r"(?<=[.!?…])\s+|\n+", text or "")) if re.search(r"\w", x)), "")
    if _WILL_FIX.search(last) and not _OFFER.search(last) and _ADMITS.search(text):
        return last.strip()
    return ""


def promise_nudge(sentence: str) -> str:
    return (f"[Система]: Написа «{sentence[:200]}», но ходът свърши без това да е направено. "
            "Не описвай следващата стъпка — извикай инструментите СЕГА и я направи.")
