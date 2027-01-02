"""
genesis_agent/tool_schemas.py — OpenAI-формат tool schemas за native function-calling.

Едно и също множество инструменти вече има ДВЕ лица:
  1. Текстови тагове ([RUN_CMD: ...]) — регекс парсене в genesis_skills.py,
     работи навсякъде (дори локални модели без function-calling), но е
     крехко (моделът може да сгреши синтаксиса/името на функцията).
  2. Native OpenAI `tools=[...]` — по-надеждно (структуриран JSON, моделът
     не може да обърка синтаксиса на самия таг), но не всеки доставчик/модел
     го поддържа (проверено наживо 2026-07-25, виж config.yaml supports_tools).

И двата пътя изпълняват СЪЩИЯ код (genesis_skills._tool_*) — само форматът
на извикването/резултата е различен. Тук дефинираме само схемите; диспечът
на native извиквания е в genesis_skills.dispatch_tool_call().
"""
from __future__ import annotations

import ast
import csv
import difflib
import itertools
import json
import re
import textwrap
from typing import Any

FULL_TOOLS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "READ_FILE",
            "description": "Read a file: the first 8000 chars, or a numbered range with offset "
                           "(1-indexed line) + limit (lines) — needed past ~150 lines and before editing there.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "offset": {"type": "integer"},
                    "limit": {"type": "integer"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "GLOB",
            "description": "Find files by name, e.g. '**/*.py' (contents: SEARCH_CODE).",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string"},
                    "path": {"type": "string", "description": "default: workspace"},
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "WRITE_FILE",
            "description": "Create or overwrite a whole file. An existing file must be read "
                           "first in this session, or it is refused. Partial change: EDIT_FILE.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                    "exact": {"type": "boolean", "description": "true: as given (CRLF→LF, no BOM)"},
                },
                "required": ["path", "content"],
            },
        },
    },
    # ── Работа по ЧУЖД код (design note, 2026-07-30) ──────────────────────────────
    # WRITE_FILE презаписва целия файл. Върху файл, който агентът сам е написал,
    # това е нормално; върху чужд модул от 2000 реда значи "препиши го по памет"
    # и всичко незапомнено изчезва тихо. EDIT_FILE е закотвена замяна: anchor-ът
    # трябва вече да съществува, да е уникален, и резултатът трябва още да се
    # парсва — иначе файлът НЕ се пипа. Виж genesis_agent/code_edit.py.
    {
        "type": "function",
        "function": {
            "name": "EDIT_FILE",
            "description": "Replace an exact snippet of an existing file; returns the diff. "
                           "'old' must occur once, whitespace included (add context lines). An "
                           "edit breaking Python syntax is refused. Prefer over WRITE_FILE for "
                           "files you didn't just write.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "old": {"type": "string"},
                    "new": {"type": "string"},
                    "replace_all": {"type": "boolean"},
                },
                "required": ["path", "old", "new"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "SEARCH_CODE",
            "description": "Regex search in file contents (grep -rn) — find code before reading.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string"},
                    "path": {"type": "string", "description": "default: workspace"},
                    "glob": {"type": "string", "description": "e.g. *.py"},
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "REPO_MAP",
            "description": "Project summary: language, layout, entry points, test command, "
                           "git. Call first on an unfamiliar codebase.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "default: workspace"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "RUN_CMD",
            "description": "Run a shell command through the sandbox (dangerous ones ask the "
                           "operator or are blocked).",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string"},
                    "background": {"type": "boolean",
                                   "description": "true for a dev server/watcher: returns an id "
                                                  "at once; BG_OUTPUT reads it, BG_KILL stops it"},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "WEB_FETCH",
            "description": ("Read one web page as text (docs, changelogs, API references). "
                            "WEB_SEARCH finds pages, this reads one. Internal addresses are refused."),
            "parameters": {"type": "object", "properties": {
                "url": {"type": "string"}},
                "required": ["url"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "EXPLORE",
            "description": ("A read-only sub-agent answers a question about the code (where is X, "
                            "who calls Y) from its OWN context, with path:line references. Use it "
                            "instead of many SEARCH_CODE/READ_FILE calls on code you haven't seen."),
            "parameters": {"type": "object", "properties": {
                "question": {"type": "string"}},
                "required": ["question"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "TODO_WRITE",
            "description": ("Task list shown to the operator, for work with 3+ steps: write it "
                            "all first, then rewrite as you go — one item in_progress, each "
                            "completed as soon as done."),
            "parameters": {"type": "object", "properties": {
                "todos": {"type": "array", "items": {"type": "object", "properties": {
                    "content": {"type": "string"},
                    "status": {"type": "string",
                               "enum": ["pending", "in_progress", "completed"]}},
                    "required": ["content", "status"]}}},
                "required": ["todos"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "BG_OUTPUT",
            "description": "New output of a background command and whether it still runs; "
                           "without id, the list of them.",
            "parameters": {"type": "object",
                           "properties": {"id": {"type": "string"}}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "BG_KILL",
            "description": "Stop a background command (and its children).",
            "parameters": {"type": "object",
                           "properties": {"id": {"type": "string"}}, "required": ["id"]},
        },
    },
    # ── Питане при неяснота (design note, 2026-07-27) ──────────────────────────────
    # Дотук "питай, ако не си сигурен" беше само инструкция в промпта, която се
    # бореше с далеч по-силната "ПРАВИ, не връщай списък със задачи" — и губеше.
    # Реален докладван случай: помолен да премести снимки, агентът гадаеше
    # кои/откъде/накъде вместо да попита, и на третия опит тръгна по грешните
    # файлове. Питането трябва да е ИНСТРУМЕНТ (евтин, легитимен, спира цикъла),
    # не поведение, което моделът трябва да си пробие сам срещу промпта.
    {
        "type": "function",
        "function": {
            "name": "ASK_USER",
            "description": "Ask the user and wait. Use BEFORE acting when it is unclear which "
                           "files, from/to where, or overwrite vs keep — never guess on a bulk "
                           "or destructive operation.",
            "parameters": {
                "type": "object",
                "properties": {
                    "question": {"type": "string", "description": "in the user's language"},
                    "options": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["question"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "WEB_SEARCH",
            "description": "Search the web and return raw result snippets.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "RESEARCH",
            "description": "Answer a fact from the web: reads top pages, returns answer + source "
                           "URLs. Prefer over WEB_SEARCH for facts.",
            "parameters": {
                "type": "object",
                "properties": {"question": {"type": "string"}},
                "required": ["question"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "LIST_DIR",
            "description": "List the contents of a directory.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "USE_SKILL",
            "description": "Run a verified library skill (name or description). Without "
                           "driver_code: lists its functions; driver_code is Python calling them "
                           "by name (no import). Try before writing a common utility.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name_or_query": {"type": "string"},
                    "driver_code": {"type": "string"},
                },
                "required": ["name_or_query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "DELEGATE",
            "description": "Hand a self-contained coding task to a sub-agent mission that "
                           "writes and verifies new code (heavier than USE_SKILL).",
            "parameters": {
                "type": "object",
                "properties": {"goal": {"type": "string"}},
                "required": ["goal"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "BROWSE",
            "description": "Open a URL in an isolated headless browser (no saved logins). "
                           "Returns title, text and numbered clickable/fillable elements.",
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string"}},
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "BROWSER_READ",
            "description": "Re-read the current browser page (e.g. after a click).",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "BROWSER_CLICK",
            "description": "Click an element from the numbered list returned by BROWSE/BROWSER_READ. "
                           "Payment/order-confirmation buttons are always blocked.",
            "parameters": {
                "type": "object",
                "properties": {"index_or_text": {"type": "string"}},
                "required": ["index_or_text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "BROWSER_TYPE",
            "description": "Type text into a field from the numbered element list. "
                           "Password/card/CVV fields are always blocked.",
            "parameters": {
                "type": "object",
                "properties": {
                    "index_or_text": {"type": "string"},
                    "text": {"type": "string"},
                },
                "required": ["index_or_text", "text"],
            },
        },
    },
    # ── Памет за РАБОТАТА (design note, 2026-07-25) ────────────────────────────────
    # Дотук Genesis нямаше НИТО ЕДИН инструмент за запис в собствената си
    # памет — само четеше инжектираното при старт, значи всяка сесия
    # започваше с амнезия за същината на работата.
    {
        "type": "function",
        "function": {
            "name": "REMEMBER",
            "description": "Save a decision (value + why) or a user preference (topic + "
                           "value) for every future session, as soon as it is clear.",
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["decision", "preference"]},
                    "topic": {"type": "string"},
                    "value": {"type": "string"},
                    "why": {"type": "string"},
                },
                "required": ["kind", "value"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "TASK_ADD",
            "description": "Open a work thread that survives sessions, for anything left "
                           "unfinished.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "next_step": {"type": "string"},
                },
                "required": ["title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "TASK_UPDATE",
            "description": "Update a thread's status or next step; done as soon as finished.",
            "parameters": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "from TASK_LIST"},
                    "status": {"type": "string", "enum": ["open", "blocked", "done"]},
                    "next_step": {"type": "string"},
                },
                "required": ["id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "TASK_LIST",
            "description": "List work threads (default: open ones).",
            "parameters": {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["open", "blocked", "done", "all"]},
                },
            },
        },
    },
]

_BROWSER_TOOLS = frozenset({"BROWSE", "BROWSER_READ", "BROWSER_CLICK", "BROWSER_TYPE"})


def browser_available() -> bool:
    """Инсталиран ли е extra-то `[browser]` (playwright)."""
    import importlib.util
    return importlib.util.find_spec("playwright") is not None


# Без playwright четирите браузърни схеми са ~1100 знака във ВСЯКО обръщение
# за инструменти, които могат само да върнат грешка — и канят модела да ги
# пробва. Премахват се от списъка, не от кода: с `[browser]` се връщат сами.
if not browser_available():
    FULL_TOOLS = [t for t in FULL_TOOLS if t["function"]["name"] not in _BROWSER_TOOLS]


def fit_system_prompt(prompt: str) -> str:
    """Маха абзаца „BROWSER SAFETY" от config.yaml, когато браузърът го няма —
    правила за инструменти, които моделът не вижда, са чист разход."""
    if browser_available():
        return prompt
    import re
    return re.sub(r"BROWSER SAFETY — NON-NEGOTIABLE:.*?\n\s*\n", "", prompt, count=1, flags=re.DOTALL)

# Read-only подмножество — за автономни мисии (autonomous_loop.py), където
# писане/команди минават през отделния code-generation път, не през tool tags.
READONLY_TOOLS: list[dict] = [
    t for t in FULL_TOOLS
    if t["function"]["name"] in {"READ_FILE", "WEB_SEARCH", "RESEARCH", "LIST_DIR", "GLOB"}
]

# Мисии (design note, 2026-07-25, "мисиите с реални умения"): READONLY_TOOLS +
# USE_SKILL — Brain-ът вече може РЕАЛНО да извика съществуващо умение по
# време на генериране (не само да получи кода му инжектиран в промпта през
# build_context композицията). Умишлено БЕЗ RUN_CMD/WRITE_FILE/DELEGATE/
# browser — мисията произвежда Python код като краен резултат (после минава
# през run_python_subprocess + verifier), не sandbox странични ефекти по
# време на самото съставяне.
MISSION_TOOLS: list[dict] = READONLY_TOOLS + [
    t for t in FULL_TOOLS if t["function"]["name"] == "USE_SKILL"
]
# Имената, които мисията предлага на модела — и единствените, които изпълнява
# (одит 2026-10-22): името в native tool_call идва от модела и отиваше направо
# в dispatch_tool_call — мисия с read-only инструменти записа new_module.py и
# пусна `echo pwned > marker.txt`. И двата цикъла на мисиите (autonomous_loop,
# orchestrator) питат тук; текстовият път вече пазеше това
# (genesis_skills.parse_and_execute_readonly_tools).
MISSION_TOOL_NAMES: frozenset[str] = frozenset(t["function"]["name"] for t in MISSION_TOOLS)


def mission_tool_refusal(name: str) -> str:
    """Резултатът за модела, когато поиска инструмент извън MISSION_TOOLS."""
    return (f"[{name}] не е достъпен в мисия — само {'/'.join(sorted(MISSION_TOOL_NAMES))}. "
            "Напиши кода в ```python``` блок.")


# Поправка на ЧУЖД проект (design note, 2026-07-30, genesis_agent/repo_agent.py).
# Умишлено по-тесен набор от FULL_TOOLS:
#   • БЕЗ browser/WEB_SEARCH/RESEARCH — цикълът работи по код на диска, не в мрежата;
#     един URL в traceback-а не бива да отвежда агента да сърфира.
#   • БЕЗ DELEGATE/USE_SKILL — подагент без checkpoint-а и без нишката на този
#     конкретен ремонт произвежда промени, за които никой не отговаря.
#   • БЕЗ ASK_USER — repo_agent се пуска и без надзор (`genesis fix`), а питане
#     там просто увисва; неяснотата се решава чрез спиране с доклад.
#   • С EDIT_FILE, SEARCH_CODE, REPO_MAP и RUN_CMD — намери, промени, пусни тестовете.
REPAIR_TOOLS: list[dict] = [
    t for t in FULL_TOOLS
    if t["function"]["name"] in {
        "READ_FILE", "LIST_DIR", "SEARCH_CODE", "REPO_MAP", "GLOB",
        "EDIT_FILE", "WRITE_FILE", "RUN_CMD",
    }
]


# Текстов блоков таг без затварящия си маркер (одит 2026-10-22). WRITE_FILE,
# отрязан на изходния таван (finish_reason=length), идваше като нормален
# отговор: тялото му не е в ``` ограда, а brain._is_truncated гледаше само
# оградите. Цикълът не намираше цял таг и два пъти пращаше „грешен синтаксис“,
# моделът пишеше същия голям файл пак, ходът свършваше без файл (измерено:
# 3 обаждания, index.html го няма). Тук, защото го ползват и brain, и
# genesis_skills. USE_SKILL не е тук: `[USE_SKILL: име]` без край е валидна форма.
_BLOCK_OPEN_RE = re.compile(r"\[(WRITE_FILE|EDIT_FILE):", re.IGNORECASE | re.ASCII)
_BLOCK_END = {
    "WRITE_FILE": re.compile(r"\[END_WRITE(?:_FILE)?\]", re.IGNORECASE | re.ASCII),
    "EDIT_FILE": re.compile(r"\[END_EDIT(?:_FILE)?\]", re.IGNORECASE | re.ASCII),
}

# Дългият край по името на отварящия таг (bench 2026-10-28, Sonnet 5.5 през
# абонамента): `[WRITE_FILE: p]…[END_WRITE_FILE]` — 13 от 13 провала на
# projects, всеки с празна папка: парсерът не намираше края, нищо не се
# записваше, а моделът обявяваше файловете за готови. Приема се като нашия.
_LONG_CLOSER_RE = re.compile(r"\[END_(WRITE|EDIT)_FILE\]")


def normalize_block_closers(text: str) -> str:
    """`[END_WRITE_FILE]`/`[END_EDIT_FILE]` → `[END_WRITE]`/`[END_EDIT]`."""
    if not text or "_FILE]" not in text:
        return text
    text = _LONG_CLOSER_RE.sub(r"[END_\1]", text)
    # `[/WRITE_FILE]` като в HTML (2026-12-30) — само ако блокът няма друг край.
    kind = open_block_tag(text)
    if kind:
        text = re.sub(rf"^[ \t]*\[/{kind}\][ \t]*(\r?)$", rf"[END_{kind.removesuffix('_FILE')}]\1", text,
                      flags=re.MULTILINE)
    return text


def open_block_tag(text: str) -> str:
    """Името на WRITE_FILE/EDIT_FILE блок, който е отворен и не е затворен до
    края на `text`; иначе "". Отляво надясно като парсера: таг в тялото на вече
    затворен блок е съдържание (README с пример за EDIT_FILE)."""
    text = text or ""
    pos = 0
    while True:
        m = _BLOCK_OPEN_RE.search(text, pos)
        if not m:
            return ""
        kind = m.group(1).upper()
        end = _BLOCK_END[kind].search(text, m.end())
        if end is None:
            return kind
        pos = end.end()


_JSON_ESCAPE = re.compile(r"\\(u[0-9a-fA-F]{4}|.)", re.DOTALL)
# В поправката `\b` и `\f` също са буквална черта (2026-10-07): щом моделът е
# писал `\d` сурово, `\b` до него е границата на дума в регекса, не backspace —
# иначе `r"\bcat\d+\b"` стигаше до диска с два невидими \x08 знака.
_KEEP_ESCAPES = {'"', "\\", "/", "n", "r", "t"}

# Windows пътища със сурови `\` (2026-10-11). Поправката по-горе пази `\n`,
# `\r`, `\t` като истински escape, затова `C:\Users\roika\new\tests` идваше
# като `C:\Users<CR>oika<LF>ew<TAB>ests`: записът отиваше в „извън workspace“
# въпрос, който терминалът показваше с изтрит начален ред (CR), и после падаше
# с WinError 123. Управляващ знак в път никога не е нарочен, затова в `path`
# всяка `\` е буквална, а в `command` — само в думи, започващи с `X:\`;
# новият ред в многоредова команда и съдържанието на файл не се пипат.
_PATH_KEYS = ("path", "cwd")
_COMMAND_KEYS = ("command",)
_CONTROL_CHARS = re.compile(r"[\x00-\x1f]")
_JSON_MEMBER = re.compile(r'"(path|cwd|command)"(\s*:\s*")((?:[^"\\]|\\.)*)"', re.DOTALL)
_RAW_WIN_PATH = re.compile(r"[A-Za-z]:(?:\\[^\\\s\"'`;&|<>]*)+")
_LITERAL_KEEP = {'"', "\\", "/"}


def _repair_escapes(text: str, keep: set[str]) -> str:
    """Невалидните (и неизброените в `keep`) escape-и → буквална `\\`."""
    return _JSON_ESCAPE.sub(
        lambda m: m.group(0) if m.group(1) in keep or len(m.group(1)) == 5
        else "\\\\" + m.group(1), text)


def _literal_path_escapes(text: str) -> str:
    def literal(raw: str) -> str:
        # `C:\\proj` е правилно ескейпнат път: `\n` след него е нов ред.
        return raw if "\\\\" in raw else _repair_escapes(raw, _LITERAL_KEEP)

    def in_command(raw: str) -> str:
        # `cd C:\proj\nnpm test`: последното `\n` в думата е новият ред на
        # многоредовата команда, а не папка — _RAW_WIN_PATH го поглъщаше заедно
        # с `npm` и двата реда ставаха един път (2026-10-11, трета вълна; преди
        # поправката тук JSON-ът се четеше правилно). Папка `\notes.txt` има
        # разширение и остава буквална; по-ранните `\new\tests` — също.
        head, _, last = raw.rpartition("\\")
        if last[:1] != "n" or re.search(r"\.\w+$", last[1:]):
            return literal(raw)
        newline = "\\" + last
        before, _, seg = head.rpartition("\\")
        if seg == "r" and before:                    # `\r\n` — CRLF
            head, newline = before, "\\r" + newline
        return literal(head) + newline

    def member(m: re.Match[str]) -> str:
        key, body = m.group(1), m.group(3)
        if key in _PATH_KEYS:
            body = literal(body)
        else:
            body = _RAW_WIN_PATH.sub(lambda r: in_command(r.group(0)), body)
        return f'"{key}"{m.group(2)}{body}"'
    return _JSON_MEMBER.sub(member, text)


def load_tool_arguments(raw) -> dict:
    """Аргументите на native tool_call като dict.

    Модел, който пише код с регекси, праща `"\\d{4}"` в JSON низ — невалиден
    escape. json.loads пада и callers-ите тихо даваха `{}`: WRITE_FILE без път
    пишеше в самата папка → „[Errno 13] Permission denied“ и моделът питаше
    дали папката е защитена (bench faktura-excel 2026-09-26 и 2026-09-29).
    Невалидният escape става буквална наклонена черта — това е, което моделът
    иска във файла. Иначе поправим → хвърля оригиналната грешка."""
    if isinstance(raw, dict):
        return raw
    text = raw or "{}"
    try:
        value = json.loads(text)
    except json.JSONDecodeError as first:
        try:
            value = json.loads(_repair_escapes(text, _KEEP_ESCAPES))
        except json.JSONDecodeError:
            try:
                # Истински нов ред или таб в низа вместо `\\n` (2026-12-26).
                value = json.loads(_repair_escapes(text, _KEEP_ESCAPES), strict=False)
            except json.JSONDecodeError:
                raise first from None
    if isinstance(value, dict) and any(
            isinstance(value.get(k), str) and _CONTROL_CHARS.search(value[k])
            for k in (*_PATH_KEYS, *_COMMAND_KEYS)):
        try:
            literal = json.loads(_repair_escapes(_literal_path_escapes(text), _KEEP_ESCAPES))
        except json.JSONDecodeError:
            literal = None
        if isinstance(literal, dict):
            value = literal
    if not isinstance(value, dict):
        # Списък/число не е „празни аргументи“: с {} TODO_WRITE триеше списъка
        # (одит 2026-10-09). JSONDecodeError, за да го хващат всички callers.
        raise json.JSONDecodeError("аргументите не са JSON обект", text, 0)
    return value


# ── Родните формати на локалните модели в текста (2026-12-23) ────────────────
# Qwen/Hermes пишат `<tool_call>{"name": …, "arguments": …}</tool_call>`,
# Qwen-Coder — `<function=ИМЕ><parameter=ключ>…`, а qwen2.5-coder през Ollama —
# голия JSON като цял отговор. Без supports_tools минават по текстовия път, а
# там нито една от формите не тръгваше: само „сгрешил си синтаксиса“.
# DeepSeek, Kimi и gpt-oss (2026-12-30) пишат името между собствени токени; без
# шаблон на сървъра те стигат като текст и ходът свършваше без бележка.
_CALL_OPEN_RE = re.compile(
    r"<tool_call>\s*(?=[\[{])|(?:<tool_call>\s*)?<function=(?P<name>\w+)>|"
    r"(?:<｜tool▁call▁begin｜>(?:function<｜tool▁sep｜>)?|<\|tool_call_begin\|>(?:functions\.)?|"
    r"<\|channel\|>\w+[ \t]+to=functions\.)(?P<token>\w+)(?::\d+)?"
    r"(?:\s*(?:<｜tool▁sep｜>|<\|tool_call_argument_begin\|>|<\|constrain\|>|<\|message\|>|json\b))*"
    r"\s*(?:```(?:json)?\s*)?(?=\{)")
_CALL_CLOSE_RE = re.compile(r"\s*</tool_call>")
_TOKEN_CLOSE_RE = re.compile(r"\s*(?:```\s*)?(?:<｜tool▁call▁end｜>|<\|tool_call_end\|>|<\|call\|>)")
_CALL_PARAM_RE = re.compile(r"<parameter=(\w+)>(.*?)</parameter>", re.DOTALL)
_CALL_ARGS_RE = re.compile(r'"(?:arguments|parameters)"\s*:\s*(?=\{)')
# Mistral и Llama без шаблона на Ollama: целият отговор е маркер и JSON (2026-12-30).
_CALLS_MARK_RE = re.compile(r"\s*(?:\[TOOL_CALLS\]|<\|python_tag\|>)\s*(?=[\[{])")
_WHOLE_JSON_RE = re.compile(r"\s*(?:```(?:json)?[ \t]*\r?\n)?\s*(\{.*\})\s*(?:```)?\s*", re.DOTALL)
_LEADING_THINK_RE = re.compile(r"\s*<(think|thinking)>.*?</\1>", re.DOTALL)


def blank_thinking(text: str) -> str:
    """Размисълът отпред — на интервали (позициите остават). Таг в него е
    обмисляне: `<think>Може [RUN_CMD: …]</think>Готово.` пускаше командата."""
    m = _LEADING_THINK_RE.match(text) if text and "</think" in text else None
    return " " * m.end() + text[m.end():] if m else text


# Имената и ключовете на други агенти (Claude Code, Gemini CLI, Qwen-Agent), с
# които моделите са учени (e2e 2026-12-26). Само еднозначните; портата после
# вижда нашето име, тоест режим план, hooks и sandbox важат както винаги.
TOOL_ALIASES = {
    "bash": "RUN_CMD", "shell": "RUN_CMD", "run_command": "RUN_CMD", "execute_command": "RUN_CMD",
    "run_shell_command": "RUN_CMD", "ls": "LIST_DIR", "list_files": "LIST_DIR",
    "list_directory": "LIST_DIR", "read": "READ_FILE", "view_file": "READ_FILE",
    "open_file": "READ_FILE", "write": "WRITE_FILE", "create_file": "WRITE_FILE",
    "write_to_file": "WRITE_FILE", "edit": "EDIT_FILE", "grep": "SEARCH_CODE",
    "grep_search": "SEARCH_CODE", "search_files": "SEARCH_CODE", "todowrite": "TODO_WRITE",
    "multiedit": "EDIT_FILE", "multi_edit": "EDIT_FILE",
    "apply_patch": "EDIT_FILE", "applypatch": "EDIT_FILE",
    "webfetch": "WEB_FETCH", "websearch": "WEB_SEARCH",
}
ARGUMENT_ALIASES = {
    "path": ("file_path", "filepath", "filename", "file", "directory", "dir_path", "folder"),
    "command": ("cmd",),
    "content": ("contents", "file_text"),
    "old": ("old_string", "old_str", "old_text"),
    "new": ("new_string", "new_str", "new_text"),
    "background": ("run_in_background",),
}


def canonical_tool(name: str) -> str:
    return TOOL_ALIASES.get(name.lower(), name.upper())


def name_offered_tools(calls: Any, offered: list[dict] | None) -> Any:
    """Native извикванията с нашите имена (`bash` → RUN_CMD), но само към
    предложен в заявката инструмент: explore няма RUN_CMD, а чужд MCP
    инструмент `write` си остава той."""
    names = {(t.get("function") or {}).get("name") for t in offered or []}
    for call in calls or []:
        fn = call.get("function")
        name = fn.get("name") if isinstance(fn, dict) else None
        if isinstance(name, str) and name not in names and canonical_tool(name) in names:
            fn["name"] = canonical_tool(name)
    return calls


def _tool_parameters(name: str) -> dict | None:
    for tool in FULL_TOOLS:
        if tool["function"]["name"] == name:
            return tool["function"].get("parameters", {}).get("properties", {})
    return None


# ── Обвивки около аргументите (2026-12-30) ─────────────────────────────────
# Проба на форматите: `[WRITE_FILE: "b.py"]` създаваше файл с кавичките в името,
# `[RUN_CMD: "echo hi"]` и `$ echo hi` падаха с rc=127, а съдържание в ``` влизаше
# във файла заедно с оградата. Чисти се ПРЕДИ режим план, hooks и sandbox — те
# виждат точно това, което ще се изпълни.
_WRAPPED_RE = re.compile(r"([`\"'])(?!\1)(.+)\1", re.DOTALL)
_PATH_KEY_RE = re.compile(r"(?:path|file_path|file|filename)\s*=\s*(?=\S)")
_WHOLE_FENCE_RE = re.compile(r"\s*```[\w+.#-]*[ \t]*\r?\n(.*?)\r?\n?[ \t]*```\s*", re.DOTALL)
# Тук оградата може да е самото съдържание.
_FENCES_BELONG = (".md", ".markdown", ".mdx", ".rst", ".txt", ".adoc")


def _unwrapped(text: str) -> str:
    m = _WRAPPED_RE.fullmatch(text)
    return m[2] if m and m[1] not in m[2] else text


def clean_path(path: str) -> str:
    text = path.strip()
    bare = _unwrapped(_PATH_KEY_RE.sub("", text, count=1))
    return bare.strip() if bare != text and bare.strip() else path


def clean_command(command: str) -> str:
    """Без `$ ` на подканата и без кавички около ЦЯЛАТА команда. Кавичките се
    махат само ако първата дума не е път: `"C:\\Program Files\\x.exe"` е вярна
    команда, `"python app.py"` — не е."""
    text = command.strip()
    if re.match(r"\$\s+\S", text) and "\n" not in text:
        text = text[1:].lstrip()
    bare = _unwrapped(text)
    words = bare.split()
    if bare != text and len(words) > 1 and not re.search(r"[/\\]", words[0]):
        text = bare
    return text if text != command.strip() else command


def unfenced_content(path: str, content: str) -> str:
    """Съдържанието без ``` около ЦЕЛИЯ файл; ограда вътре в него остава."""
    # .txt само от една ограда е обвивка, не съдържание: „test.txt“ с три реда
    # излизаше с пет и моделът обясняваше разминаването (жив qwen3:4b, 2027-01-01).
    if path.strip().lower().endswith(tuple(e for e in _FENCES_BELONG if e != ".txt")):
        return content
    m = _WHOLE_FENCE_RE.fullmatch(content)
    return m[1] + "\n" if m and "```" not in m[1] else content


_SR_RE = re.compile(r"[ \t]*<{5,9}[ \t]*SEARCH[ \t]*\r?\n(.*?)(?:(?<=\n)|(?<=\r))={5,9}[ \t]*\r?\n(.*?)"
                    r"(?:(?<=\n)|(?<=\r))>{5,9}[ \t]*REPLACE[ \t]*(?:\r?\n|\Z)", re.DOTALL)
_SR_MARK_RE = re.compile(r"^[ \t]*(?:<{5,9}[ \t]*SEARCH|={5,9}|>{5,9}[ \t]*REPLACE)[ \t]*\r?$", re.MULTILINE)


def search_replace_blocks(text: str) -> list[tuple[str, str]]:
    """(стар, нов) от блоковете `<<<<<<< SEARCH … ======= … >>>>>>> REPLACE`
    (Aider, Cline), ако `text` е САМО от тях; иначе []. Маркер вътре в парче е
    двусмислен — тогава също []."""
    m = _WHOLE_FENCE_RE.fullmatch(text)
    body = m[1] + "\n" if m else text.strip("\r\n") + "\n"
    pairs = [(old, new) for old, new in _SR_RE.findall(body)]
    if not pairs or _SR_RE.sub("", body).strip() or any(
            _SR_MARK_RE.search(part) for pair in pairs for part in pair):
        return []
    return pairs


_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _bound_name(n: ast.stmt) -> str:
    """Името, което ред от най-горното ниво дава на модула; "" — друго."""
    if isinstance(n, _DEFS):
        return n.name
    target = n.targets[0] if isinstance(n, ast.Assign) and len(n.targets) == 1 else \
        n.target if isinstance(n, ast.AnnAssign) else None
    return target.id if isinstance(target, ast.Name) else ""


def _first_line(n: ast.stmt) -> int:
    return min([n.lineno, *(d.lineno for d in getattr(n, "decorator_list", []))])


def _nameless(n: ast.stmt) -> str:
    """Дървото на функция или клас без собственото име (и в рекурсията)."""
    name = _bound_name(n)
    return re.sub(rf"(?<=')({re.escape(name)})(?=')", "", ast.dump(n))


def _used_names(tree: ast.Module) -> set[str]:
    return {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | {
        n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}


def _drop_replaced_imports(before: str, after: str, new: list[ast.stmt]) -> str:
    """`from util import multiply` на мястото на `from util import calc`: старият
    ред остава излишен и гърми, щом calc вече го няма (жив qwen3:4b, 2026-12-31).
    Маха се само внос от СЪЩИЯ модул, чиито имена бяха ползвани, а вече не са."""
    fresh = {(n.module, n.level) for n in new if isinstance(n, ast.ImportFrom)}
    tree = ast.parse(after)
    was, now = _used_names(ast.parse(before)), _used_names(tree)
    mine = {ast.dump(n) for n in new}
    lines = after.split("\n")
    for n in reversed(tree.body):
        if isinstance(n, ast.ImportFrom) and (n.module, n.level) in fresh and ast.dump(n) not in mine:
            names = {a.asname or a.name for a in n.names}
            if names <= was and not names & now:
                del lines[n.lineno - 1:n.end_lineno]
    return "\n".join(lines)


def unescaped_json(text: str) -> str:
    """JSON, писан като низ в низ: `{\\"port\\": 9090}` (жив qwen3:4b, 2027-01-01).
    Поправя се само ако така е невалиден, а без чертите е валиден; иначе празно."""
    if '\\"' not in text:
        return ""
    fixed = text.replace('\\"', '"')
    try:
        json.loads(text)
        return ""
    except ValueError:
        pass
    try:
        json.loads(fixed)
    except ValueError:
        return ""
    return fixed


_TOKEN_RE = re.compile(r"[^\W\d]\w*|\d+|[^\w\n]|\n")


def only_renamed(new: str, source: str) -> bool:
    """Същият файл, в който е сменено точно едно име, и то навсякъде."""
    was, now = _TOKEN_RE.findall(source.strip()), _TOKEN_RE.findall(new.strip())
    if len(was) != len(now):
        return False
    pairs = {(a, b) for a, b in zip(was, now) if a != b}
    if len(pairs) != 1:
        return False
    old, fresh = next(iter(pairs))
    return old.isidentifier() and fresh.isidentifier() and old not in now and fresh not in was


def only_imports_changed(new: str, source: str) -> bool:
    """Същият файл, само с други вносове — и нито един още нужен не е махнат.

    Жив qwen3:4b, 2027-01-02, „махни old_price, никъде не се ползва“: верният main.py без него във
    вноса беше отказан четири пъти (първият ред е друг) и програмата остана счупена."""
    try:
        now, was = ast.parse(new), ast.parse(source)
    except (ValueError, SyntaxError, RecursionError):
        return False
    kinds = ast.Import | ast.ImportFrom

    def parts(tree: ast.Module) -> tuple[list[str], set[str]]:
        names = {(a.asname or a.name).split(".")[0] for n in tree.body if isinstance(n, kinds) for a in n.names}
        return [ast.dump(n) for n in tree.body if not isinstance(n, kinds)], names

    (rest, have), (rest_was, had) = parts(now), parts(was)
    # Без нито един внос може и да е само откъс от края на файла.
    return bool(rest) and rest == rest_was and bool(have) and have != had and not (had - have) & {
        n.id for n in ast.walk(now) if isinstance(n, ast.Name)}


def _top_names(source: str) -> set[str]:
    try:
        return {n.name for n in ast.parse(source).body if isinstance(n, _DEFS)}
    except (ValueError, SyntaxError, RecursionError):
        return {"?"}        # счупен източник: не се знае какво би изчезнало


def _moved_away(mine: list[ast.stmt], theirs: list[ast.stmt]) -> set[str]:
    """Функции и класове на файла, които новият му вид вече внася отвън: `from
    geometry import area` или `import geometry` … `geometry.area(…)`."""
    have = {ast.dump(n) for n in theirs}
    fresh = [n for n in mine if isinstance(n, (ast.Import, ast.ImportFrom)) and ast.dump(n) not in have]
    names = {a.asname or a.name for n in fresh if isinstance(n, ast.ImportFrom) for a in n.names}
    modules = {a.asname or a.name for n in fresh if isinstance(n, ast.Import) for a in n.names}
    names |= {n.attr for m in mine for n in ast.walk(m)
              if isinstance(n, ast.Attribute) and ast.unparse(n.value) in modules}
    return (names & {t.name for t in theirs if isinstance(t, _DEFS)}) - {m.name for m in mine if isinstance(m, _DEFS)}


def _whole_after_move(new: str, source: str) -> bool:
    """Целият файл без функцията, която вече се внася отвън: всичко друго си е там."""
    try:
        mine, theirs = ast.parse(new).body, ast.parse(source).body
    except (ValueError, SyntaxError, RecursionError):
        return False
    moved = _moved_away(mine, theirs)
    imports = (ast.Import, ast.ImportFrom)
    rest = [t for t in theirs if not isinstance(t, imports) and not (isinstance(t, _DEFS) and t.name in moved)]
    now = [m for m in mine if not isinstance(m, imports)]
    # Редът `print(area(2))` → `print(geometry.area(2))` е другият, който се сменя.
    return bool(moved) and [_shape(t, moved) for t in rest] == [_shape(m, moved) for m in now]


def _shape(node: ast.stmt, moved: set[str]) -> str:
    return re.sub(rf"\b(?:[A-Za-z_]\w*\.)+(?=(?:{'|'.join(map(re.escape, moved))})\b)" if moved else r"(?!)",
                  "", ast.unparse(node))


def _same_call(new: ast.stmt, old: ast.stmt) -> bool:
    """Пробата накрая с други стойности: `if __name__ == "__main__":` или `print(total(…))`.

    Жив qwen3:4b, 2027-01-02: верният цял файл с `vat=10` в примера беше отказан два пъти, 130 s."""
    if isinstance(new, ast.If) and isinstance(old, ast.If):
        return "__name__" in ast.dump(old.test) and ast.dump(new.test) == ast.dump(old.test) and not new.orelse and not old.orelse and len(new.body) >= len(old.body)
    return isinstance(new, ast.Expr) and isinstance(old, ast.Expr) and isinstance(new.value, ast.Call) and isinstance(old.value, ast.Call) \
        and ast.dump(new.value.func) == ast.dump(old.value.func)


def same_outline(body: str, source: str) -> tuple[str, str] | None:
    """(стар, нов), когато редакцията има същите части в същия ред като файла —
    различни са само стойности, тела и вносове.

    Жив qwen3:4b, 2027-01-01: верният цял файл с `import os` най-горе беше отказан
    четири пъти поред, а `import os`, сложен веднъж под мястото, където се ползва,
    не можеше да се премести."""
    fenced = _WHOLE_FENCE_RE.fullmatch(body)
    new = (fenced[1] if fenced else body).replace("\r\n", "\n").strip("\n")
    if new.count("...") > source.count("...") or new.count("…") > source.count("…"):
        return None
    try:
        mine, theirs = ast.parse(new).body, ast.parse(source).body
    except (ValueError, SyntaxError, RecursionError):
        return None
    kinds = (ast.Import, ast.ImportFrom)
    parts = [[n for n in tree if not isinstance(n, kinds)] for tree in (mine, theirs)]
    if len(parts[0]) < 2 or len(parts[0]) != len(parts[1]):
        return None
    for m, t in zip(*parts, strict=True):
        if type(m) is not type(t) or _bound_name(m) != _bound_name(t) or not _bound_name(m) and ast.dump(m) != ast.dump(t) and not _same_call(m, t):
            return None
        if isinstance(m, _DEFS) and isinstance(t, _DEFS) and (
                len(m.decorator_list) < len(t.decorator_list)
                or {_bound_name(x) for x in t.body} - {_bound_name(x) for x in m.body} and isinstance(t, ast.ClassDef)):
            return None
    names = [{(a.asname or a.name).split(".")[0] for n in tree if isinstance(n, kinds) for a in n.names}
             for tree in (mine, theirs)]
    used = {n.id for s in mine for n in ast.walk(s) if isinstance(n, ast.Name)}
    notes = [{ln.strip() for ln in t.split("\n") if ln.strip().startswith("#")} for t in (new, source)]
    if (names[1] - names[0]) & used or notes[1] - notes[0]:
        return None
    return source, new + ("\n" if source.endswith("\n") else "")


def _branches(node: ast.stmt) -> list[ast.If]:
    out: list[ast.If] = []
    while isinstance(node, ast.If):
        out.append(node)
        if len(node.orelse) != 1 or not isinstance(node.orelse[0], ast.If):
            break
        node = node.orelse[0]
    return out


def _choice(node: ast.If) -> tuple[str, str]:
    """(какво се сравнява, с кой низ) — за `elif cmd == "del":`; иначе празно."""
    t = node.test
    if isinstance(t, ast.Compare) and len(t.ops) == 1 and isinstance(t.ops[0], ast.Eq) and isinstance(t.comparators[0], ast.Constant) and isinstance(t.comparators[0].value, str):
        return ast.unparse(t.left), t.comparators[0].value
    return "", ""


def new_branch(body: str, source: str) -> tuple[str, str] | None:
    """(стар, нов), когато редакцията е само нов или поправен клон `elif cmd == "del":` — сам или до непроменени съседи.

    Жив qwen3:4b, 2027-01-02, „Добави команда del“: верният клон без разделител беше отказан два пъти
    поред (37 + 53 s) и ходът изтече. Отива преди последния клон на същата верига, и в упътването."""
    fenced = _WHOLE_FENCE_RE.fullmatch(body)
    sent = (fenced[1] if fenced else body).replace("\r\n", "\n").strip("\n").split("\n")
    if sent[0][:1] == " ":
        # Веригата и непроменения край на файла след нея (`if __name__ …`) — 1 от 3 пъти, същия ден.
        end = next((i for i, ln in enumerate(sent) if ln[:1].strip() and source.rstrip().endswith("\n" + "\n".join(sent[i:]).rstrip())), len(sent))
        sent = sent[:end]
    new = textwrap.dedent("\n".join(sent).strip("\n"))
    if "…" in new or "..." in new or not re.match(r"(?:el)?if\b", new):
        return None
    text = re.sub(r"\Aelif\b", "if", new)
    try:
        mine, tree = ast.parse(text).body, ast.parse(source)
    except (ValueError, SyntaxError, RecursionError):
        return None
    branches = _branches(mine[0]) if len(mine) == 1 else []
    chains = [c for n in ast.walk(tree) if (c := _branches(n) if isinstance(n, ast.stmt) else []) and len(c) > 1]
    left = _choice(branches[0])[0] if branches else ""
    chains = [c for c in chains if left and all(_choice(b)[0] == left for b in c)]
    if not chains or any(_choice(b)[0] != left for b in branches) or branches[-1].orelse:
        return None
    chain = max(chains, key=len)
    if any(not {id(b) for b in c} <= {id(b) for b in chain} for c in chains):
        return None                                             # две отделни вериги: мястото не е ясно
    old = {_choice(b)[1]: [ast.dump(x) for x in b.body] for b in chain}
    fresh = [b for b in branches if old.get(_choice(b)[1]) != [ast.dump(x) for x in b.body]]
    if len(fresh) != 1:
        return None
    lines = source.split("\n")
    there = next((b for b in chain if _choice(b)[1] == _choice(fresh[0])[1]), None)
    at = (there or chain[-1]).lineno - 1
    if not lines[at].lstrip().startswith("elif "):
        return None
    pad = lines[at][:len(lines[at]) - len(lines[at].lstrip())]
    last = max(x.end_lineno or x.lineno for x in fresh[0].body)
    added = text.split("\n")[fresh[0].lineno - 1:last]
    added[0] = re.sub(r"^\s*(?:el)?if\b", "elif", added[0])
    added = [pad + ln if ln.strip() else ln for ln in added]
    if there is not None:                                       # поправеният клон замества стария
        was = "\n".join(lines[at:max(x.end_lineno or x.lineno for x in there.body)])
        return (was, "\n".join(added)) if source.count(was) == 1 else None
    name, known = _choice(fresh[0])[1], _choice(chain[-1])[1]
    code = "\n".join(added)
    arg = "" if "sys.argv[2" not in code else " <number>" if re.search(r"int\(\s*sys\.argv\[2\]", code) else " <text>"
    usage = [i for i, ln in enumerate(lines[:at]) if re.search(rf"\bprint\(.*\|\s*{re.escape(known)}[^|\"']*[\"']\)\s*$", ln)]
    start, before = at, list[str]()
    if len(usage) == 1:
        start = usage[0]
        before = [re.sub(r"([\"'])\)(\s*)$", lambda m: f" | {name}{arg}{m[1]}){m[2]}", lines[start]), *lines[start + 1:at]]
    was = "\n".join(lines[start:at + 1])
    return (was, "\n".join([*before, *added, lines[at]])) if source.count(was) == 1 else None


_CSS_RULE_RE = re.compile(r"(?P<sel>[^{};/@][^{};/]*?)\s*\{(?P<body>[^{}]*)\}")


def css_rules(body: str, source: str) -> tuple[str, str] | None:
    """(стар, нов), когато редакцията е само новият вид на цели CSS правила, които
    файлът вече има по веднъж.

    Жив qwen3:4b, 2027-01-01, „направи бутона зелен“: вярното `.button {…}` без
    разделител беше отказано пет пъти — кръг до края на хода."""
    fenced = _WHOLE_FENCE_RE.fullmatch(body)
    new = (fenced[1] if fenced else body).replace("\r\n", "\n").strip()
    if new.startswith("@media") and "…" not in new and "..." not in new:
        # Нов блок сам за себе си („добави тъмна тема“, 2027-01-01) — отива накрая.
        depth, closed = 0, []
        for i, ch in enumerate(new):
            depth += (ch == "{") - (ch == "}")
            if ch == "}" and depth <= 0:
                closed.append(i)
        head = re.sub(r"\s+", " ", new.split("{")[0]).strip()
        if depth or closed != [len(new) - 1] or head in re.sub(r"\s+", " ", source):
            return None
        return source, source.rstrip("\n") + "\n\n" + new + "\n"
    mine = list(_CSS_RULE_RE.finditer(new))
    if not mine or _CSS_RULE_RE.sub("", new).strip() or "..." in new or "…" in new:
        return None

    def key(selector: str) -> str:
        return re.sub(r"\s+", " ", selector).strip()

    theirs: dict[str, list[re.Match[str]]] = {}
    for m in _CSS_RULE_RE.finditer(source):
        theirs.setdefault(key(m["sel"]), []).append(m)
    names = [key(m["sel"]) for m in mine]
    if len(set(names)) != len(names) or any(len(theirs.get(n, [])) > 1 for n in names):
        return None
    # Съвсем ново правило за таг отива накрая: `button:hover {…}` няма какво да замени (2027-01-02).
    # Непознат клас остава отказ — може да е сгрешено име.
    fresh = [m for n, m in zip(names, mine, strict=True) if n not in theirs]
    if not all(re.fullmatch(r"[a-z][a-z0-9]*(?::[a-z-]+)*", key(m["sel"])) for m in fresh):
        return None
    mine, names = [m for m in mine if m not in fresh], [n for n in names if n in theirs]
    out = source
    for name, m in sorted(zip(names, mine, strict=True), key=lambda x: -theirs[x[0]][0].start()):
        old = theirs[name][0]
        at = old.start("sel") + len(old["sel"]) - len(old["sel"].lstrip())
        indent = re.search(r"[ \t]*\Z", source[:at])
        pad = indent[0] if indent else ""
        text = m[0].strip()
        if pad and not any(ln.startswith(pad) for ln in text.split("\n")[-1:]):
            text = text.replace("\n", "\n" + pad)
        out = out[:at] + text + out[old.end():]
    for m in fresh:
        out = out.rstrip("\n") + "\n\n" + m[0].strip() + "\n"
    return (source, out) if out != source else None


_ELEMENT = re.compile(r"<(?P<tag>[a-z][\w-]*)\b(?P<attrs>[^<>]*)>(?P<text>.*?)</(?P=tag)\s*>", re.IGNORECASE | re.DOTALL)


def html_element(body: str, source: str) -> tuple[str, str] | None:
    """(стар, нов), когато редакцията е новият вид на един елемент, който страницата има веднъж —
    познат по текста си или по id.

    Жив qwen3:4b, 2027-01-02, „бутонът да е зелен“: `<button style="…">Купи</button>` беше отказан
    четири пъти до края на хода, а на страницата имаше само един бутон „Купи“."""
    fenced = _WHOLE_FENCE_RE.fullmatch(body)
    new = (fenced[1] if fenced else body).replace("\r\n", "\n").strip()
    mine = _ELEMENT.fullmatch(new)
    if not mine or "…" in new or "..." in new or len(re.findall(rf"<{mine['tag']}\b", new, re.IGNORECASE)) != 1:
        return None

    def ident(m: re.Match[str]) -> str:
        found = re.search(r"""\bid\s*=\s*["']([^"']+)["']""", m["attrs"])
        return found[1] if found else ""

    # От всеки отварящ таг поотделно: иначе <body>…</body> поглъща бутона в себе си.
    same = [m for at in re.finditer(rf"<{re.escape(mine['tag'])}(?![\w-])", source, re.IGNORECASE) if (m := _ELEMENT.match(source, at.start()))]
    here = [m for m in same if (ident(mine) and ident(m) == ident(mine)) or (m["text"].split() == mine["text"].split() and m["text"].strip())]
    if len(here) != 1 or here[0][0] == new or ident(here[0]) != ident(mine) and ident(here[0]):
        return None
    return source, source[:here[0].start()] + new + source[here[0].end():]


def _with_its_imports(new: str, source: str) -> str:
    """Целият файл, само че без вносовете най-горе → със същите вносове отпред.

    Жив qwen3:4b, 2027-01-01: вярната поправка на avg.py започваше от `with open(…)`,
    без `import csv`, и беше отказана три пъти поред — край на хода. Първият ред код
    трябва да е същият; останалото го мери whole_file."""
    try:
        mine, theirs = ast.parse(new).body, ast.parse(source).body
    except (ValueError, SyntaxError, RecursionError):
        return new
    kinds = (ast.Import, ast.ImportFrom)
    code = next((n for n in theirs if not isinstance(n, kinds)), None)
    if not mine or code is None or code is theirs[0] or any(isinstance(n, kinds) for n in mine):
        return new
    lines, at = source.split("\n"), _first_line(code) - 1
    if lines[at].strip() != new.split("\n")[0].strip():
        return new
    return "\n".join(lines[:at]) + "\n" + new


_PLAIN_MODULES = frozenset({"sys", "os", "re", "json", "math", "random", "time", "csv"})


def _grown_script(new: str, source: str) -> str:
    """Новият вид на скрипт от една команда, или "".

    Жив qwen3:4b, 2027-01-02, „hi.py да взима името от командния ред“: вместо `print('Здравей, Иван')`
    прати верния `if len(sys.argv) == 1: …`, отказан три пъти до края на хода. В такъв файл няма
    друго място за смяна; иска се само да вика същото и текстът да започва със същата дума."""
    try:
        was, tree = ast.parse(source).body, ast.parse(new)
    except (ValueError, SyntaxError, RecursionError):
        return ""
    if len(was) != 1 or not (isinstance(was[0], ast.Expr) and isinstance(was[0].value, ast.Call) and isinstance(was[0].value.func, ast.Name)):
        return ""

    def first_words(tree: ast.AST) -> set[str]:
        said = [n.value.split() for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
        return {w[0].strip(",.:!") for w in said if w and len(w[0]) > 2}

    name = was[0].value.func.id
    if not any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == name for n in ast.walk(tree)) \
            or not first_words(was[0]) & first_words(tree):
        return ""
    made = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    made |= {(a.asname or a.name).split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import | ast.ImportFrom) for a in n.names}
    used = {n.value.id for n in ast.walk(tree) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)}
    need = sorted((used & _PLAIN_MODULES) - made)
    return "".join(f"import {m}\n" for m in need) + ("\n" if need and not new.startswith(("import ", "from ")) else "") + new


def _same_rows(new: str, source: str, table: bool) -> bool:
    """Същите редове в друг ред, или същата таблица с махната/добавена колона.

    Жив qwen3:4b, 2027-01-01: подреденият todo.txt беше отказан три пъти, а data.csv
    без колоната phone — пет, до края на хода. И двете са целият файл."""
    was = [ln.strip() for ln in source.split("\n") if ln.strip()]
    now = [ln.strip() for ln in new.split("\n") if ln.strip()]
    if len(was) < 2 or len(was) != len(now) or was == now or len(was) > 2000:
        return False
    if sorted(was) == sorted(now):
        return True
    if not table:
        return False
    first = source.split("\n", 1)[0]
    mark = max(",;\t", key=first.count)
    try:
        old_rows, new_rows = (list(csv.reader(x, delimiter=mark, strict=True)) for x in (was, now))
    except csv.Error:
        return False
    old_width, new_width = {len(r) for r in old_rows}, {len(r) for r in new_rows}
    if len(old_width) != 1 or len(new_width) != 1 or len(old_rows) != len(was) or len(new_rows) != len(now) \
            or old_width == new_width:
        return False
    wide, narrow = (old_rows, new_rows) if max(old_width) > max(new_width) else (new_rows, old_rows)
    columns, kept = list(zip(*wide, strict=True)), iter(zip(*narrow, strict=True))
    # Колоните на по-тясната са, в същия ред, част от колоните на по-широката.
    want = next(kept, None)
    for column in columns:
        if column == want:
            want = next(kept, None)
    return want is None


def whole_in_new(old: str, new: str, source: str) -> bool:
    """Новият текст на редакция носи и всичко останало от файла: буквално сменен, той
    би стоял два пъти.

    Жив qwen3:4b, 2027-01-01: „добави отгоре import os“ → стар текст първият ред, нов —
    целият db.py; `dsn` и паролата останаха удвоени, а проверките минаваха."""
    old = old.strip("\n")
    if not old.strip() or source.count(old) != 1:
        return False
    rest = [ln.strip() for ln in source.replace(old, "", 1).split("\n") if ln.strip()]
    if sum(any(c.isalnum() for c in ln) for ln in rest) < 2:
        return False
    lines = iter(ln.strip() for ln in new.split("\n"))
    return all(ln in lines for ln in rest)


def _same_script(now: list[str], old: list[str]) -> bool:
    """Поправен `<script>`/`<style>`: същият маркер, поне един истински ред е останал и никъде не
    липсва парче без замяна (моделът може да е пратил само сменената функция).

    Жив qwen3:4b, 2027-01-02, „броячът показва 01, 011“: вярната поправка беше отказана три пъти."""
    tag = re.match(r"\s*<(script|style)\b", now[0])
    if not tag or now[-1].strip() != f"</{tag[1]}>":
        return False
    kept = False
    for op, a, b, c, d in difflib.SequenceMatcher(None, old[1:-1], now[1:-1], autojunk=False).get_opcodes():
        if op == "delete" and any(ln.strip() for ln in old[1:-1][a:b]) or op == "replace" and b - a > d - c:
            return False
        kept = kept or op == "equal" and any(len(ln.strip()) > 8 for ln in old[1:-1][a:b])
    return kept


def block_between(body: str, source: str) -> tuple[str, str] | None:
    """(стар, нов), когато редакцията е новият вид на един блок: първият и последният
    ѝ ред стоят във файла точно по веднъж, а между тях нищо не изчезва.

    Жив qwen3:4b, 2027-01-01, „добави връзка в менюто“: вярното `<nav>…</nav>` беше
    отказано два пъти в двата файла — до края на времето."""
    fenced = _WHOLE_FENCE_RE.fullmatch(body)
    new = (fenced[1] if fenced else body).replace("\r\n", "\n").strip("\n")
    if "..." in new or "…" in new:
        return None
    now, lines = [ln.rstrip() for ln in new.split("\n")], source.split("\n")
    was = [ln.rstrip() for ln in lines]
    if len(now) < 3 or now[0] == now[-1] or any(was.count(edge) != 1 or not edge.strip() for edge in (now[0], now[-1])):
        return None
    first, last = was.index(now[0]), was.index(now[-1])
    old = was[first:last + 1]
    if last <= first or old == now:
        return None
    rest = iter(now)
    if not all(ln in rest for ln in old) and not _same_script(now, old):
        return None                 # сменена или махната връзка: не е ясно нарочно ли е
    out = [*lines[:first], *now, *lines[last + 1:]]
    return source, "\n".join(out)


def grown_block(body: str, source: str, asked: str) -> tuple[str, str] | None:
    """Блок от настройки заедно с новия ред, пратен без стар текст: „добави под server workers: 4“.

    Жив qwen3:4b, 2027-01-02: верният блок (последен във файла) беше отказан, после WRITE_FILE само с
    него — и 60 настройки изчезнаха с ✓ и „съдържанието е обновено“."""
    fenced = _WHOLE_FENCE_RE.fullmatch(body)
    now = [ln.rstrip() for ln in (fenced[1] if fenced else body).replace("\r\n", "\n").strip("\n").split("\n")]
    lines = source.split("\n")
    was = [ln.rstrip() for ln in lines]
    if not re.match(r"\s*(?:моля\s+|please\s+)?(?:добави|сложи|впиши|допиши|вмъкни|add|append|insert|put)\b", asked, re.IGNORECASE) \
            or len(now) < 2 or not now[0].strip() or was.count(now[0]) != 1 or any("…" in ln or "..." in ln for ln in now):
        return None
    first = at = was.index(now[0])
    fresh = []
    for ln in now:
        if at < len(was) and ln == was[at]:
            at += 1
        elif ln.strip():
            fresh.append(ln)
    if not fresh or len(fresh) == len(now) - 1 and len(now) > 2 or len(fresh) > 20:
        return None

    def key(ln: str) -> str:
        return re.split(r"[:=]", ln, maxsplit=1)[0].strip()
    # Сменен ред би влязъл до стария си вид: „port: 9000“ при „port: 8000“.
    block = {key(ln) for ln in was[first:at + len(fresh)]}
    if any(ln in was[first:at + 1] or key(ln) in block for ln in fresh):
        return None
    return source, "\n".join([*lines[:first], *now, *lines[at:]])


def _parses(text: str, json_file: bool, python: bool) -> bool:
    try:
        if json_file:
            json.loads(text)
        elif python:
            ast.parse(text)
    except (ValueError, SyntaxError, RecursionError):
        return False
    return True


def _same_keys(new: object, old: object) -> bool:
    """Същите ключове и видове стойности навсякъде: сменени са само стойностите."""
    if isinstance(old, dict):
        return isinstance(new, dict) and new.keys() == old.keys() and all(_same_keys(new[k], old[k]) for k in old)
    if isinstance(old, list):
        return isinstance(new, list) and len(new) == len(old) and all(map(_same_keys, new, old))
    return type(new) is type(old) or {type(new), type(old)} == {int, float}


def new_rows(body: str, source: str, asked: str) -> tuple[str, str] | None:
    """Само новият ред за таблица, без стар текст: отива накрая. При „добави“ — иначе редът може да е
    новият вид на стар ред и би станал втори (жив qwen3:4b, 2027-01-02: целият файл наново, над 200 s)."""
    fenced = _WHOLE_FENCE_RE.fullmatch(body)
    rows = [ln.strip() for ln in (fenced[1] if fenced else body).replace("\r\n", "\n").split("\n") if ln.strip()]
    was = [ln for ln in source.split("\n") if ln.strip()]
    if not re.match(r"\s*(?:моля\s+|please\s+)?(?:добави|впиши|допиши|add|append)\b", asked, re.IGNORECASE) or not rows or len(was) < 2 or len(rows) > 20:
        return None
    mark = max((",", ";", "\t"), key=was[0].count)
    if rows[0] == was[0].strip():
        rows = rows[1:]
    if not rows or not was[0].count(mark) or '"' in "".join(rows) or any(r.count(mark) != was[0].count(mark) or r in was or "…" in r or "..." in r for r in rows):
        return None
    return source, source.rstrip("\n") + "\n" + "\n".join(rows) + "\n"


def _one_column_changed(new: str, source: str) -> bool:
    """Таблицата е цялата, сменена е само колона (жив qwen3:4b, 2027-01-02: верните дати
    `Ана,1990-03-15` вместо `Ана,15.03.1990` бяха отказани три пъти до края на хода)."""
    was, now = ([ln.strip() for ln in t.split("\n") if ln.strip()] for t in (source, new))
    if len(was) != len(now) or len(was) < 2 or was[0] != now[0] or was == now:
        return False
    mark = max((",", ";", "\t"), key=was[0].count)
    a, b = ([ln.split(mark) for ln in t] for t in (was, now))
    if len(a[0]) < 2 or any(len(x) != len(a[0]) or len(y) != len(x) for x, y in zip(a, b, strict=True)):
        return False
    changed = {i for x, y in zip(a, b, strict=True) for i in range(len(x)) if x[i].strip() != y[i].strip()}
    return len(changed) * 2 <= len(a[0]) and not any("…" in c or "..." in c for y in b for c in y)


def whole_file(body: str, source: str, *, json_file: bool = False, python: bool = False,
               table: bool = False) -> tuple[str, str] | None:
    """(стар, нов), когато EDIT_FILE носи целия нов файл без разделител (жив
    qwen3:4b, 2027-01-01: config.json и скрипт с код на най-горно ниво — три еднакви
    отказа и край на хода). Само ако започва като файла, пази поне половината му
    редове и никъде не изчезва парче без замяна: откъс от началото не е целият.
    Изключение: същият файл без нищо друго сменено, само с парче по-малко по
    средата — това може да значи единствено „изтрий го“."""
    fenced = _WHOLE_FENCE_RE.fullmatch(body)
    new = (fenced[1] if fenced else body).replace("\r\n", "\n").strip("\n")
    if json_file:
        new = unescaped_json(new) or new
    if python:
        new = _with_its_imports(new, source)
    # Преименуване: `from a import old` и `print(old())` — сменен е всеки ред, и
    # първият, а файлът е очевидно целият (жив qwen3:4b, 2027-01-01: b.py отказан).
    if only_renamed(new, source) or python and only_imports_changed(new, source):
        return source, new + ("\n" if source.endswith("\n") else "")
    if not python and not json_file and _same_rows(new, source, table):
        return source, new + ("\n" if source.endswith("\n") else "")
    if table and _one_column_changed(new, source):
        return source, new + ("\n" if source.endswith("\n") else "")
    if python and _whole_after_move(new, source):
        return source, new + ("\n" if source.endswith("\n") else "")
    # „Преведи стойностите в msg.json“: сменен е всеки ред, ключовете — не (жив qwen3:4b,
    # 2027-01-02: верният файл беше отказан три пъти и ходът спря).
    if json_file:
        try:
            if _same_keys(json.loads(new), json.loads(source)):
                return source, new + ("\n" if source.endswith("\n") else "")
        except (ValueError, RecursionError):
            pass
    was = [ln.strip() for ln in source.split("\n") if ln.strip()]
    now = [ln.strip() for ln in new.split("\n") if ln.strip()]
    # Ред срещу ред със същия брой: целият файл е, и когато е сменен първият. Файл от един ред —
    # път в `print(open('report.txt').read())`, отказан два пъти (същият ден); страница от два —
    # `class="active"` на първия, пет отказа до края на хода (жив qwen3:4b, 2027-01-02).
    # За Python — само от един ред: половинчато преименуване също е ред срещу ред.
    if len(was) == len(now) <= (1 if python else 60) and was != now and "..." not in new and "…" not in new and _parses(new, json_file, python) \
            and all(a == b or b not in was and difflib.SequenceMatcher(None, a, b).ratio() > (0.6 if len(was) == 1 else 0.75)
                    for a, b in zip(was, now, strict=True)):
        return source, new + ("\n" if source.endswith("\n") else "")
    # Един ред и към него още: `.gitignore` с „*.log“ и „build/“, отказан три пъти (същият ден).
    if len(was) == 1 and now.count(was[0]) == 1 and len(now) > 1 and "..." not in new and "…" not in new \
            and _parses(new, json_file, python):
        return source, new + ("\n" if source.endswith("\n") else "")
    if python and len(was) == 1 and was != now and "..." not in new and "…" not in new and (grown := _grown_script(new, source)):
        return source, grown + ("\n" if source.endswith("\n") else "")
    if len(was) < 2 or len(now) < 2 or was[0] != now[0] or was == now and not python \
            or len(was) > 2000 or len(now) > 4000 \
            or new.count("...") > source.count("...") or new.count("…") > source.count("…"):
        return None
    if not _parses(new, json_file, python):
        return None
    kept = 0
    steps = difflib.SequenceMatcher(None, was, now, autojunk=False).get_opcodes()
    only_cut = was[-1] == now[-1] and {s[0] for s in steps} == {"equal", "delete"} \
        and steps[0][0] == steps[-1][0] == "equal"
    for op, a, b, c, d in steps:
        if op == "equal":
            kept += b - a
        elif op in ("delete", "replace") and b - a > d - c and not only_cut:
            return None
    if kept * 2 < len(was) and not (python and len(was) <= 12 and len(now) >= len(was) and kept
                                    and _top_names(source) <= _top_names(new)):
        # Изключението: скрипт от 3 реда, на който почти всеки ред е нов (жив
        # qwen3:4b, 2027-01-01: --reverse — три отказа и кръг до края на хода).
        return None
    return source, new + ("\n" if source.endswith("\n") else "")


# И `background: blue;` → `background: green;` в CSS.
_ASSIGNED_RE = re.compile(r"([A-Za-z_][\w.]*)\s*(?::[^=]+)?=(?!=)|(?=([a-z-]+):[^:]*;$)")


def _moved_lines(old: str, new: str) -> set[str]:
    """Редовете на функции, които новият текст вече внася отвън: не са изгубени.
    „върни ги СЕГА“ за преместена функция я връщаше на старото място (2027-01-01)."""
    try:
        mine, theirs = ast.parse(new).body, ast.parse(old).body
    except (ValueError, SyntaxError, RecursionError):
        return set()
    lines = [ln.strip() for ln in old.split("\n")]
    return {ln for t in theirs if isinstance(t, _DEFS) and t.name in _moved_away(mine, theirs)
            for ln in lines[_first_line(t) - 1:t.end_lineno]}


def lost_lines(old: str, new: str) -> list[str]:
    """Редове от `old`, от които в `new` няма и следа (нито подобен ред)."""
    was, now = ([ln.strip() for ln in t.split("\n") if ln.strip()] for t in (old, new))
    have = set(now) | _moved_lines(old, new)
    gone = [ln for ln in dict.fromkeys(was) if ln not in have and re.search(r"\w", ln)]
    fresh = [ln for ln in now if ln not in set(was)]
    # `PORT = 8000` → `PORT = os.environ.get(…)`: сменена стойност, не изгубен ред.
    given = {m[1] or m[2] for ln in fresh if (m := _ASSIGNED_RE.match(ln))}
    gone = [ln for ln in gone if not ((m := _ASSIGNED_RE.match(ln)) and (m[1] or m[2]) in given)]
    if len(gone) > 30 or len(fresh) > 200:
        return []       # пренаписан файл, не редакция
    # Едно към едно, най-приликата първа: нов <h1> замества стария <h1>, не и <p> до него.
    pairs = sorted(((difflib.SequenceMatcher(None, g, f).ratio(), i, j) for i, g in enumerate(gone)
                    for j, f in enumerate(fresh)), reverse=True)
    replaced: set[int] = set()
    used: set[int] = set()
    for ratio, i, j in pairs:
        if ratio >= 0.5 and i not in replaced and j not in used:
            replaced.add(i)
            used.add(j)
    return [g for i, g in enumerate(gone) if i not in replaced]


def _insert_point(tree: list[ast.stmt], lines: list[str]) -> int:
    """След кой ред отива нова функция: след последната, пред кода, който ги вика."""
    defs = [n.end_lineno or n.lineno for n in tree if isinstance(n, _DEFS)]
    if defs:
        return max(defs)
    return len(lines) - (lines[-1] == "")


def _needed_on_load(node: ast.stmt) -> set[str]:
    """Имената, които трябва да ги има още докато файлът се чете: анотации, декоратори, бази."""
    parts: list[ast.expr | None] = [*getattr(node, "decorator_list", [])]
    if isinstance(node, ast.ClassDef):
        parts += [*node.bases, *(k.value for k in node.keywords)]
    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        a = node.args
        every = [*a.posonlyargs, *a.args, *a.kwonlyargs, *(x for x in (a.vararg, a.kwarg) if x)]
        parts += [*(x.annotation for x in every), *a.defaults, *a.kw_defaults, node.returns]
    return {n.id for p in parts if p is not None for n in ast.walk(p) if isinstance(n, ast.Name)}


def without_old_copy(body: str, source: str) -> str:
    """Старият вид на функцията, а под него новият → само новият.

    Жив qwen3:4b, 2027-01-02, „изнеси print във функция line()“: целият стар файл, line() и новият
    report — записано с ✓, с две report във файла. Маха се само дословно копие на сегашната."""
    fenced = _WHOLE_FENCE_RE.fullmatch(body)
    new = (fenced[1] if fenced else body).replace("\r\n", "\n")
    try:
        mine, theirs = ast.parse(new).body, ast.parse(source).body
    except (SyntaxError, ValueError, RecursionError):
        return body
    defs = [n for n in mine if isinstance(n, _DEFS)]
    was = {n.name: ast.dump(n) for n in theirs if isinstance(n, _DEFS)}
    lines = new.split("\n")
    gone = [n for n in defs if not n.decorator_list and ast.dump(n) == was.get(n.name) and sum(m.name == n.name for m in defs) == 2
            and sum(isinstance(t, _DEFS) and t.name == n.name for t in theirs) == 1
            and any(m.name == n.name and m.lineno > n.lineno and ast.dump(m) != ast.dump(n) for m in defs)]
    for n in reversed(gone):
        last = n.end_lineno or n.lineno
        while last < len(lines) and not lines[last].strip():
            last += 1
        del lines[n.lineno - 1:last]
    return "\n".join(lines) if gone else body


def _one_method(new: str, source: str) -> tuple[str, str] | None:
    """Само новият вид на един метод, със или без отстъпа му в класа (жив qwen3:4b, 2027-01-02: верният
    `def total(self, items)` беше отказан, после — целият клас от 190 реда наново, над 200 s)."""
    text = textwrap.dedent(new).strip("\n")
    try:
        mine, tree = ast.parse(text).body, ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return None
    if len(mine) != 1 or not isinstance(mine[0], (ast.FunctionDef, ast.AsyncFunctionDef)) or "..." in text and "..." not in source or "…" in text and "…" not in source:
        return None
    if next((a.arg for a in mine[0].args.args), "") not in ("self", "cls") or any(_bound_name(t) == mine[0].name for t in tree.body):
        return None
    old = [m for c in ast.walk(tree) if isinstance(c, ast.ClassDef) for m in c.body if isinstance(m, _DEFS) and m.name == mine[0].name]
    if len(old) != 1 or type(old[0]) is not type(mine[0]) or getattr(old[0], "decorator_list", []) and not mine[0].decorator_list:
        return None
    lines = source.split("\n")
    first, last = _first_line(old[0]), old[0].end_lineno or old[0].lineno
    if first > 1 and lines[first - 1][:old[0].col_offset].strip():
        return None
    fresh = textwrap.indent(text, lines[first - 1][:old[0].col_offset]).split("\n")
    known = {ln.strip() for ln in lines}
    if fresh == lines[first - 1:last] or any("#" in ln and ln.strip() not in known for ln in text.split("\n")[(mine[0].end_lineno or 0):]):
        return None
    return source, "\n".join([*lines[:first - 1], *fresh, *lines[last:]])


def whole_definition(body: str, source: str) -> tuple[str, str] | None:
    """(стар, нов), когато EDIT_FILE носи само новия вид на цели функции и класове
    или на целия файл (жив qwen3:4b, 2026-12-31: така пише почти винаги и след
    отказ повтаря същото до края на хода). Само ако е еднозначно: всяко име го има
    веднъж във файла и нищо не се губи — нито методи, нито декоратори, нито
    коментари, нито код, заместен с „…“. Каквото липсва в редакцията, си остава."""
    fenced = _WHOLE_FENCE_RE.fullmatch(body)
    new = (fenced[1] if fenced else body).replace("\r\n", "\n").strip("\n")
    if new.count("...") > source.count("...") or new.count("…") > source.count("…"):
        return None
    if method := _one_method(new, source):
        return method
    try:
        mine, theirs = ast.parse(new).body, ast.parse(source).body
    except (SyntaxError, ValueError, RecursionError):
        return None
    new_lines, lines = new.split("\n"), source.split("\n")
    have = {ast.dump(n) for n in theirs}
    swaps: list[tuple[int, int, list[str]]] = []
    imports: list[str] = []
    added: list[str] = []
    inside: set[int] = set()
    for n in mine:
        first, last = _first_line(n), n.end_lineno or n.lineno
        inside.update(range(first, last + 1))
        text = new_lines[first - 1:last]
        name = _bound_name(n)
        same = [t for t in theirs if name and _bound_name(t) == name]
        if ast.dump(n) in have:
            if not isinstance(n, _DEFS):
                continue
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            if isinstance(n, ast.ImportFrom) and n.module == "__future__":
                return None
            imports += text
            continue
        if not same and isinstance(n, _DEFS):
            # Само `def multiply(…)` с тялото на calc = преименуване: моделът
            # прати точно това три пъти поред и ходът спря (2026-12-31).
            fresh = {_bound_name(m) for m in mine}
            same = [t for t in theirs if isinstance(t, _DEFS) and t.name not in fresh and _nameless(t) == _nameless(n)]
            # Нова функция: добавя се, нищо не се маха („добави discount“, 2027-01-01).
            # `def m(self)` най-отгоре е метод на някой клас — не се знае на кой.
            first_arg = next((a.arg for a in n.args.args), "") if not isinstance(n, ast.ClassDef) else ""
            if not same and theirs and first_arg not in ("self", "cls"):
                # Нужен е на по-горна функция още при четенето (`def dist(p: Point)`): отива над нея.
                # Най-долу файлът гърмеше с NameError при всеки import (жив qwen3:4b, 2027-01-01).
                needs = {_bound_name(m) for m in mine if isinstance(m, _DEFS) and n.name in _needed_on_load(m)}
                if above := [_first_line(t) for t in theirs if isinstance(t, _DEFS) and t.name in needs]:
                    swaps.append((min(above), min(above) - 1, [*text, "", ""]))
                    continue
                added += ["", "", *text]
                continue
        if len(same) != 1 or type(same[0]) is not type(n):
            return None
        old = same[0]
        if getattr(old, "decorator_list", []) and not getattr(n, "decorator_list", []):
            return None
        if isinstance(old, ast.ClassDef) and isinstance(n, ast.ClassDef) and \
                {_bound_name(m) for m in old.body} - {_bound_name(m) for m in n.body} - {""}:
            return None
        swaps.append((_first_line(old), old.end_lineno or old.lineno, text))
    # `from geometry import area` без `def area` в редакцията = преместена функция.
    # Оставена, старата засенчваше вноса и „преместването“ беше привидно (жив
    # qwen3:4b, 2027-01-01, 2 от 2); затова тя не „си остава“, а си тръгва.
    brought = _moved_away(mine, theirs)
    for t in theirs:
        if isinstance(t, _DEFS) and t.name in brought:
            last = t.end_lineno or t.lineno
            while last < len(lines) and not lines[last].strip():
                last += 1
            swaps.append((_first_line(t), last, []))
    known = {ln.strip() for ln in lines}
    if not (swaps or added) or not (imports or added or any(lines[a - 1:b] != text for a, b, text in swaps)) or any(
            "#" in ln and ln.strip() not in known
            for i, ln in enumerate(new_lines, 1) if i not in inside):
        return None
    if added:
        at = _insert_point(theirs, lines)
        swaps.append((at + 1, at, added))
    # Два израза на един ред (`a = 1; b = 2`) не се делят по редове.
    swaps.sort(key=lambda w: w[:2])
    if any(a[1] >= b[0] for a, b in itertools.pairwise(swaps)):
        return None
    if imports:
        after = max((t.end_lineno or 0 for t in theirs if isinstance(t, (ast.Import, ast.ImportFrom))), default=0)
        if not after:       # още няма вносове: след docstring-а или коментара най-отгоре
            head = theirs[0]
            if isinstance(head, ast.Expr) and isinstance(head.value, ast.Constant):
                after = head.end_lineno or 0
                imports = ["", *imports]
            else:
                after = next((i for i, ln in enumerate(lines) if not ln.startswith("#")), 0)
                imports = [*imports, "", ""]
        if after >= swaps[0][0]:
            return None
        swaps.insert(0, (after + 1, after, imports))
    out = list(lines)
    for a, b, text in reversed(swaps):
        out[a - 1:b] = text
    if len(swaps) == 1:
        a, b, text = swaps[0]
        was = "\n".join(lines[a - 1:b])
        if source.count(was) == 1:
            return was, "\n".join(text)
    result = "\n".join(out)
    return source, _drop_replaced_imports(source, result, mine) if imports else result


def edit_list(args: dict) -> list[dict]:
    """Редакциите от `{"path": …, "edits": [{"old_string": …, "new_string": …}]}`
    (MultiEdit), всяка като аргументи на EDIT_FILE. Една непълна → []."""
    edits = args.get("edits")
    if isinstance(edits, str):
        try:
            edits = json.loads(edits, strict=False)
        except ValueError:
            return []
    if not isinstance(edits, list) or not all(isinstance(e, dict) for e in edits):
        return []
    shared = {k: v for k, v in args.items() if k != "edits"}
    each = [fix_arguments("EDIT_FILE", {**shared, **e}) for e in edits]
    return [] if any(missing for _a, missing in each) else [a for a, _m in each]


_RULER_RE = re.compile(r"^=======[ \t]*\r?\n", re.MULTILINE)


def split_on_ruler(path: str, body: str) -> tuple[str, str] | None:
    """(стар, нов) около единствен ред `=======` вместо нашия разделител. Не и в
    текстови файлове (там е подчертано заглавие) или до маркери на git конфликт."""
    marks = _RULER_RE.findall(body)
    if len(marks) != 1 or path.strip().lower().endswith(_FENCES_BELONG) \
            or re.search(r"^[ \t]*(?:<{7}|>{7}|\|{7})", body, re.MULTILINE):
        return None
    old, new = _RULER_RE.split(body)
    return (old, new) if old.strip() else None


def fix_arguments(name: str, args: dict) -> tuple[dict, str]:
    """(аргументите с нашите ключове, първият липсващ задължителен или "").

    `{"file_path": "a.txt"}` четеше самата папка, WRITE_FILE без `content`
    правеше празен файл, EDIT_FILE без `new` триеше намереното."""
    props = _tool_parameters(name)
    if props is None:
        return args, ""
    fixed = dict(args)
    for key, aliases in ARGUMENT_ALIASES.items():
        if key in props and key not in fixed:
            alias = next((a for a in aliases if a in fixed and a not in props), None)
            if alias:
                fixed[key] = fixed.pop(alias)
    if name == "EDIT_FILE" and "old" not in fixed:
        for key in ("diff", "patch", "edit", "new", "content"):
            pairs = search_replace_blocks(fixed[key]) if isinstance(fixed.get(key), str) else []
            if len(pairs) == 1:
                fixed.pop(key)
                fixed["old"], fixed["new"] = pairs[0]
                break
    if isinstance(fixed.get("path"), str) and name in _FILE_TOOLS:
        fixed["path"] = clean_path(fixed["path"])
        if name == "WRITE_FILE" and isinstance(fixed.get("content"), str) and not fixed.get("exact"):
            fixed["content"] = unfenced_content(fixed["path"], fixed["content"])
    if name in ("RUN_CMD", "RUN_BG") and isinstance(fixed.get("command"), str):
        fixed["command"] = clean_command(fixed["command"])
    required = next(t["function"]["parameters"].get("required") or [] for t in FULL_TOOLS
                    if t["function"]["name"] == name)
    if name not in _STRICT_ARGUMENTS:
        return fixed, ""
    return fixed, next((k for k in required if fixed.get(k) is None), "")


_FILE_TOOLS = ("READ_FILE", "WRITE_FILE", "EDIT_FILE", "LIST_DIR")
# Където липсващ ключ върши друго, вместо да откаже; другите инструменти сами
# казват какво им липсва.
_STRICT_ARGUMENTS = ("READ_FILE", "WRITE_FILE", "EDIT_FILE", "RUN_CMD")


def unknown_tool_names(text: str) -> list[str]:
    """Имената в `<tool_call>`/`<function=…>`, които не са наши."""
    found = re.findall(r'<tool_call>\s*\{[^{}]*?"name"\s*:\s*"([^"\n]{1,60})"|<function=([\w.-]{1,60})>', text)
    names = dict.fromkeys(a or b for a, b in found)
    return [n for n in names if _tool_parameters(canonical_tool(n)) is None]


def _call_objects(raw: str) -> list[str]:
    """Обектите в `<tool_call>`: един или списък; почти верният JSON на малките
    модели се поправя. Отрязан низ не се довършва — изгубеният край на файл
    не бива да мине за цял запис."""
    raw = raw.strip()
    # Липсващи крайни скоби: `{"name": …, "arguments": {…}` — най-честата грешка.
    for tail in ("", "}", "}}"):
        try:
            value = json.loads(raw + tail, strict=False)
        except ValueError:
            continue
        if isinstance(value, list):
            return [json.dumps(v, ensure_ascii=False) for v in value]
        return [raw + tail]
    try:
        value = ast.literal_eval(raw)       # {'name': …} — само литерали, без код
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return [raw]                        # `\\U` в път: оправя го load_tool_arguments
    return [json.dumps(v, ensure_ascii=False, default=str)
            for v in (value if isinstance(value, list) else [value])]


def _json_calls(raw: str) -> list[tuple[str, dict]]:
    """Всички извиквания или нито едно: половин списък би свършил друго."""
    calls = [_json_call(obj) for obj in _call_objects(raw)]
    good = [c for c in calls if c is not None]
    return good if len(good) == len(calls) else []


def ends_with_fenced_call(text: str) -> bool:
    """Проза и накрая извикване в ```json — опит за инструмент, не отговор."""
    m = _FINAL_FENCE_RE.search(text or "")
    return bool(m and _json_calls(m[1]))


_FINAL_FENCE_RE = re.compile(r"```(?:json)?[ \t]*\r?\n(\s*[\[{](?:(?!```).)*)```\s*\Z", re.DOTALL)


def _json_call(raw: str) -> tuple[str, dict] | None:
    """(ИМЕ, аргументи) от `{"name": …, "arguments": {…}}`; None, ако не е наш."""
    try:
        outer = load_tool_arguments(raw)
    except (ValueError, TypeError):
        return None
    # `{"tool": …, "args": …}` — друг често срещан запис (2026-12-30).
    called = next((outer[k] for k in ("name", "tool", "tool_name") if isinstance(outer.get(k), str)), "")
    name = canonical_tool(called)
    args = next((outer[k] for k in ("arguments", "parameters", "args", "tool_input") if k in outer), None)
    if isinstance(args, str):       # като в OpenAI API: аргументите са JSON низ
        try:
            return (name, load_tool_arguments(args)) if _tool_parameters(name) is not None else None
        except (ValueError, TypeError):
            return None
    if not isinstance(args, dict) or _tool_parameters(name) is None:
        return None
    # Пътищата със сурови `\\` се поправят само на най-горното ниво, затова
    # аргументите се четат и сами, когато са последни в обекта.
    m = _CALL_ARGS_RE.search(raw)
    if m:
        try:
            inner = load_tool_arguments(raw[m.end():].rstrip()[:-1])
        except (ValueError, TypeError):
            return name, args
        if inner.keys() == args.keys():
            args = inner
    return name, args


def _function_call(name: str, body: str) -> tuple[str, dict] | None:
    name = canonical_tool(name)
    props = _tool_parameters(name)
    if props is None:
        return None
    args: dict = {}
    for key, value in _CALL_PARAM_RE.findall(body):
        value = value.removeprefix("\r\n").removeprefix("\n").removesuffix("\n").removesuffix("\r")
        if props.get(key, {}).get("type", "string") != "string":
            try:
                value = json.loads(value)
            except ValueError:
                pass    # инструментът сам казва какво не е наред
        args[key] = value
    return name, args


def text_tool_calls(text: str) -> list[tuple[int, int, str, dict]]:
    """(начало, край, ИМЕ, аргументи) на извикванията в роден формат. Дали
    някое е пример в код или тяло на файл, решава викащият. Отрязано или
    счупено извикване не се връща — остава текст и получава подканата."""
    if not text:
        return []
    marked = _CALLS_MARK_RE.match(text)
    if marked:
        calls = _json_calls(text[marked.end():])
        if calls:
            return [(0, len(text), *calls[0]), *((len(text), len(text), *c) for c in calls[1:])]
    whole = _WHOLE_JSON_RE.fullmatch(text)
    if whole:
        call = _json_call(whole[1])
        return [(0, len(text), *call)] if call else []
    found: list[tuple[int, int, str, dict]] = []
    pos = 0
    while (m := _CALL_OPEN_RE.search(text, pos)) is not None:
        pos = m.end()
        if m["name"]:
            end = text.find("</function>", pos)
            if end < 0:
                continue
            one = _function_call(m["name"], text[pos:end])
            calls, end = [one] if one else [], end + len("</function>")
        elif m["token"]:
            try:
                end = json.JSONDecoder(strict=False).raw_decode(text, pos)[1]
            except ValueError:
                continue
            calls = _json_calls(f'{{"name": "{m["token"]}", "arguments": {text[pos:end]}}}')
        else:
            try:
                # Не до първия `</tool_call>`: той може да е в съдържанието.
                end = json.JSONDecoder().raw_decode(text, pos)[1]
            except ValueError:
                end = text.find("</tool_call>", pos)
                if end < 0:
                    continue
            calls = _json_calls(text[pos:end])
        if not calls:
            continue
        close = (_TOKEN_CLOSE_RE if m["token"] else _CALL_CLOSE_RE).match(text, end)
        pos = close.end() if close else end
        # Няколко в един таг: първото носи целия участък, другите са след него.
        found.append((m.start(), pos, *calls[0]))
        found.extend((pos, pos, *extra) for extra in calls[1:])
    return found
