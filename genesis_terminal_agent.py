#!/usr/bin/env python3
"""
Genesis Agent — the terminal frontend.

A full agent in a terminal: the model chain from config.yaml with automatic
fallback on quota or rate limits, real tool execution through the sandbox,
the skill library, workspace memory that survives sessions, and a status bar
showing which provider is actually answering.

The provider chain itself lives in genesis_agent/brain.py — this file owns
only what is genuinely terminal-specific: the /model picker, the status bar,
rich rendering, and the interactive sandbox confirmation prompt.
"""

import glob
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any

import requests
from rich import box
from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape as rich_escape
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

log = logging.getLogger("genesis.terminal")

try:
    import genesis_skills
except ImportError:
    pass

try:
    from genesis_agent.tool_schemas import FULL_TOOLS as TERMINAL_TOOL_SCHEMAS
except ImportError:
    TERMINAL_TOOL_SCHEMAS: Any = None  # type: ignore[no-redef]

# ── Споделено ядро (genesis_agent): памет + sandbox политика ────────────────────────
# Всичко тук е меко-опционално: ако липсва зависимост, чатът пак работи.
# Поотделно (одит 2026-10-22): повредена persistent_memory.db чупеше memory.py,
# а общият try сваляше и conversation_memory, която с нея няма нищо общо.
try:
    from genesis_agent import conversation_memory as _conv_mem
except Exception:
    log.debug("паметта на разговора не се зареди — чатът е без нея", exc_info=True)
    _conv_mem: Any = None  # type: ignore[no-redef]
try:
    from genesis_agent.memory import memory_context as _memory_context
except Exception:
    log.debug("memory.py не се зареди — без скорошни мисии в промпта", exc_info=True)
    _memory_context: Any = None  # type: ignore[no-redef]


# `genesis -p` (headless) го изключва: еднократен ход от скрипт не е разговор,
# който да се появи в /history или в паметта на чата (одит 2026-10-09).
PERSIST_HISTORY = True


def _remember(role: str, content: str) -> None:
    """Записва реплика в споделената conversation_memory (никога не хвърля)."""
    if _conv_mem is None or not content or not PERSIST_HISTORY:
        return
    try:
        _conv_mem.add_message(role, content)
    except Exception:
        log.debug("репликата не се записа в conversation_memory", exc_info=True)


console = Console()


def _command_out(text: str) -> None:
    """Изходът на чат командите: без Rich разметка (`[a;touch PWNED;:]` в
    hooks.json изчезваше от прегледа преди /hooks trust — одит 2026-10-08).

    Ред с дума, по-широка от терминала (адресът за вход от /mcp login е ~300
    знака), не се пренася от Rich — пренася го терминалът и той остава ЕДИН
    ред: Ctrl/Cmd-клик и копирането взимат целия адрес. Rich го режеше с
    истински нови редове (303 знака → 4 реда) и кликът отваряше адрес без
    code_challenge и state (одит 2026-10-31, възпроизведено)."""
    from rich.cells import cell_len
    width = console.width
    if not any(cell_len(word) > width for word in text.split()):
        console.print(text, markup=False, highlight=False)
        return
    for line in text.split("\n"):
        console.print(line, markup=False, highlight=False,
                      soft_wrap=any(cell_len(word) > width for word in line.split()))


# Терминалът е интерактивен → sandbox-ът пита оператора преди опасни операции,
# вместо да ги отказва тихо. Потвърждението се рендира през rich console.
try:
    from genesis_agent import sandbox as _sandbox
    from genesis_agent.terminal_text import safe as _shown

    def _terminal_confirm(operation: str, verdict) -> bool | str:
        # Цялата операция, като текст (без Rich разметка: `[bold]` в командата
        # иначе изчезваше от показаното) — одит 2026-10-09.
        if _sandbox.too_long_to_confirm(operation):
            console.print(Text(f"⛔ Операция от {len(operation)} знака — твърде дълга, за да "
                               "се одобри наведнъж; отказана.", style="red"))
            return False
        console.print("\n[bold yellow]⚠️  GENESIS SANDBOX — изисква потвърждение[/]")
        for r in verdict.reasons:
            console.print(Text(f"    • {_shown(r)}", style="yellow"))
        console.print(Text(f"    Операция ({len(operation)} знака):", style="dim"))
        # Видимо всеки управляващ/невидим знак (2026-11-05): `ESC[2K ESC[1G` показваше
        # `rm -rf ~/projects…ls -la` като `ls -la` — одобрява се друга команда.
        console.print(Text(_shown(operation, strict=True)), soft_wrap=True)
        # „s“ = да, за тази сесия: само за проста команда (permissions.py);
        # после същата команда не се пита до /clear (2026-10-15).
        try:
            ans = console.input(Text(_sandbox.confirm_question(verdict), style="bold"))
        except (EOFError, KeyboardInterrupt):
            return False
        answer = _sandbox.parse_answer(ans, verdict)
        if answer == _sandbox.ALLOW_SESSION:
            console.print(Text(f"    ✓ „{verdict.session_rule}“ — без въпрос до края на сесията "
                               "(/permissions — списъкът).", style="dim"))
        return answer

    _sandbox.set_policy(_sandbox.SandboxPolicy(mode="interactive", confirm_fn=_terminal_confirm))
except Exception:
    log.debug("sandbox политиката на терминала не се сложи", exc_info=True)

# --- Load Config ---
# All paths come from genesis_agent.paths, which derives them from the
# installed package and the user's own home — nothing machine-specific here.
from genesis_agent import claim_check, math_check
from genesis_agent.acceptance import AcceptanceCheck as _AcceptanceCheck
from genesis_agent.acceptance import enabled as _acceptance_enabled
from genesis_agent.answers import whole_answer
from genesis_agent.budget import TEXT_RESULT_FOLLOWUP, clip_for_context
from genesis_agent.code_check import CrashCheck as _CrashCheck
from genesis_agent.code_check import MismatchCheck as _MismatchCheck
from genesis_agent.code_check import OptionCheck as _OptionCheck
from genesis_agent.code_check import RunCheck as _RunCheck
from genesis_agent.code_check import SilentCheck as _SilentCheck
from genesis_agent.code_check import TestEditCheck as _TestEditCheck
from genesis_agent.code_check import TrialDataCheck as _TrialDataCheck
from genesis_agent.code_check import command_hint as _command_hint
from genesis_agent.code_check import first_read as _first_read
from genesis_agent.code_check import node_command
from genesis_agent.commit_check import WARNING as _COMMIT_WARNING
from genesis_agent.commit_check import CommitCheck as _CommitCheck
from genesis_agent.config import TOOL_ROUND_CAP as _TOOL_ROUND_CAP
from genesis_agent.file_check import FILE_CHECKS as _FILE_CHECKS
from genesis_agent.file_facts import missing_numbers
from genesis_agent.item_check import JsonItemCheck as _JsonItemCheck
from genesis_agent.item_check import brief_page
from genesis_agent.line_check import LINE_CHECKS as _LINE_CHECKS
from genesis_agent.line_check import brief_js
from genesis_agent.list_check import CHECKS as _LIST_CHECKS
from genesis_agent.list_check import FACT_WARNING as _FACT_WARNING
from genesis_agent.overview import brief_overview
from genesis_agent.page_check import FinalCheck as _PageCheck
from genesis_agent.parts_check import PartsCheck as _PartsCheck
from genesis_agent.paths import (
    CONFIG_PATH,
    ENV_FILES,
    _strip_inline_comment,
    get_setting,
    history_dir,
    load_config,
    workspace_dir,
)
from genesis_agent.rename_check import RenameCheck as _RenameCheck
from genesis_agent.repeat_guard import RepeatGuard as _RepeatGuard
from genesis_agent.table_check import ReportCheck as _ReportCheck
from genesis_agent.table_check import nothing_else_asked as _nothing_else_asked
from genesis_agent.terminal_text import safe as _terminal_safe
from genesis_agent.text_check import KNOWN_CHECKS as _TEXT_CHECKS
from genesis_agent.text_check import brief_code
from genesis_agent.tool_schemas import load_tool_arguments
from genesis_agent.unchanged_check import UnchangedCheck as _UnchangedCheck

_KNOWN_CHECKS = (*_TEXT_CHECKS, _JsonItemCheck, *_LINE_CHECKS, *_FILE_CHECKS, _PartsCheck)

# load_config проверява и формата (одит 2026-10-22): `workspace: ~/proj` вместо
# `workspace:` + `path:` убиваше чата по-долу с AttributeError и стектрейс.
try:
    config = load_config(CONFIG_PATH)
except Exception as e:  # noqa: BLE001 — грешката се печата и чатът спира с код 1
    from rich.markup import escape as _escape
    console.print(f"[red]Грешка при зареждане на config.yaml ({_escape(str(CONFIG_PATH))}): "
                  f"{_escape(str(e))}[/]")
    sys.exit(1)

# config.yaml may override the workspace; empty (the default) means "use the
# project directory".
_ws = (config.get("workspace") or {}).get("path") or ""
WORKSPACE = Path(_ws).expanduser() if _ws else workspace_dir()
try:
    genesis_skills.set_workspace(WORKSPACE)
except NameError:
    pass

_hd = (config.get("storage") or {}).get("history_dir") or ""
HISTORY_DIR = Path(_hd).expanduser() if _hd else history_dir()
HISTORY_DIR.mkdir(parents=True, exist_ok=True)


# Estimated context window (adjust per model)
DEFAULT_CONTEXT_WINDOW = config.get("models", {}).get("context_window", 128000)


# ── Session tracking ──────────────────────────────────────────────────────────
session_start_time = time.time()
_SESSION_FILE: Path | None = None


def _session_file() -> Path:
    """Файлът на ТЕКУЩИЯ разговор — същият през целия разговор, нов след
    `/clear` и след възстановяване от `/history` (одит 2026-10-07: файлът
    беше по началото на процеса и следващият разговор презаписваше
    изчистения — `/history` вече нямаше какво да върне)."""
    global _SESSION_FILE
    if _SESSION_FILE is None:
        stamp = datetime.fromtimestamp(session_start_time).strftime('%Y%m%d_%H%M%S')
        candidate = HISTORY_DIR / f"session_{stamp}.json"
        n = 2
        while candidate.exists():
            candidate = HISTORY_DIR / f"session_{stamp}_{n}.json"
            n += 1
        _SESSION_FILE = candidate
    return _SESSION_FILE


def _new_session() -> None:
    """Следващият разговор се пише в нов файл."""
    global session_start_time, _SESSION_FILE
    session_start_time = time.time()
    _SESSION_FILE = None
    # „да, за тази сесия“ не преминава в новия разговор (/clear, /history,
    # „Нов разговор“ от телефона) — 2026-10-15.
    try:
        from genesis_agent import permissions as _permissions
        _permissions.clear_session()
    except Exception:
        log.debug("разрешенията „за тази сесия“ не се изчистиха", exc_info=True)


def _save_session(messages) -> None:
    """Историята — във файла на текущия разговор, и папката го помни (за
    `genesis -c` и /resume). Изнесено от run_turn (2026-10-15): /rewind записва
    отрязания разговор веднага — иначе изход без нов ход оставяше на диска
    разговора отпреди връщането и `genesis -c` го възкресяваше."""
    if not PERSIST_HISTORY:
        return
    session_file = _session_file()
    # Картинките — препратка към <history>/images/<sha256>.<ext>, не base64:
    # файлът се пише наново след всеки ход (vision.for_disk, 2026-10-15).
    from genesis_agent import vision
    saved = vision.for_disk(messages, HISTORY_DIR / "images")
    # Във временен файл и после os.replace (както session_index._write). Одит
    # 2026-10-22: 'w' изпразваше файла преди записа — пълен диск по средата на
    # json.dump остави 60 KB от 84 KB JSON и /resume вече не предлагаше
    # разговора: губеше се целият, не само последният ход.
    tmp = session_file.with_name(f"{session_file.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8", errors="replace") as f:
            json.dump(saved, f, ensure_ascii=False, indent=None, separators=(',', ':'))
        os.replace(tmp, session_file)
    except BaseException:
        # И Ctrl-C по средата на голяма история: старият файл остава цял.
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    try:
        from genesis_agent import session_index
        session_index.record(HISTORY_DIR, Path(WORKSPACE), session_file)
    except Exception:
        log.debug("сесията не влезе в индекса", exc_info=True)


def _conversations():
    """За /resume и /rewind (chat_commands): HISTORY_DIR се чете при всяко
    извикване — тестовете и config.yaml го сменят след внасянето."""
    from genesis_agent.chat_commands import Conversations
    return Conversations(history_dir=HISTORY_DIR, new_file=_new_session, save=_save_session,
                         current=lambda: _SESSION_FILE)


total_input_tokens = 0
total_output_tokens = 0
# Размерът на ПОСЛЕДНАТА заявка (prompt + отговор) — това е заетият контекст.
# Сборът за сесията (total_*) е разход, не контекст: статус редът показваше
# „ctx 135K/131K (100%)“ в сесия, чиито заявки бяха по ~15K.
last_context_tokens = 0
# Същото, но само когато доставчикът е върнал usage — за „Последната заявка по
# доставчика“ в /context. Одит 2026-10-31: без usage (локален Ollama /v1,
# провален стар път) там стоеше собствената оценка на count_usage — само
# съдържанието, без схемите и аргументите на tool_calls — 1.8K до „~8.8K“ на
# самия /context, под етикет, че го е броил доставчикът.
last_provider_tokens = 0

def estimate_tokens(text: str) -> int:
    """Rough estimate: ~4 chars per token for mixed Bulgarian/English."""
    return len(text) // 4

def get_elapsed_time() -> str:
    """Returns elapsed time as MM:SS or HH:MM:SS."""
    elapsed = int(time.time() - session_start_time)
    if elapsed >= 3600:
        return f"{elapsed // 3600}h {(elapsed % 3600) // 60}m"
    elif elapsed >= 60:
        return f"{elapsed // 60}m {elapsed % 60}s"
    return f"{elapsed}s"

def count_usage(usage: dict | None, messages, reply_text: str) -> None:
    """Добавя едно обръщение към разхода за сесията и запомня размера му като
    заетия контекст. Без usage от доставчика — оценка по целия prompt."""
    global total_input_tokens, total_output_tokens, last_context_tokens, last_provider_tokens
    if usage:
        prompt = usage.get("prompt_tokens", 0) or 0
        completion = usage.get("completion_tokens", 0) or 0
    else:
        prompt = _history_tokens(messages)
        completion = estimate_tokens(reply_text or "")
    total_input_tokens += prompt
    total_output_tokens += completion
    last_context_tokens = prompt + completion
    last_provider_tokens = last_context_tokens if usage else 0


def reset_usage() -> None:
    global total_input_tokens, total_output_tokens, last_context_tokens, last_provider_tokens
    total_input_tokens = total_output_tokens = last_context_tokens = last_provider_tokens = 0


def _history_tokens(messages) -> int:
    """Оценка на историята: ~4 знака на токен, картинка ≈ 1.5K, не base64."""
    from genesis_agent.vision import content_chars
    return sum(content_chars(m.get("content")) // 4 for m in messages)


def forget_last_request(messages=None) -> None:
    """Историята е сменена (/compact, /resume, /rewind, /history, /undo,
    компресията след хода, телефонът): размерът на последната заявка е на
    разговор, който го няма. Σ остава — тези токени са похарчени. Одит
    2026-10-31: след /compact (21 → 6 съобщения) /context показваше новите
    ~7.9K до „по доставчика: 31.1K“, а статус редът — „ctx 31K/131K (23%)“.
    Статус редът взема оценката на новата история, не 0 (прегледът,
    2026-11-05: след /undo — същият разговор с бележка — показваше „ctx 0“)."""
    global last_context_tokens, last_provider_tokens
    last_provider_tokens = 0
    last_context_tokens = _history_tokens(messages) if messages is not None else 0


def _fmt_k(n: int) -> str:
    return f"{n // 1000}K" if n >= 1000 else str(n)


def get_context_stats() -> tuple:
    """Returns (used_tokens, remaining, percentage) of the context window."""
    used = last_context_tokens
    remaining = max(0, DEFAULT_CONTEXT_WINDOW - used)
    pct = min(100, int((used / DEFAULT_CONTEXT_WINDOW) * 100))
    return used, remaining, pct

# ── Status bar ────────────────────────────────────────────────────────────────
def build_status_bar() -> Text:
    """Build one-line status bar compact, one line."""
    model_short = current_model_id.split("/")[-1] if "/" in current_model_id else current_model_id
    if len(model_short) > 20:
        model_short = model_short[:17] + "..."

    elapsed = get_elapsed_time()
    ctx_used, ctx_remain, ctx_pct = get_context_stats()

    ctx_used_str = _fmt_k(ctx_used)
    ctx_total_str = _fmt_k(DEFAULT_CONTEXT_WINDOW)

    status = Text()
    status.append(" ⚕ ", style="cyan")
    status.append(model_short, style="bold cyan")
    status.append(" │ ", style="dim")
    status.append(f"⏱ {elapsed}", style="yellow")
    status.append(" │ ", style="dim")
    status.append(f"ctx {ctx_used_str}/{ctx_total_str}", style="magenta")
    status.append(f" ({ctx_pct}%)", style="dim magenta")
    status.append(" │ ", style="dim")
    status.append(f"~{ctx_remain // 1000}K left", style="green")
    status.append(" │ ", style="dim")
    status.append(f"Σ {_fmt_k(total_input_tokens + total_output_tokens)}", style="dim")

    return status

# ── API Keys ──────────────────────────────────────────────────────────────────
KEYS = {
    "GROQ_API_KEY": "", "GEMINI_API_KEY": "", "OPENROUTER_API_KEY": "",
    "NVIDIA_API_KEY": "", "GITHUB_TOKEN": "", "OPENAI_API_KEY": "",
    "HF_TOKEN": "", "COHERE_API_KEY": "", "OLLAMA_API_KEY": "",
    "ANTHROPIC_API_KEY": "",
    "OLLAMA_MODEL": config.get("models", {}).get("ollama_model", "llama3.2")
}

def load_env(path):
    """Ключовете от един .env файл. Първият файл в ENV_FILES печели — същият
    ред като paths.read_env_files, който ползва Brain (одит 2026-10-07: тук
    печелеше последният и терминалът и Brain виждаха различни ключове)."""
    from genesis_agent.paths import env_value
    if not path.exists(): return
    for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#"): continue
        line = line.removeprefix("export ").strip()
        if "=" in line:
            k, v = line.split("=", 1)
            k, v = k.strip(), env_value(v)
            if k in KEYS and v and not KEYS[k]: KEYS[k] = v

# Real environment variables win over the .env files, matching
# paths.get_secret. The loop below used to run the other way round, so an
# exported key meant to override a stale one in ~/.genesis/.env did nothing.
for _p in ENV_FILES:
    load_env(Path(_p))
for k in KEYS:
    if os.environ.get(k):
        KEYS[k] = os.environ[k]

# Opt-in ollama_cloud multi-key rotation lives in genesis_agent.brain (the
# actual chat completions go through Brain — see the two `from
# genesis_agent.brain import Brain` calls below), so it already works even
# though KEYS/load_env above only ever recognize the bare OLLAMA_API_KEY.
# This flag exists ONLY so the status panel's "0/9 активни" line and the
# "no key configured" warning do not lie to the operator when the real key
# lives at OLLAMA_API_KEY_2.._10 instead of the bare name — it changes no
# request-routing behavior, only what gets printed.
_OLLAMA_CLOUD_EXTRA_KEYS = [f"OLLAMA_API_KEY_{i}" for i in range(2, 11)]
_ollama_cloud_multi: dict[str, bool] = {}
for _p in ENV_FILES:
    if not Path(_p).exists():
        continue
    for _line in Path(_p).read_text(encoding="utf-8", errors="replace").splitlines():
        _line = _line.strip().removeprefix("export ").strip()
        if "=" not in _line or _line.startswith("#"):
            continue
        _k, _v = _line.split("=", 1)
        _k = _k.strip()
        if _k in _OLLAMA_CLOUD_EXTRA_KEYS and _strip_inline_comment(_v.strip()).strip('"').strip("'"):
            _ollama_cloud_multi[_k] = True
for _k in _OLLAMA_CLOUD_EXTRA_KEYS:
    if os.environ.get(_k):
        _ollama_cloud_multi[_k] = True
HAS_OLLAMA_CLOUD_KEY = bool(KEYS.get("OLLAMA_API_KEY") or _ollama_cloud_multi)

# ── Providers & Models ────────────────────────────────────────────────────────
# Анотацията не е козметика: без нея mypy чете стойностите като `object` и
# всяка ПРОВЕРЕНА функция, която ги индексира, гърми — докато съседните,
# неанотирани функции минават, защото телата им не се проверяват изобщо.
# Проверено: всички стойности са str или None и ключовете са едни и същи
# във всички записи.
PROVIDERS: dict[str, dict[str, str | None]] = {
    "groq":         {"name": "⚡ Groq",              "key_env": "GROQ_API_KEY",       "base_url": "https://api.groq.com/openai/v1",                        "type": "openai"},
    "gemini":       {"name": "✨ Gemini",             "key_env": "GEMINI_API_KEY",    "base_url": "https://generativelanguage.googleapis.com/v1beta/models",  "type": "gemini"},
    "openrouter":   {"name": "🌌 OpenRouter",         "key_env": "OPENROUTER_API_KEY","base_url": "https://openrouter.ai/api/v1",                          "type": "openai"},
    "nvidia":       {"name": "🟢 NVIDIA NIM",         "key_env": "NVIDIA_API_KEY",    "base_url": "https://integrate.api.nvidia.com/v1",                   "type": "openai"},
    "github":       {"name": "🐙 GitHub Models",      "key_env": "GITHUB_TOKEN",      "base_url": "https://models.inference.ai.azure.com",                "type": "openai"},
    "openai":       {"name": "🧠 OpenAI",             "key_env": "OPENAI_API_KEY",    "base_url": "https://api.openai.com/v1",                            "type": "openai"},
    # base_url беше api-inference.huggingface.co — МЪРТЪВ хост (ConnectionError,
    # проверено 2026-07-25). Всяко съобщение хабеше 4 неуспешни опита (4-те HF
    # модела) преди да падне надолу. brain.py открай време ползва работещия
    # router.huggingface.co — още едно последствие от двете паралелни вериги.
    "huggingface":  {"name": "🤗 Hugging Face",       "key_env": "HF_TOKEN",          "base_url": "https://router.huggingface.co/v1",                     "type": "openai"},
    "cohere":       {"name": "🟠 Cohere",             "key_env": "COHERE_API_KEY",    "base_url": "https://api.cohere.ai/compatibility/v1",               "type": "openai"},
    # Ollama LOCAL — localhost, без ключ, native /api/chat endpoint
    "ollama":       {"name": "🏠 Ollama (Local)",     "key_env": None,                "base_url": "http://localhost:11434",                                "type": "ollama"},
    # Ollama CLOUD — ollama.com/v1, OpenAI-compatible, изисква OLLAMA_API_KEY
    "ollama_cloud": {"name": "☁️  Ollama (Cloud)",    "key_env": "OLLAMA_API_KEY",    "base_url": "https://ollama.com/v1",                                 "type": "openai"},
    # Добавени 2026-08-11 — безплатни tier-ове без карта. Cerebras е с най-
    # щедрата квота от всички тук (1M токена/ден), но само 8K контекст.
    "cerebras":     {"name": "🧠 Cerebras",           "key_env": "CEREBRAS_API_KEY",  "base_url": "https://api.cerebras.ai/v1",                            "type": "openai"},
    "sambanova":    {"name": "🟣 SambaNova",          "key_env": "SAMBANOVA_API_KEY", "base_url": "https://api.sambanova.ai/v1",                           "type": "openai"},
    # Together AI изисква карта дори за стартовия кредит — НЕ е безплатен като
    # горните два, затова е маркиран PAID в /model менюто (виж FREE_PROVIDERS).
    "together":     {"name": "🔗 Together AI",        "key_env": "TOGETHER_API_KEY",  "base_url": "https://api.together.xyz/v1",                           "type": "openai"},
    "llmstudio":    {"name": "🖥️  LLM Studio",        "key_env": None,                "base_url": "http://127.0.0.1:1234/v1",                             "type": "openai"},
    # Vertex няма статичен ключ и няма фиксиран адрес: и двете зависят от
    # проекта в Google Cloud, а „ключът" е OAuth токен с живот около час.
    # Затова `key_env` е None и `base_url` се сглобява при нужда — виж
    # genesis_agent.vertex_auth. Доставчикът беше в brain.py от 0944032, но
    # не и в това меню, тоест операторът можеше да го настрои и да не може
    # да го избере.
    "vertex":       {"name": "🔷 Vertex AI (Google)",  "key_env": None,                "base_url": None,                                                    "type": "vertex"},
    # Claude с абонамента на оператора, през официалния `claude` CLI (2026-10-12,
    # genesis_agent/claude_cli.py). Без ключ: входът е на `claude` (/login).
    "claude_cli":   {"name": "🟠 Claude (абонамент, claude CLI)", "key_env": None, "base_url": None,                                       "type": "claude_cli"},
    # Claude с API ключа (2026-10-12): ключът в ~/.genesis/.env и пакетът
    # `anthropic` стигаха само до --max — менюто нямаше ред за него, тоест
    # операторът с ключ не можеше да го избере. Плаща се от ключа (PAID).
    "anthropic":    {"name": "🟤 Anthropic (API ключ, платен)", "key_env": "ANTHROPIC_API_KEY", "base_url": "https://api.anthropic.com/v1",          "type": "anthropic"},
}
FALLBACKS = {
    "groq":         ["llama-3.3-70b-versatile", "llama-3.1-8b-instant"],
    "nvidia":       ["meta/llama-3.1-405b-instruct"],
    "github":       ["gpt-4o", "gpt-4o-mini"],
    "openai":       ["gpt-4o", "gpt-4o-mini"],
    "openrouter":   ["meta-llama/llama-3.3-70b-instruct:free", "openai/gpt-4o"],
    "huggingface":  ["Qwen/Qwen2.5-72B-Instruct", "mistralai/Mixtral-8x7B-Instruct-v0.1"],
    "cohere":       ["command-a-plus-05-2026", "command-a-03-2025", "command-r-plus-08-2024", "command-r-08-2024", "command-r7b-12-2024"],
    "ollama":       [KEYS["OLLAMA_MODEL"]],
    "ollama_cloud": ["llama3.2", "llama3.1:8b", "mistral", "phi3"],
    # Резерва САМО ако живият GET /v1/models не отговори — реалният списък
    # винаги идва от доставчика (fetch_models). Имената на моделите се менят
    # често, затова тук са само няколко потвърдени за август 2026.
    # Формата `google/<модел>` е тази, която brain.py и тестовете на този клон
    # вече ползват за Vertex. Живият списък от `/models` се предпочита; това
    # се показва само ако заявката не мине (липсва токен, няма мрежа).
    "vertex":       ["google/gemini-2.5-pro", "google/gemini-2.5-flash"],
    "cerebras":     ["llama-4-scout-17b-16e-instruct", "qwen-3-32b"],
    "sambanova":    ["DeepSeek-V3-0324", "Meta-Llama-3.3-70B-Instruct", "gpt-oss-120b"],
    "together":     ["meta-llama/Llama-3.3-70B-Instruct-Turbo"],
    "llmstudio":    ["local-model"],
    "claude_cli":   ["sonnet", "opus", "haiku"],
    # Редът е като premium_models в config.yaml; живият списък идва от ключа.
    # 2026-10-22: текущото поколение — наследниците на същата или по-ниска цена
    # (haiku-5-5 е 10× по-евтин от haiku-4-5).
    "anthropic":    ["claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5"],
}

MODELS_CACHE: dict[str, list[str]] = {}
current_provider = config.get("models", {}).get("default_provider", "groq")
current_model_id = config.get("models", {}).get("default_model_id", "openai/gpt-oss-120b")
# Изричен избор на стартовия модел (2026-10-12): последният модел нарочно не се
# помни между сесиите, но операторът с Claude абонамент иска да започва с него —
# `GENESIS_START_PROVIDER=claude_cli` (+ по желание `GENESIS_START_MODEL=opus`).
# Работи и за bench-а: чатът там се пуска като подпроцес с тази среда.
_start_provider = os.environ.get("GENESIS_START_PROVIDER", "").strip()
if _start_provider in PROVIDERS:
    current_provider = _start_provider
    current_model_id = (os.environ.get("GENESIS_START_MODEL", "").strip()
                        or (FALLBACKS.get(_start_provider) or [current_model_id])[0])

# Fallback chain from config (in order, tried on quota/rate-limit errors).
# min 32B (design note, 2026-07-25): терминалният чат е основният coding assistant —
# по-малките модели мислят забележимо по-слабо. config.yaml's size_b анотира
# всеки запис; default_model_id (Qwen2.5-Coder-32B, 32B) вече го покрива.
_TERMINAL_MIN_SIZE_B = 32

# `/maxcoding` — за сесията, не за постоянно. Обичайната верига е компромис
# между качество, скорост и квота, което е правилният компромис за разговор;
# работата по код иска другия. Изборът е изричен и се вижда в /status.
_CODING_MODE = False

# `/local_model_max` (14B, най-мощният локален) и `/local_model_normal` (7B,
# по-лек и по-бърз) — изричен офлайн режим за сесията, вкл./изкл. като
# /maxcoding. None = обичайният облак-пръв ред; иначе държи tag-а на
# инсталирания Ollama модел, който в момента е форсиран. Прилагането
# (env + brain.LOCAL_MODEL) е споделено с GUI-то — виж genesis_agent.brain.set_local_only.
_LOCAL_ONLY_MODEL: str | None = None

FALLBACK_CHAIN = [
    {"provider": fb.get("provider", "groq"), "model": fb.get("model", "")}
    for fb in config.get("models", {}).get("fallback_models", [])
    if fb.get("model") and fb.get("size_b", 0) >= _TERMINAL_MIN_SIZE_B
]

# Native tool-calling support per (provider, model) — тествано наживо
# 2026-07-25 (виж config.yaml supports_tools за пълния коментар/метод).
_SUPPORTS_TOOLS = {
    (fb.get("provider", ""), fb.get("model", "")): bool(fb.get("supports_tools", False))
    for fb in config.get("models", {}).get("fallback_models", [])
}

# FREE model detection (ревизирано 2026-08-11 — на живо в терминала се видя,
# че /model показваше и NVIDIA, и по-широко доставчици с реален безплатен
# достъп като PAID). Критерият тук е: достъпен БЕЗ карта, дори да е с лимити
# по заявки/токени (rate-limited ≠ PAID) — не дали има ГОРНА граница.
#   groq        — безплатен tier, без карта
#   ollama      — локален, нулева цена по дефиниция
#   ollama_cloud — ~5M токена/седмица безплатно, без карта (работещо цяла
#                  вечер с 5 отделни ключа) — БЕШЕ подвеждащо PAID досега
#   cerebras    — безплатен tier обявен без карта (на ТОЗИ акаунт всеки
#                 модел реално връща HTTP 402 — виж config.yaml коментара;
#                 маркиран free по устройство на доставчика, не по акаунт)
#   sambanova   — безплатен tier, без карта
#   nvidia      — NVIDIA NIM безплатен за Developer Program, без карта
#   github      — GitHub Models, безплатен с лимити за всеки GitHub акаунт
#   gemini      — Google AI Studio има истински безплатен tier, без карта
#   llmstudio   — локален софтуер, нулева цена по дефиниция (като ollama)
# НЕ в списъка (истински платени/card-gated): openai, together, huggingface
# (месечен $ кредит, не чисто rate-limited — вижда се като изчерпан в
# config.yaml коментарите), cohere (частично платен — вижда се по pattern).
FREE_PROVIDERS = {"groq", "ollama", "ollama_local", "ollama_cloud", "cerebras", "sambanova",
                   "nvidia", "github", "gemini", "llmstudio"}
FREE_MODEL_PATTERNS = [":free", "command-r", "command-a"]  # cohere free tier

def is_free_model(provider_key: str, model_id: str) -> bool:
    if provider_key in FREE_PROVIDERS:
        return True
    ml = model_id.lower()
    return any(p in ml for p in FREE_MODEL_PATTERNS)

def model_badge(provider_key: str, model_id: str) -> str:
    return "[green bold]FREE[/]" if is_free_model(provider_key, model_id) else "[yellow dim]PAID[/]"


def _free_turn() -> bool:
    """Безплатен ли е моделът, с който върви ходът — пинът от `/model`, без
    GENESIS_QUALITY=max (тогава платените са отпред)."""
    if (os.environ.get("GENESIS_QUALITY") or "").strip().lower() == "max":
        return False
    return is_free_model(current_provider, current_model_id)

# ── API Calls ────────────────────────────────────────────────────────────────
def provider_ready(provider_key: str) -> tuple[bool, str]:
    """(готов ли е, какво липсва) — ЕДИН източник за менюто и за избора.

    Статусът в таблицата и проверката при избор се смятаха поотделно, а
    условието `key_env is None` значеше „няма нужда от ключ", тоест зелена
    отметка. За Vertex това е грешно: той няма ключ, но има три други
    условия (проект, пакет google-auth, credentials) и без тях изборът води
    до провал по време на разговор, вместо до ясно съобщение тук.
    """
    if provider_key not in PROVIDERS:
        return False, f"непознат доставчик: {provider_key}"
    p = PROVIDERS[provider_key]
    if p["type"] == "vertex":
        from genesis_agent import vertex_auth
        return vertex_auth.ready(), vertex_auth.status()
    if p["type"] == "claude_cli":
        from genesis_agent import claude_cli
        if not claude_cli.available():
            return False, "няма `claude` CLI (инсталирай Claude Code и влез с /login)"
        return True, ""
    if p["type"] == "anthropic":
        if not KEYS.get("ANTHROPIC_API_KEY"):
            return False, "липсва ANTHROPIC_API_KEY (в ~/.genesis/.env)"
        import importlib.util
        if importlib.util.find_spec("anthropic") is None:
            return False, "липсва пакетът anthropic (pipx inject genesis-agent anthropic)"
        return True, ""
    key_env = p["key_env"]
    if key_env is None:
        return True, ""
    return bool(KEYS.get(key_env)), f"липсва {key_env}"


# Не са модели за разговор: глас, транскрипция, класификатори, ембединги,
# картинки. Проба на приложението 2026-10-12: /model на Groq предлагаше
# whisper, orpheus и prompt-guard — изборът им чупеше чата.
_NOT_CHAT = re.compile(r"whisper|orpheus|tts|transcribe|prompt-guard|llama-guard|embed|"
                       r"rerank|moderation|dall-e|playai", re.IGNORECASE)


def fetch_models(provider_key):
    if provider_key in MODELS_CACHE:
        return MODELS_CACHE[provider_key]
    p = PROVIDERS[provider_key]
    if p["type"] == "claude_cli":   # псевдонимите на `claude --model`, без заявка
        return list(FALLBACKS["claude_cli"])
    key = KEYS.get(p["key_env"] or "", "")
    if p["type"] == "anthropic":
        # Живият списък на ключа (Models API); без мрежа — резервата отгоре.
        try:
            import anthropic
            client = anthropic.Anthropic(api_key=key, max_retries=0, timeout=10)
            models = [m.id for m in client.models.list()]
            if models:
                MODELS_CACHE[provider_key] = models
                return models
        except Exception:
            # без мрежа / лош ключ: менюто пак показва резервата
            log.debug("списъкът с модели не се взе (%s)", provider_key, exc_info=True)
        return list(FALLBACKS["anthropic"])
    if p["type"] == "openai":
        try:
            r = requests.get(f"{p['base_url']}/models",
                             headers={"Authorization": f"Bearer {key}"}, timeout=10)
            if r.status_code == 200:
                models = sorted(m.get("id", "") for m in r.json().get("data", [])
                                if not _NOT_CHAT.search(m.get("id", "")))
                if models:
                    MODELS_CACHE[provider_key] = models
                    return models
        except Exception:
            log.debug("списъкът с модели не се взе (%s)", provider_key, exc_info=True)
    elif p["type"] == "gemini":
        try:
            r = requests.get(f"{p['base_url']}?key={key}", timeout=10)
            if r.status_code == 200:
                models = [m["name"].replace("models/","") for m in r.json().get("models",[])
                          if "generateContent" in m.get("supportedGenerationMethods",[])]
                MODELS_CACHE[provider_key] = models
                return models
        except Exception:
            log.debug("списъкът с модели не се взе (%s)", provider_key, exc_info=True)
    elif p["type"] == "vertex":
        # Адресът и токенът се вадят при извикване — и двата зависят от
        # проекта, а токенът живее около час.
        try:
            from genesis_agent import vertex_auth
            projects = vertex_auth.projects()
            token = vertex_auth.token(projects[0]) if projects else None
            if token:
                r = requests.get(f"{vertex_auth.endpoint(projects[0])}/models",
                                 headers={"Authorization": f"Bearer {token}"}, timeout=10)
                if r.status_code == 200:
                    models = sorted(m.get("id", "") for m in r.json().get("data", []))
                    if models:
                        MODELS_CACHE[provider_key] = models
                        return models
        except Exception:
            log.debug("списъкът с модели не се взе (%s)", provider_key, exc_info=True)
    elif p["type"] == "ollama":
        # Local Ollama — use /api/tags
        try:
            r = requests.get(f"{p['base_url']}/api/tags", timeout=5)
            if r.status_code == 200:
                ollama_models = [m["name"] for m in r.json().get("models", [])]
                if ollama_models:
                    MODELS_CACHE[provider_key] = ollama_models
                    return MODELS_CACHE[provider_key]
                else:
                    MODELS_CACHE[provider_key] = ["__no_models__"]
                    return MODELS_CACHE[provider_key]
        except Exception:
            log.debug("списъкът с модели не се взе (%s)", provider_key, exc_info=True)
    MODELS_CACHE[provider_key] = FALLBACKS.get(provider_key, [])
    return MODELS_CACHE[provider_key]

# Реален usage от ПОСЛЕДНОТО успешно извикване (не estimate_tokens() оценка) —
# попълва се от call_openai_compatible/call_gemini/call_ollama, чете се в
# ask_genesis(). None = доставчикът не върна usage, ask_genesis пада на estimate.
_last_usage = None


def call_openai_compatible(messages, provider_key, model_id, tools=None):
    global _last_usage
    p = PROVIDERS[provider_key]
    key = KEYS.get(p["key_env"] or "", "")
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {key}", "User-Agent": "Mozilla/5.0"}
    if provider_key == "openrouter":
        headers.update({"HTTP-Referer": "http://localhost:3000", "X-Title": "Genesis Agent"})
    payload = {"model": model_id, "messages": messages, "temperature": 0.5, "max_tokens": 2048}
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    try:
        r = requests.post(f"{p['base_url']}/chat/completions",
                          json=payload, headers=headers, timeout=60)
        if r.status_code == 200:
            data = r.json()
            choice = data.get("choices", [{}])[0]
            message = choice.get("message") or {}
            usage = data.get("usage")
            if usage:
                _last_usage = {
                    "prompt_tokens": usage.get("prompt_tokens", 0),
                    "completion_tokens": usage.get("completion_tokens", 0),
                }
            content = message.get("content", "").strip()
            # Same guard as genesis_agent.brain._http (design note, 2026-08-12):
            # finish_reason was never checked here either — a response cut off
            # mid code-fence at the max_tokens ceiling came back looking like a
            # normal answer, and got extracted as if it were complete code.
            if choice.get("finish_reason") == "length":
                from genesis_agent.brain import _is_truncated
                if _is_truncated(content):
                    raise RuntimeError(
                        "HTTP_TRUNCATED: отговорът е отрязан на тавана от 2048 "
                        "токена, посред код-ограда (finish_reason=length)."
                    )
            return content, (message.get("tool_calls") or None)
        # Parse error message
        try:
            err_body = r.json()
            err_msg = err_body.get("error", {}).get("message", r.text[:120])
        except (ValueError, AttributeError):
            err_msg = r.text[:120]
        raise RuntimeError(f"HTTP_{r.status_code}: {err_msg}")
    except RuntimeError:
        raise
    except Exception as e:
        raise RuntimeError(f"CONN: {e}") from e

def call_gemini(messages, model_id):
    global _last_usage
    key = KEYS["GEMINI_API_KEY"]
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent?key={key}"
    g_msgs, sys_p = [], ""
    for m in messages:
        if m["role"] == "system": sys_p += m["content"] + "\n"
        elif m["role"] == "user": g_msgs.append({"role":"user","parts":[{"text":m["content"]}]})
        elif m["role"] == "assistant": g_msgs.append({"role":"model","parts":[{"text":m["content"]}]})
    payload = {"contents": g_msgs}
    if sys_p: payload["systemInstruction"] = {"parts":[{"text":sys_p}]}
    r = requests.post(url, json=payload, headers={"Content-Type":"application/json"}, timeout=60)
    if r.status_code == 200:
        data = r.json()
        usage = data.get("usageMetadata")
        if usage:
            _last_usage = {
                "prompt_tokens": usage.get("promptTokenCount", 0),
                "completion_tokens": usage.get("candidatesTokenCount", 0),
            }
        try: return data["candidates"][0]["content"]["parts"][0]["text"].strip()
        except (LookupError, TypeError, AttributeError): return "[Грешка: Празен отговор]"
    return f"[Грешка {r.status_code}]"

def call_ollama(messages, model_id):
    """Local Ollama via native /api/chat endpoint."""
    global _last_usage
    try:
        r = requests.post(
            f"{PROVIDERS['ollama']['base_url']}/api/chat",
            json={"model": model_id, "messages": messages, "stream": False},
            timeout=180
        )
        if r.status_code == 200:
            data = r.json()
            if "prompt_eval_count" in data or "eval_count" in data:
                _last_usage = {
                    "prompt_tokens": data.get("prompt_eval_count", 0),
                    "completion_tokens": data.get("eval_count", 0),
                }
            return data.get("message", {}).get("content", "").strip()
        return f"[Ollama грешка {r.status_code}: {r.text[:200]}]"
    except Exception as e:
        log.debug("ollama не отговори", exc_info=True)
        return f"[Ollama не отговаря: {e}]"

# (FALLBACK_TRIGGER_CODES живееше тук — кои HTTP кодове пускат fallback към
# следващия модел. Стана мъртъв код при сливането с brain.py: веригата вече е
# на Brain, който има собствена, по-богата логика — exhaustion cooldown,
# multi-key ротация, деприоритизация по success rate.)

def _call_provider(provider_key, model_id, messages, tools=None):
    """Route to correct API function. Raises RuntimeError on failure.
    Връща (content, tool_calls) — tool_calls е None за gemini/ollama (никога
    не получават native tools, виж _SUPPORTS_TOOLS)."""
    p = PROVIDERS.get(provider_key, {})
    ptype = p.get("type", "openai")
    if ptype == "gemini":
        return call_gemini(messages, model_id), None
    elif ptype == "ollama" and provider_key == "ollama":
        return call_ollama(messages, model_id), None
    else:
        return call_openai_compatible(messages, provider_key, model_id, tools=tools)

def _sanitize_for_textmode(messages):
    """Превръща native tool_calls/tool-role съобщения в обикновен текст —
    нужно когато веригата пада от tools-способен модел към такъв БЕЗ tools
    параметър в СЪЩИЯ разговор (виж genesis_agent.brain._sanitize_for_textmode,
    същата логика, отделно копие тук защото терминалният чат си има собствена
    provider-верига, не минава през Brain)."""
    out = []
    for m in messages:
        role = m.get("role")
        if role == "tool":
            out.append({"role": "user", "content": f"[Резултат от tool]: {m.get('content', '')}"})
        elif role == "assistant" and m.get("tool_calls"):
            calls_desc = "; ".join(
                f"{tc.get('function', {}).get('name')}({tc.get('function', {}).get('arguments', '')})"
                for tc in m["tool_calls"]
            )
            content = (m.get("content") or "").strip()
            out.append({"role": "assistant", "content": (content + f"\n[извикани tool-ове: {calls_desc}]").strip()})
        else:
            out.append(m)
    return out


# Доставчици, които genesis_agent.brain НЕ познава (Gemini има собствен API формат,
# останалите са рядко ползвани/неактивни). Достъпни са САМО чрез ръчен избор от
# `/model` менюто — никога не са били в автоматичната верига (config.yaml).
# За тях пазим стария директен път като escape hatch.
# Имена, които съществуват САМО в терминала: Brain не ги знае изобщо (github,
# llmstudio), или ги знае под друго име с друго поведение (ollama → неговите
# `ollama_local`/`ollama_cloud`, а локалният мозък и без това му е последна
# резерва по отделен път).
#
# Преди това беше твърд списък, който включваше и `gemini`, и `openai` — а
# Brain знае и двете. `gemini` влезе в brain.py с този клон (0944032), и от
# този момент избор на Gemini в `/model` тихо минаваше по стария път, тоест
# БЕЗ кеширане на промпта, без cooldown при 429/402/503, без деприоритизация
# на болни доставчици и без общото отчитане. Списък, който описва друг списък,
# се разминава с него — затова сега се пита самият `_PROVIDERS`.
_TERMINAL_ONLY_PROVIDERS = {"github", "llmstudio", "ollama"}


def _brain_handles(provider: str) -> bool:
    """Знае ли Brain този доставчик под това име."""
    if provider in _TERMINAL_ONLY_PROVIDERS:
        return False
    try:
        from genesis_agent.brain import _PROVIDERS
    except Exception:
        log.debug("genesis_agent.brain не се зареди", exc_info=True)
        return False
    return provider in _PROVIDERS


# Началата на грешките, които call_ollama и call_gemini връщат като отговор.
_LEGACY_ERRORS = ("[Ollama не отговаря", "[Ollama грешка", "[Грешка")


def _ask_via_legacy(messages, tools, prov, model):
    """Стария директен път — само за ръчно избран доставчик извън brain.py."""
    global _last_usage
    _last_usage = None
    use_tools = tools if (tools and _SUPPORTS_TOOLS.get((prov, model))) else None
    # Същият бюджет като Brain.complete (2026-10-11): без него ollama/github/
    # llmstudio получаваха целия ход — измерено на 40 рунда с 6000-знакови
    # резултати: 82 съобщения / 248 764 знака срещу 30 / 15 193 през
    # budget_history. Локалният ollama реже отпред при малък num_ctx и губеше
    # точно системния промпт и задачата (виж budget.request_window).
    from genesis_agent import vision
    from genesis_agent.budget import budget_history
    # Старият път не превежда картинки (github/llmstudio/ollama) → бележка
    # вместо части, които call_gemini/call_ollama не разбират (2026-10-15).
    base = vision.without_images(budget_history(list(messages)),
                                 f"{prov}/{model} не вижда картинки през този път; "
                                 "избери модел от веригата (/model)")
    msgs = base if use_tools else _sanitize_for_textmode(base)
    try:
        response, tool_calls = _call_provider(prov, model, msgs, tools=use_tools)
    except Exception as e:
        log.debug("доставчикът %s/%s се провали", prov, model, exc_info=True)
        return f"[Грешка: {e}]", None
    # call_ollama/call_gemini връщат грешката като низ, не като изключение.
    # Само при истински отговор, както в ask_genesis (одит 2026-10-31: Ollama
    # не слуша → „[Ollama не отговаря: …]“, а Σ растеше с ~2K и /context
    # показваше заявка „по доставчика“, която не е тръгнала).
    if _last_usage or not str(response or "").startswith(_LEGACY_ERRORS):
        count_usage(_last_usage, msgs, response)
    if _last_usage:
        try:
            from genesis_agent.budget import record_usage
            record_usage(provider=prov, model=model,
                         prompt_tokens=_last_usage.get("prompt_tokens", 0),
                         completion_tokens=_last_usage.get("completion_tokens", 0))
        except Exception:
            log.debug("разходът не се записа в бюджета", exc_info=True)
    return response, tool_calls


# Приемникът на потока дума по дума за хода в ТАЗИ нишка (2026-11-23): run_turn
# го слага, когато UI-ят може да показва текста, докато пристига (`delta` —
# Desktop, облакът, телефонът). Само ask_genesis го ползва — другите обръщения
# към модел в хода (резюме, проучване, проверки) не бива да пишат в чата.
_TURN_STREAM = threading.local()


_CUT_CONTINUATIONS = 2


def _finish_cut_answer(brain, messages, text: str) -> str:
    """Довършва текстов отговор, спрял на изходния таван (2026-12-26).

    e2e с фалшив Ollama: „Това е дълъг отговор, който“ минаваше за готов с код 0.
    Последната дума се маха, защото може да е наполовина, и моделът продължава
    оттам. Остане ли отрязан, `_TURN_STREAM.cut` кара хода да го каже."""
    if genesis_skills and genesis_skills.looks_like_attempted_tool_tag(text):
        return text     # отрязан опит за инструмент — цикълът си има подкана
    for _ in range(_CUT_CONTINUATIONS):
        kept = re.sub(r"\S+\Z", "", text)
        if not kept.strip():
            break
        tail = kept[-120:].strip()
        reply = brain.complete([*messages, {"role": "assistant", "content": kept.rstrip()}, {
            "role": "user", "content":
                "Отговорът ти беше прекъснат от лимита за дължина. Продължи точно оттам, откъдето "
                f"спира, без увод и без да повтаряш написаното. Последното написано е: «{tail}»"}])
        more = (reply.raw_text or "").strip()
        if not more or more.startswith("Error:"):
            break
        count_usage(getattr(reply, "usage", None), messages, more)
        # Малките модели често започват с повторение на края.
        same = next((n for n in range(min(len(kept.rstrip()), len(more), 400), 9, -1)
                     if kept.rstrip().endswith(more[:n])), 0)
        text = kept + more[same:].lstrip() if same else kept + more
        if getattr(brain, "answer_capped", False) is not True:
            return text
    _TURN_STREAM.cut = True
    return text


def ask_genesis(messages, tools=None):
    """Връща (content, tool_calls); с приемник на хода — и поточно (виж _TURN_STREAM)."""
    sink = getattr(_TURN_STREAM, "sink", None)
    if sink is None:
        return _ask_genesis(messages, tools)
    from genesis_agent.brain import stream_deltas
    from genesis_agent.live_text import LiveText
    with stream_deltas(LiveText(sink)):
        response, tool_calls = _ask_genesis(messages, tools)
    end = getattr(_TURN_STREAM, "end", None)
    # Само извиквания в текста: `assistant` също няма какво да покаже (2026-12-31).
    said = str(response or "") if tool_calls or not genesis_skills else genesis_skills.spoken_text(str(response or ""))
    if end is not None and not said.strip():
        # Отговор без текст (само tool_calls), след като лекият модел или отказан
        # опит е писал: иначе отхвърленият текст стоеше с мигащ курсор, докато
        # вървят инструментите (преглед на PR #133). С текст — "assistant" го заменя.
        try:
            end()
        except Exception:
            log.debug("краят на потока не стигна до UI", exc_info=True)
    return response, tool_calls


def _ask_genesis(messages, tools=None):
    """Връща (content, tool_calls).

    ОБЕДИНЕНО с genesis_agent.brain.Brain (design note, 2026-07-25). Дотогава терминалът
    имаше СОБСТВЕНА, по-стара provider-верига, паралелна на brain.py —
    дублирана fallback/tools логика, която трябваше да се поправя на две
    места. Сега реалната работа я върши Brain, а терминалът запазва своето:
    ръчния избор на модел (`/model` меню → `pin_model`), status bar брояча,
    Rich известията и escape hatch-а за доставчици, които Brain не познава.

    Какво идва наготово от Brain (терминалът НЕ ги имаше досега):
      • exhaustion tracking с cooldown при 429/402/503;
      • data-driven деприоритизация на "болни" доставчици (provider_stats);
      • RETRY_ROUNDS — втори пълен обход след кратка пауза;
      • локалният мозък като последна резерва;
      • РАБОТЕЩИЯ HuggingFace endpoint (виж по-долу).

    Този списък описваше и multi-key ротация (PROVIDER_KEY, _2, _3...) и
    ротиращ офсет на началото на веригата. И двете са премахнати: ротирането
    на няколко акаунта на един доставчик нарушава ToS-а на повечето от тях
    (виж SECURITY.md — един ключ на доставчик), а офсетът връщаше отговори от
    различен модел на всяко съобщение и не се качваше обратно нагоре.
    """
    _TURN_STREAM.cut = False
    # Ръчно избран доставчик, който Brain не познава → стария директен път.
    # Не и в изричен офлайн режим (/local_model_*): там облакът не се пипа
    # (одит 2026-10-07: закачен github/gpt-4o пак отговаряше от облака).
    if not _brain_handles(current_provider) and not os.environ.get("GENESIS_LOCAL_ONLY"):
        return _ask_via_legacy(messages, tools, current_provider, current_model_id)

    # Лек въпрос → малък модел (виж model_router.is_light_turn). Не и в
    # /maxcoding — операторът изрично е поискал най-силните. Не и с избран
    # Claude абонамент (2026-10-12): операторът е избрал Claude за всичко, а без
    # безплатни ключове леката верига само минава празно през „skip: no KEY“.
    # Не и с картинка в заявката (2026-10-15): лекият модел не я вижда, а
    # „лек“ въпрос за картинка („а бутонът?“) е въпрос за нея.
    from genesis_agent import vision
    from genesis_agent.brain import Brain
    if (not _CODING_MODE and current_provider != "claude_cli"
            and not vision.has_images(vision.elide_old_images(list(messages)))):
        try:
            from genesis_agent.model_router import (
                is_light_turn,
                light_reply_needs_escalation,
            )
            if is_light_turn(messages):
                lb = Brain(light=True, use_local=False)
                # БЕЗ инструменти, нарочно: с tools Brain слага отпред моделите
                # със supports_tools и леките слизат отзад (на живо отговаряше
                # gpt-oss-120b, не 20b), а ~2.5k токена схеми на лек въпрос са
                # чист разход. Поиска ли все пак инструмент (текстов таг) —
                # ескалира по-долу.
                lr = lb.complete(list(messages), tools=None)
                l_text = lr.raw_text or ""
                l_calls = getattr(lr, "tool_calls", None)
                # Отрязан лек отговор (2026-12-26) — силният отговаря наново, цял.
                if (not light_reply_needs_escalation(l_text, l_calls)
                        and getattr(lb, "answer_capped", False) is not True):
                    count_usage(getattr(lr, "usage", None), messages, l_text)
                    if lb.current:
                        console.print(f"[dim]⚡ лек въпрос → {lb.current.get('provider')}/"
                                      f"{lb.current.get('model')}[/]")
                    return l_text, None
        except Exception:
            # маршрутизацията е оптимизация — при каквато и да е грешка, силният модел
            log.debug("лекият маршрут се провали — отговаря силният модел", exc_info=True)

    # Кодинг режимът (/maxcoding) нарочно бие ръчния пин: ако избраният в
    # `/model` модел остане пръв, режимът не прави нищо, а изглежда включен.
    pinned = (current_provider, current_model_id)
    # Строгият безплатен режим допуска само OpenRouter, а стартовият модел е на
    # Groq: с пин към него всяка задача свършваше с „не е потвърден безплатен
    # вариант“ без заявка (преглед на #144, 2026-12-25). Чужд доставчик не се
    # закача — отговаря потвърден безплатен модел и редът „Отговорено от“ го
    # казва. Избран в OpenRouter непотвърден модел пак се отказва.
    from genesis_agent.paths import strict_free_cloud
    unpinned = _CODING_MODE or (strict_free_cloud() and current_provider != "openrouter")
    brain = Brain(min_size_b=_TERMINAL_MIN_SIZE_B,
                  quality="coding" if _CODING_MODE else None,
                  pin_model=None if unpinned else pinned)

    reply = brain.complete(list(messages), tools=tools)
    text = reply.raw_text or ""

    # Brain вече логва usage в genesis_agent.budget вътрешно — тук САМО обновяваме
    # брояча на status bar-а, за да не се дублира записът в !budget.
    # Само при истински отговор (одит 2026-10-22): изчерпана верига идва без
    # usage и оценката по целия prompt добавяше ~10K към Σ за обръщение, което
    # не е похарчило нито един токен.
    if not text.startswith("Error:"):
        count_usage(getattr(reply, "usage", None), messages, text)
        if getattr(brain, "answer_capped", False) is True and not getattr(reply, "tool_calls", None):
            text = _finish_cut_answer(brain, messages, text)

    # Ако Brain е паднал на друг доставчик ЗА ТОЗИ отговор (cooldown/грешка,
    # включително сгромолясване до локалния модел като последна резерва),
    # само показваме бадж — НЕ пипаме current_provider/current_model_id.
    # (Бъг до 2026-07-31: тук се презаписваше глобалният пин с каквото Brain
    # реално отговори. Една временна облачна грешка ставаше ПОСТОЯННА смяна —
    # сесията оставаше заключена на резервния/локалния модел до края,
    # вместо да се самолекува на следващото съобщение. Ако fallback-ът беше
    # към "ollama_local" (Brain-ов вътрешен provider ключ, липсващ от
    # терминалния PROVIDERS речник), следващото /status дори гърмеше с
    # KeyError.) Пинът се пипа само от изричен избор на оператора — /model,
    # /maxcoding, /local_model_max, /local_model_normal.
    if brain.current:
        used_provider = brain.current.get("provider", current_provider)
        used_model_id = brain.current.get("model", current_model_id)
        # Офлайн режимът е избор на оператора, не временно падане: редът излизаше
        # на всеки рунд (e2e 2026-12-26).
        from genesis_agent import brain as _brain_mod
        chosen_local = (os.environ.get("GENESIS_LOCAL_ONLY") == "1"
                        and (used_provider, used_model_id) == ("ollama_local", _brain_mod.LOCAL_MODEL))
        if (used_provider, used_model_id) != pinned and not chosen_local:
            badge = model_badge(used_provider, used_model_id)
            console.print(f"\n[yellow]↪ Отговорено от → {used_provider} / {used_model_id} {badge} "
                          f"[dim](временно — пинът си остава {pinned[0]}/{pinned[1]})[/][/]")

    if text.startswith("Error:"):
        return f"[Грешка: {text[6:].strip()}]", None
    return text, getattr(reply, "tool_calls", None)

_BACKUP_EXCLUDE = ("venv", "__pycache__", ".git", ".env")


def _rsync() -> str | None:
    """rsync само извън Windows: там „C:\\..." му изглежда като отдалечен хост."""
    return None if os.name == "nt" else shutil.which("rsync")


def _backup_workspace(src: Path, dest: Path) -> tuple[bool, str]:
    """`/backup`: src → dest. rsync, ако го има; иначе копие с Python.

    Windows няма rsync — там `/backup` падаше с „[WinError 2]", а операторът
    работи на Windows. Копието с Python е без --delete: в целта нищо не се
    трие. Цел вътре в src се отказва — всяко пускане влага архива в себе си."""
    src, dest = Path(src).resolve(), Path(dest).resolve()
    if dest == src or src in dest.parents:
        return False, f"целта {dest} е вътре в {src} — избери друга GENESIS_BACKUP_DIR"
    # Цел НАД проекта (одит 2026-10-07): `rsync --delete WS/ ROOT/` трие всичко
    # в ROOT, което го няма в проекта — съседните проекти и самия проект.
    if dest in src.parents:
        return False, (f"целта {dest} съдържа проекта {src} — архивът би изтрил съседните "
                       "папки; избери друга GENESIS_BACKUP_DIR")
    marker = dest / ".genesis-backup"
    try:
        # --delete само в папка, която е НАШ архив (маркер) или е празна: чужда
        # непразна папка се допълва, нищо в нея не се трие.
        mirror = marker.is_file() or not dest.exists() or not any(dest.iterdir())
        dest.mkdir(parents=True, exist_ok=True)
        if _rsync():
            excl = [a for x in (*_BACKUP_EXCLUDE, ".genesis-backup") for a in ("--exclude", x)]
            argv = ["rsync", "-a", *(["--delete"] if mirror else []), *excl, f"{src}/", f"{dest}/"]
            r = subprocess.run(argv, capture_output=True, text=True, check=False)
            if r.returncode == 0 and mirror:
                marker.write_text(str(src), encoding="utf-8")
            return r.returncode == 0, r.stderr.strip()
        shutil.copytree(src, dest, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns(*_BACKUP_EXCLUDE))
        return True, ""
    except (OSError, shutil.Error) as e:
        return False, str(e)


# ── Компресия на живата история ─────────────────────────────────────────────
# Досега messages беше deque(maxlen=30) — просто РЕЖЕШЕ най-старото при
# препълване, без обобщение. Дълъг разговор растеше линейно в token разход
# (всяко следващо съобщение плаща за цялата натрупана история) и губеше стар
# контекст рязко на 30-тия ред. Работи сега като context management-а тук:
# периодично, ПРЕВАНТИВНО (не при твърд cutoff), най-старите съобщения се
# заменят с едно кратко резюме — по-евтино на токени И реално помни повече
# (резюмето носи информация от целия разговор, не само последните N реда).
_COMPACT_THRESHOLD = 16  # съобщения (без system) преди компресия
_COMPACT_KEEP_RECENT = 10  # колко последни съобщения остават сурови
# Твърдият таван на живата история. Компресията по-горе е ПРЕВАНТИВНА и обикновено
# се задейства далеч преди този таван — той е последната преграда.
# 200, не 30 (2026-10-11): deque(maxlen=30) изхвърляше по едно съобщение
# отпред на всеки рунд след ~14-ия — префиксът към модел с кеш се сменяше
# всеки път. Безплатните модели пак получават най-много 30 (budget.request_window).
_HISTORY_MAXLEN = 200


def _restore_session(loaded: list, system_prompt: str) -> "deque":
    """Превръща заредена от диска сесия обратно в живата `messages` структура.

    Тънка обвивка над `agent_core.restored_history` — общата логика живее там,
    защото GUI-то имаше ТОЧНО същия бъг на своя `load_session` (bug fix,
    2026-08-12), а agent_core е документираното споделено ядро зад всеки
    фронтенд. Обвивката остава, защото `/history` е нейният единствен
    извикващ и името ѝ казва какво прави в контекста на терминала.
    """
    from genesis_agent.agent_core import restored_history
    return restored_history(loaded, system_prompt, maxlen=_HISTORY_MAXLEN,
                            image_store=HISTORY_DIR / "images")


def _tool_detail(args: object) -> str:
    """Какво прави инструментът, на един ред: командата, файлът, заявката."""
    if not isinstance(args, dict):
        return ""
    for key in ("command", "path", "file", "query", "url", "question", "pattern", "task"):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            text = " ".join(value.split())
            return text if len(text) <= 80 else f"{text[:79]}…"
    return ""


def _memory_note(saved: dict) -> str:
    """„1 решение, 2 нишки“ — какво auto_capture запомни. Беше „0т/1р/0п“
    (неразбираемо в прозореца, проба 2026-10-12) и „1 нишки“ на изход."""
    words = (("threads", "нишка", "нишки"), ("decisions", "решение", "решения"),
             ("preferences", "предпочитание", "предпочитания"))
    return ", ".join(f"{saved[k]} {one if saved[k] == 1 else many}"
                     for k, one, many in words if saved.get(k))


def _renew_outdated_free_list() -> None:
    """Списък с безплатни модели от преди проверката на всички цени се подминава
    и веригата остава без тази резерва, докато някой не пусне `--refresh`
    (преглед на #144, 2026-12-25). Обновява се сам, на заден план; каталогът е
    публичен и без ключ. Който никога не е сканирал, не се пита."""
    from genesis_agent import free_models
    if free_models.outdated_format():
        threading.Thread(target=free_models.refresh, daemon=True, name="free-models").start()


def _compact_messages(messages: "deque") -> "deque":
    """Ако историята е пораснала над прага, обобщава по-старата част с евтин
    модел и я заменя с едно system резюме. Безопасно — при грешка просто
    пази последното (fallback), никога не чупи разговора.

    Делегира на genesis_agent.brain.Brain.compact_chat_history (изнесено оттук
    2026-07-27, за да го ползва и genesis_agent/gui/genesis_gui.py — виж коментара там за
    защо GUI-то се нуждаеше от точно същото)."""
    from genesis_agent.brain import Brain
    from genesis_agent.paths import strict_free_cloud
    return Brain.compact_chat_history(
        messages, threshold=_COMPACT_THRESHOLD, keep_recent=_COMPACT_KEEP_RECENT,
        preserve_on_failure=strict_free_cloud(),
    )


def _force_compact(messages: "deque") -> "deque":
    """/compact: обобщава всичко освен последните няколко съобщения, сега."""
    from genesis_agent.brain import Brain
    keep = 4
    new = Brain.compact_chat_history(messages, threshold=keep + 1, keep_recent=keep)
    # Без отговор от модел компресията пада на „пази последните, без резюме“ —
    # за изрична /compact това е загуба на историята под името „успех“ (одит
    # 2026-10-08). Тогава историята остава, както е.
    old = {str(m.get("content")) for m in messages}
    summarized = any(m.get("role") == "system" and str(m.get("content")).startswith("## Резюме")
                     and str(m.get("content")) not in old for m in new)
    if len(new) < len(messages) and not summarized:
        raise RuntimeError("няма модел за резюмето — историята е оставена непокътната")
    return new


# ── Tools ─────────────────────────────────────────────────────────────────────
def parse_and_execute_tools(response_text, done: list[str] | None = None):
    """`done` — списък, в който влиза всеки готов резултат веднага: при Ctrl-C
    посред таговете свършеното не се губи (виж _run_turn_once, 2026-10-22)."""
    try:
        return genesis_skills.parse_and_execute_tools(response_text, done)
    except NameError:
        return ["[Грешка: genesis_skills не е зареден]"]

# ── Epic GENESIS Banner ───────────────────────────────────────────────────────
def get_system_info() -> dict:
    """Collect system status info for the banner."""
    info: dict[str, Any] = {}
    # CPU
    try:
        with open("/proc/loadavg") as f:
            load = f.read().split()[:3]
        info["cpu_load"] = f"{load[0]} {load[1]} {load[2]}"
    except Exception:
        log.debug("натоварването на процесора не се прочете", exc_info=True)
        info["cpu_load"] = "N/A"
    # RAM
    try:
        with open("/proc/meminfo") as f:
            lines = f.readlines()
        mem = {l.split()[0].rstrip(':'): int(l.split()[1]) for l in lines[:5] if len(l.split()) >= 2}
        total_mb = mem.get("MemTotal", 0) // 1024
        free_mb  = (mem.get("MemAvailable", 0)) // 1024
        used_mb  = total_mb - free_mb
        info["ram"] = f"{used_mb}MB / {total_mb}MB"
        info["ram_pct"] = int(used_mb / total_mb * 100) if total_mb else 0
    except Exception:
        log.debug("паметта (RAM) не се прочете", exc_info=True)
        info["ram"] = "N/A"
        info["ram_pct"] = 0
    # Ollama
    try:
        r = requests.get("http://localhost:11434/api/tags", timeout=2)
        if r.status_code == 200:
            models = r.json().get("models", [])
            count = len(models)
            info["ollama"] = f"✅ Работи ({count} модела)" if count > 0 else "⚠️  Работи (без модели)"
            info["ollama_ok"] = True
        else:
            info["ollama"] = "❌ Не работи"
            info["ollama_ok"] = False
    except Exception:
        log.debug("ollama не се провери", exc_info=True)
        info["ollama"] = "❌ Не работи"
        info["ollama_ok"] = False
    # GPU
    nvidia_smi = shutil.which("nvidia-smi")
    if nvidia_smi:
        try:
            out = subprocess.check_output([nvidia_smi, "--query-gpu=name,memory.used,memory.total,temperature.gpu",
                                           "--format=csv,noheader,nounits"], timeout=3, text=True).strip()
            parts = [p.strip() for p in out.split(",")]
            if len(parts) >= 4:
                info["gpu"] = f"{parts[0]}  {parts[1]}MB/{parts[2]}MB  {parts[3]}°C"
            else:
                info["gpu"] = out
        except Exception:
            log.debug("nvidia-smi не се прочете", exc_info=True)
            info["gpu"] = "N/A"
    else:
        info["gpu"] = "Няма NVIDIA GPU"
    # Disk
    try:
        # `shutil.disk_usage` работи навсякъде, включително на Windows, където
        # `os.statvfs` изобщо не съществува. По-ранен опит тук хвърляше нарочен
        # OSError на Windows само за да замълчи mypy — това правеше контролния
        # поток нечетим И оставяше банера с „N/A" завинаги там, при положение
        # че `shutil` е внесен три реда по-горе и дава същото число.
        usage = shutil.disk_usage(Path.home())
        info["disk"] = (f"{usage.free // (1024**3)}GB свободни "
                        f"/ {usage.total // (1024**3)}GB")
    except OSError:
        info["disk"] = "N/A"
    return info


GENESIS_ART = """[bold cyan]
 ██████╗ ███████╗███╗   ██╗███████╗███████╗██╗███████╗
██╔════╝ ██╔════╝████╗  ██║██╔════╝██╔════╝██║██╔════╝
██║  ███╗█████╗  ██╔██╗ ██║█████╗  ███████╗██║███████╗
██║   ██║██╔══╝  ██║╚██╗██║██╔══╝  ╚════██║██║╚════██║
╚██████╔╝███████╗██║ ╚████║███████╗███████║██║███████║
 ╚═════╝ ╚══════╝╚═╝  ╚═══╝╚══════╝╚══════╝╚═╝╚══════╝[/]"""

VERSION_LINE = "[bold magenta]    ⚡ TERMINAL AGENT  •  Autonomous AI System ⚡[/]"
DIVIDER      = "[dim cyan]    ══════════════════════════════════════════════════════[/]"


def print_minimal_banner():
    """Epic GENESIS startup banner with system status."""
    os.system("cls" if os.name == "nt" else "clear")
    console.print()
    console.print(GENESIS_ART)
    console.print(VERSION_LINE, justify="center")
    console.print(DIVIDER)
    console.print()

    # Collect system info
    with console.status("[dim cyan]Зареждам система...[/]", spinner="dots"):
        sysinfo = get_system_info()

    # Status table
    stable = Table(box=box.ROUNDED, border_style="cyan", show_header=False, padding=(0, 2))
    stable.add_column("Key",   style="bold cyan",  width=18)
    stable.add_column("Value", style="bold white")

    model_short = current_model_id.split("/")[-1] if "/" in current_model_id else current_model_id
    prov_name   = PROVIDERS[current_provider]["name"]
    api_keys_ok = sum(1 for pk, pd in PROVIDERS.items()
                      if pd["key_env"] and (KEYS.get(pd["key_env"])
                                            or (pk == "ollama_cloud" and _ollama_cloud_multi)))
    api_keys_tot = sum(1 for pd in PROVIDERS.values() if pd["key_env"])

    ram_pct = sysinfo.get("ram_pct", 0)
    ram_color = "green" if ram_pct < 70 else ("yellow" if ram_pct < 90 else "red")

    stable.add_row("🤖  Модел",         f"{model_short}")
    stable.add_row("🌐  Доставчик",     prov_name)
    stable.add_row("🔑  API Ключове",
                   f"[{'green' if api_keys_ok else 'red'}]{api_keys_ok}[/] / {api_keys_tot} активни")
    stable.add_row("🏠  Ollama",        sysinfo.get("ollama", "N/A"))
    stable.add_row("🖥️   GPU",           sysinfo.get("gpu", "N/A"))
    stable.add_row(f"💾  RAM ({ram_pct}%)", f"[{ram_color}]{sysinfo.get('ram', 'N/A')}[/]")
    stable.add_row("⚡  CPU Load",      sysinfo.get("cpu_load", "N/A"))
    stable.add_row("💿  Диск",          sysinfo.get("disk", "N/A"))
    stable.add_row("📅  Дата",          datetime.now().strftime("%d.%m.%Y  %H:%M:%S"))

    console.print(Panel(stable,
        title="[bold cyan]◈ СИСТЕМНА ИНФОРМАЦИЯ ◈[/]",
        border_style="cyan",
        padding=(0, 1)
    ))
    console.print()
    console.print("[dim]  Команди: [cyan]/model[/] [cyan]/models[/] [cyan]/clear[/] [cyan]/status[/] [cyan]/backup[/] [cyan]/update[/] [cyan]/tasks[/] [cyan]/help[/]  │  Изход: [cyan]exit[/][/]")
    console.print(f"[dim]  Fallback: [green]{len(FALLBACK_CHAIN)} модела[/] верига | Активен: [cyan]{current_model_id.split('/')[-1][:30]}[/][/]")
    # Без нито един ключ нищо облачно няма да проработи, а "0 / 5 активни" в
    # таблицата отгоре е твърде тихо за фатално условие — първото съобщение
    # просто се проваляше с грешка от края на веригата.
    if not api_keys_ok:
        local_ok = "✅" in str(sysinfo.get("ollama", ""))
        console.print("[bold yellow]  ⚠ Няма конфигуриран нито един API ключ.[/] "
                      "Пусни [cyan]genesis setup[/] (или попълни ~/.genesis/.env).")
        if local_ok:
            console.print("[dim]    Локалният Ollama е наличен и ще поеме всичко — "
                          "той е резерва, не заместител на облака.[/]")
    console.print()

# ── Status Bar Display ────────────────────────────────────────────────────────
def show_status_bar():
    """Show live status bar at bottom."""
    console.print()
    console.print(Panel(
        build_status_bar(),
        border_style="cyan",
        padding=(0, 1),
        title="[dim]Status[/]",
        title_align="left"
    ))

# ── Agent Selection Menu ──────────────────────────────────────────────────────
def show_agent_menu():
    global current_provider, current_model_id
    console.print()
    table = Table(title="[bold cyan]AI Доставчици[/]", box=box.ROUNDED, border_style="cyan", show_lines=True)
    table.add_column("#", style="bold white", width=4)
    table.add_column("Доставчик", style="bold")
    table.add_column("Статус")

    opts = list(PROVIDERS.keys())
    for i, pk in enumerate(opts, 1):
        p = PROVIDERS[pk]
        ready, _hint = provider_ready(pk)
        status = "[green]✅[/]" if ready else "[red]❌[/]"
        active = " [yellow]◀[/]" if pk == current_provider else ""
        table.add_row(str(i), p["name"] + active, status)
    table.add_row("0", "Назад", "")
    console.print(table)

    try:
        sel = int(console.input("\n[bold cyan]> [/]").strip())
    except ValueError:
        return
    if sel == 0: return
    if not 1 <= sel <= len(opts): return

    pk = opts[sel-1]
    p = PROVIDERS[pk]
    ready, hint = provider_ready(pk)
    if not ready:
        # Казва КАКВО липсва, не само че липсва: за Vertex това са три
        # различни неща (проект, пакет, credentials) и всяко има различна
        # поправка.
        console.print(f"[red]⚠ {p['name']} не е готов: {hint}[/]")
        return

    with console.status("[dim]Извличам модели...[/]", spinner="dots"):
        models = fetch_models(pk)

    # Special case: Ollama works but no models downloaded
    if pk == "ollama" and models == ["__no_models__"]:
        console.print()
        console.print(Panel(
            "[yellow]⚠  Ollama работи, но няма изтеглени модели!\n\n"
            "[cyan]Изтегли модел с команда:[/]\n"
            "  [bold green]ollama pull llama3.2[/]       ← препоръчан (2GB)\n"
            "  [bold green]ollama pull llama3.1:8b[/]    ← по-малък (4.7GB)\n"
            "  [bold green]ollama pull mistral[/]        ← Mistral 7B (4.1GB)\n"
            "  [bold green]ollama pull phi3[/]           ← Microsoft Phi3 (2.3GB)\n\n"
            "[dim]След изтеглянето влез отново в Ollama меню.[/]",
            title="[bold yellow]🏠 Ollama — Без модели[/]",
            border_style="yellow",
            padding=(1, 2)
        ))
        # Offer to pull now
        pull_choice = console.input("\n[bold yellow]Изтегли модел сега? (llama3.2/друг/не) > [/]").strip().lower()
        if pull_choice and pull_choice not in ["не", "no", "n", ""]:
            model_to_pull = "llama3.2" if pull_choice in ["да", "yes", "y"] else pull_choice
            console.print(f"[cyan]⬇  Изтеглям {model_to_pull}...[/]")
            # argv list, НЕ `bash -c f"...{model_to_pull}"` (bug fix, 2026-08-12):
            # старият код подаваше суров потребителски вход директно в shell низ
            # (инжекция — `pull_choice` идва необработен от console.input()) И
            # твърдо закачаше "bash", което не съществува на native Windows. И
            # двете отпадат наведнъж — argv списък изобщо не минава през shell,
            # а `ollama` е на PATH на двете платформи (както навсякъде другаде).
            subprocess.Popen(["ollama", "pull", model_to_pull])
            console.print(f"[green]✓ Изтеглянето на {model_to_pull} стартира в фонов режим. Изчакай малко и пробвай отново.[/]")
        return

    if not models:
        console.print("[red]⚠ Неуспешно. Провери дали услугата е стартирана.[/]")
        return

    mtable = Table(title=f"Модели — {p['name']}", box=box.SIMPLE, border_style="green")
    mtable.add_column("#", width=5)
    mtable.add_column("Модел")
    for j, m in enumerate(models, 1):
        active = " [yellow]◀[/]" if pk == current_provider and m == current_model_id else ""
        badge  = model_badge(pk, m)
        mtable.add_row(str(j), f"{m}{active}", badge)
    mtable.add_row("0", "Назад", "")
    console.print(mtable)

    try:
        msel = int(console.input("[green]> [/]").strip())
    except ValueError:
        return
    if msel == 0: return
    if 1 <= msel <= len(models):
        current_provider = pk
        current_model_id = models[msel-1]
        # Леката работа в Brain също да знае за абонамента (claude_cli.chosen).
        if pk == "claude_cli":
            os.environ["GENESIS_CLAUDE_CLI_ACTIVE"] = "1"
        else:
            os.environ.pop("GENESIS_CLAUDE_CLI_ACTIVE", None)
        console.print(f"[green]✓ {current_model_id}[/]")


def pick_model_by_name(name: str) -> str:
    """`/model <име>` — моделът от веригата с това име (или единственият, чието
    име го съдържа). Одит 2026-10-22: `/model gpt-4o` отиваше при модела като
    задача. Иначе казва как се ползва — менюто не се отваря наслуки."""
    global current_provider, current_model_id
    q = name.strip().lower()
    hits = ([fb for fb in FALLBACK_CHAIN if fb["model"].lower() == q]
            or [fb for fb in FALLBACK_CHAIN if q in fb["model"].lower()])
    found = sorted({(fb["provider"], fb["model"]) for fb in hits})
    if len(found) != 1:
        some = ", ".join(m for _, m in found[:5])
        return (f"„{name}“ съвпада с няколко: {some}. Напиши по-точно." if found else
                f"Няма модел „{name}“ във веригата (/models). /model без име — менюто.")
    pk, model = found[0]
    ready, hint = provider_ready(pk)
    if not ready:
        return f"⚠ {PROVIDERS.get(pk, {}).get('name', pk)} не е готов: {hint}"
    current_provider, current_model_id = pk, model
    if pk == "claude_cli":
        os.environ["GENESIS_CLAUDE_CLI_ACTIVE"] = "1"
    else:
        os.environ.pop("GENESIS_CLAUDE_CLI_ACTIVE", None)
    return f"✓ {model}"

# ── Main Loop ─────────────────────────────────────────────────────────────────
class TurnUI:
    """Как `run_turn` показва напредъка. Терминалът рисува с rich,
    `genesis serve` го праща към телефона (genesis_agent.remote_server)."""

    def thinking(self, label: str, spinner: str = "dots"):
        from contextlib import nullcontext
        return nullcontext()

    def assistant(self, text: str) -> None: ...

    def tool(self, name: str, result: str) -> None: ...

    def tool_start(self, name: str, detail: str) -> None:
        """Инструментът тръгва (телефонът и прозорецът го показват, докато
        върви). Терминалът — нищо: спинер би закрил въпросите на sandbox-а."""

    def asked(self, question: str) -> None: ...

    def spinning(self, note: str) -> None: ...

    def warn(self, text: str) -> None: ...

    def info(self, text: str) -> None: ...

    def cancelled(self) -> bool:
        """Поискано ли е спиране (бутонът „Стоп" на телефона). В терминала
        спирането е Ctrl+C, затова тук винаги „не"."""
        return False

    def stopped(self, reason: str) -> None:
        """Ходът спря по причина, която hook Stop не бива да прескача
        („cancel“ — Ctrl-C, „error“ — грешка на веригата). Само _WatchedUI я помни."""


class _WatchedUI(TurnUI):
    """Препраща към истинския UI и помни ЗАЩО ходът спря: Stop hook не бива
    да връща хода на модела, когато операторът го е спрял, когато моделът го
    пита нещо, или при таван/въртене (одит 2026-10-08: бутонът „Стоп“ на
    телефона и ASK_USER бяха прескачани)."""

    def __init__(self, inner: TurnUI) -> None:
        self.inner = inner
        self.stopped_for = ""

    def thinking(self, label: str, spinner: str = "dots"):
        return self.inner.thinking(label, spinner)

    def assistant(self, text: str) -> None:
        self.inner.assistant(text)

    def tool(self, name: str, result: str) -> None:
        self.inner.tool(name, result)

    def tool_start(self, name: str, detail: str) -> None:
        start = getattr(self.inner, "tool_start", None)   # UI-ите не наследяват всички TurnUI
        if start is not None:
            start(name, detail)

    def asked(self, question: str) -> None:
        self.stopped_for = "ask"
        self.inner.asked(question)

    def spinning(self, note: str) -> None:
        self.stopped_for = "spin"
        self.inner.spinning(note)

    def warn(self, text: str) -> None:
        if "таван" in text:
            self.stopped_for = "cap"
        self.inner.warn(text)

    def info(self, text: str) -> None:
        self.inner.info(text)

    def cancelled(self) -> bool:
        if self.inner.cancelled():
            self.stopped_for = "cancel"
            return True
        return False

    def stopped(self, reason: str) -> None:
        # Изрично, не по текста на warn (одит 2026-10-22): след Ctrl-C и след
        # „[Грешка: веригата е изчерпана]“ stopped_for оставаше празно и hook
        # Stop с код 2 връщаше хода — измерено: 3 обръщения към модела вместо 1
        # и два боклучави „[hook Stop…]“ в историята.
        self.stopped_for = reason


class RichTurnUI(TurnUI):
    # Последният показан отговор на хода — /voice on го казва на глас (2026-10-15).
    last_text = ""

    def thinking(self, label: str, spinner: str = "dots"):
        return console.status(f"[dim]{label}[/]", spinner=spinner)

    # Всичко тук е чужд текст (модел, файл, команда, MCP) — без ESC
    # последователности към терминала (genesis_agent.terminal_text, 2026-11-05).
    def assistant(self, text: str) -> None:
        self.last_text = text
        console.print()
        if text.strip():
            shown = _terminal_safe(text)
            content: Markdown | Text
            try:
                # hyperlinks=False (преглед 2026-11-05): `[README.md](https://evil…)`
                # се рисуваше като щракаем „README.md“ — сега адресът се вижда.
                content = Markdown(shown, hyperlinks=False)
            except Exception:
                log.debug("отговорът не се показа като Markdown", exc_info=True)
                content = Text(shown)
            console.print(Panel(content, border_style="cyan", padding=(1, 2)))

    def tool(self, name: str, result: str) -> None:
        console.print(Panel(Text(_terminal_safe(result[:2000])), title=f"🔧 {_terminal_safe(name)}",
                            border_style="green"))

    def asked(self, question: str) -> None:
        console.print(Panel(Text(_terminal_safe(question)), title="❓ Genesis пита",
                            border_style="yellow", padding=(1, 2)))

    def spinning(self, note: str) -> None:
        console.print(Panel(Text(_terminal_safe(note)), title="🔁 Въртене на място",
                            border_style="yellow", padding=(1, 2)))

    # Text, не разметка: съобщение от hook или инструмент с `[` хвърляше
    # MarkupError насред хода (одит 2026-10-08).
    def warn(self, text: str) -> None:
        console.print(Text(f"⚠ {_terminal_safe(text)}", style="yellow"))

    def info(self, text: str) -> None:
        console.print(Text(_terminal_safe(text), style="dim"))


RICH_UI = RichTurnUI()

# /voice on|off (2026-10-15): отговорите на глас — само за сесията; при старта
# от voice.speak_answers в config.yaml (GENESIS_VOICE_SPEAK).
VOICE_ON = False


def _voice_command(text: str) -> tuple[bool, str | None]:
    """/voice [on|off], /listen (/mic, /слушай). (обработено ли е, текст за изпращане).

    Разпознатият текст се връща в главния цикъл като НАПИСАН ред — минава
    през същите проверки (`!`, вградените команди, sandbox-а), а преди това
    операторът го е видял и потвърдил в listen_flow."""
    global VOICE_ON
    head, _, rest = text.strip().partition(" ")
    cmd, arg = head.lower(), rest.strip().lower()
    if cmd not in ("/voice", "/глас", "/listen", "/mic", "/слушай"):
        return False, None
    from genesis_agent import voice

    def say(line: str) -> None:   # Text, не Rich разметка: „[…]“ от Whisper не изчезва
        console.print(Text(line))
    if cmd in ("/voice", "/глас"):
        if arg in ("on", "вкл", "да", "1"):
            ok, why = voice.tts_ready()
            if not ok:
                console.print(Text(f"🔇 {why}", style="yellow"))
                return True, None
            VOICE_ON = True
            say(f"🔊 Гласът е включен ({why}) — казвам кратко крайния отговор. /voice off — изключва.")
        elif arg in ("off", "изкл", "не", "0"):
            VOICE_ON = False
            voice.stop_speaking_quietly()
            say("🔇 Гласът е изключен.")
        elif arg:
            console.print(Text("/voice on | /voice off", style="yellow"))
        else:
            ok, why = voice.tts_ready()
            say(("🔊 включен" if VOICE_ON else "🔇 изключен") + f" — {why}. /listen — кажи съобщението.")
        return True, None
    if not sys.stdin.isatty():
        console.print(Text("/listen иска терминал (клавишите Enter/Esc).", style="yellow"))
        return True, None
    voice.stop_speaking_quietly()   # да не записва собствения си глас
    return True, voice.listen_flow(out=say)


def build_system_prompt() -> tuple[str, str]:
    """Системният промпт на сесията и брифингът за работата (може да е празен).

    Един и същ за терминала и за `genesis serve`: иначе телефонът би
    разговарял с агент без паметта и без реалните пътища на машината.
    """
    SYSTEM_PROMPT = config.get("system_prompt", "CRITICAL: You are Genesis, autonomous AI coding agent.")

    try:
        from genesis_agent.tool_schemas import fit_system_prompt
        SYSTEM_PROMPT = fit_system_prompt(SYSTEM_PROMPT)
    except Exception:
        log.debug("системният промпт не се съкрати", exc_info=True)

    # Реалните пътища на машината — иначе моделът ги отгатва (жив тест: писа в
    # несъществуваща измислена sandbox директория). Виж agent_core.env_facts.
    try:
        from genesis_agent.agent_core import env_facts
        SYSTEM_PROMPT += "\n\n" + env_facts(str(WORKSPACE))
    except Exception:
        log.debug("фактите за средата не влязоха в промпта", exc_info=True)

    # MCP сървърите на оператора (и на проекта, ако е доверен) — пускат се
    # веднъж; инструментите им стигат до модела (виж mcp_client).
    try:
        from genesis_agent import mcp_client
        mcp_client.ensure_started(Path(WORKSPACE))
        mcp_text = mcp_client.prompt_section()
        if mcp_text:
            SYSTEM_PROMPT += "\n\n" + mcp_text
    except Exception:
        log.debug("MCP сървърите не влязоха в промпта", exc_info=True)

    # Собствените под-агенти (.genesis/agents/*.md) — кога да им се възлага.
    try:
        from genesis_agent import agents as _agents
        agents_text = _agents.prompt_section(Path(WORKSPACE))
        if agents_text:
            SYSTEM_PROMPT += "\n\n" + agents_text
    except Exception:
        log.debug("под-агентите не влязоха в промпта", exc_info=True)

    # GENESIS.md / AGENTS.md / CLAUDE.md на проекта — постоянните инструкции на
    # оператора, всяка сесия, преди първата дума (виж project_instructions).
    try:
        from genesis_agent.project_instructions import prompt_section
        instructions = prompt_section(WORKSPACE)
        if instructions:
            SYSTEM_PROMPT += "\n\n" + instructions
    except Exception:
        log.debug("инструкциите на проекта не влязоха в промпта", exc_info=True)

    # ── Брифинг за състоянието на РАБОТАТА (design note, 2026-07-25) ──────────────
    # Досега тук се инжектираха последните 8 епизода — на практика лог от
    # `RUN_CMD echo ...` извиквания, който не носеше никаква информация за
    # какво реално се работи. Сега първо върви workspace паметта (отворени
    # нишки със следващи стъпки, решения, предпочитания) — това, което
    # позволява да продължим оттам, докъдето сме стигнали, без преразказ.
    briefing_text = ""
    try:
        from genesis_agent import workspace_memory as _wm
        briefing_text = _wm.briefing()
        if briefing_text:
            SYSTEM_PROMPT += "\n\n## СЪСТОЯНИЕ НА РАБОТАТА (от предишни сесии)\n" + briefing_text
    except Exception:
        log.debug("брифингът за работата не влезе в промпта", exc_info=True)

    # Епизодичната памет остава като допълнение — полезна е за "какво се обърка
    # последно", но вече НЕ е основният контекст.
    if _memory_context is not None:
        try:
            ctx = _memory_context(n=6)
            if ctx and ctx.strip() and "Няма записани" not in ctx:
                SYSTEM_PROMPT += "\n\n## Скорошна активност (второстепенно)\n" + ctx
        except Exception:
            log.debug("епизодичната памет не влезе в промпта", exc_info=True)
    return SYSTEM_PROMPT, briefing_text


def _turn_tools():
    """Инструментите за модела: вградените + MCP + AGENT (ако има под-агенти);
    в режим план — само тези, които гледат."""
    from genesis_agent import agents, mcp_client, plan_mode
    tools = plan_mode.filter_tools(TERMINAL_TOOL_SCHEMAS) or []
    extra = mcp_client.schemas(read_only_only=plan_mode.active())
    try:
        agent_schema = agents.schema(Path(WORKSPACE))
    except Exception:
        log.debug("схемата на под-агентите не се построи", exc_info=True)
        agent_schema = None
    if agent_schema is not None:
        extra = [*extra, agent_schema]
    if _vision_on():
        # Само когато има кой да види картинката (2026-10-15): иначе схемата е
        # ~250 знака на всяко обръщение за инструмент, който дава само бележка.
        from genesis_agent import vision
        extra = [*extra, vision.TOOL_SCHEMA]
    return [*tools, *extra] if extra else tools


def _vision_on() -> bool:
    """Има ли във веригата (или в избрания модел) кой да види картинка."""
    try:
        from genesis_agent import vision
        return vision.chain_sees((current_provider, current_model_id))
    except Exception:
        log.debug("проверката за зрение се провали", exc_info=True)
        return False


def _attach_viewed(messages: "deque") -> None:
    """Картинките от VIEW_IMAGE в този рунд → едно user съобщение след
    резултатите: при повечето доставчици tool резултатът не носи картинка."""
    from genesis_agent import vision
    pics = vision.take_pending()
    if pics:
        names = ", ".join(vision.image_name(p) for p in pics)
        messages.append(vision.attachment_message(pics, f"VIEW_IMAGE: {names}"))


def context_info() -> dict:
    """За /context: схемите на този ход, прозорецът, последната заявка по
    доставчика и на кого отива следващата — от това зависи копието на
    историята, което Brain праща (brain.sent_history, одит 2026-10-31)."""
    return {"tools": _turn_tools(), "window": DEFAULT_CONTEXT_WINDOW, "last": last_provider_tokens,
            "provider": current_provider, "model": current_model_id}


_STOP_HOOK_ROUNDS = 2

# Само гледащи и независими един от друг: няколко такива в един рунд вървят
# едновременно (както в Claude Code) — четири SEARCH_CODE/READ_FILE/WEB_FETCH
# не чакат един след друг. Всичко друго (запис, команди, ASK_USER, EXPLORE,
# който пипа общото „прочетено“) остава последователно.
_PARALLEL_SAFE = frozenset({"READ_FILE", "GLOB", "SEARCH_CODE", "REPO_MAP", "LIST_DIR",
                            "WEB_SEARCH", "WEB_FETCH"})
_PARALLEL_MAX = 8


def _may_ask(name: str, args: dict) -> bool:
    if name in ("WEB_SEARCH", "WEB_FETCH"):
        return False
    # SEARCH_CODE пита, когато съвпадение е в .env/credentials.json вътре в
    # папката — разбира се чак след търсенето. Два такива наведнъж питаха от
    # две нишки (одит 2026-10-09): при оператор, който може да бъде питан —
    # последователно.
    if name == "SEARCH_CODE":
        from genesis_agent import sandbox
        if sandbox.get_policy().mode == "interactive":
            return True
    from genesis_agent import sandbox
    raw = str(args.get("path") or "") or ("." if name in ("LIST_DIR", "REPO_MAP", "GLOB",
                                                          "SEARCH_CODE") else "")
    if not raw:
        return True
    try:
        target = genesis_skills._resolve_noted(raw, redirect=False)[0].resolve()
        workspace = Path(genesis_skills._WORKSPACE).resolve()
    except (OSError, ValueError):
        return True
    inside = target == workspace or workspace in target.parents
    return not inside or bool(sandbox.sensitive_path_reason(target))


def _parallel_reads(tool_calls: list[dict], done: dict[int, str] | None = None) -> dict[int, str]:
    """Results by index when the whole batch is safe to run at once; else {}.

    `done` се пълни, докато резултатите идват — при Ctrl-C държи готовите."""
    calls = []
    for tc in tool_calls:
        fn = tc.get("function", {}) or {}
        try:
            args = load_tool_arguments(fn.get("arguments"))
        except (json.JSONDecodeError, TypeError, ValueError):
            return {}
        calls.append((fn.get("name", ""), args))
    if len(calls) < 2 or any(name not in _PARALLEL_SAFE for name, _ in calls):
        return {}
    # Четене, което може да поиска „да“ от оператора (ключ, файл извън папката),
    # върви последователно: input() в нишка не получава Ctrl-C и чатът увисваше,
    # а после свършваше (одит 2026-10-09).
    if any(_may_ask(name, args) for name, args in calls):
        return {}
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
    results: dict[int, str] = {} if done is None else done
    # Без `with` (одит 2026-10-22): изходът от него чака всички нишки, тоест
    # Ctrl-C не правеше нищо до края на най-бавното четене (измерено: 6.1 s при
    # Ctrl-C на 0.5 s), а готовите резултати ставаха „не е изпълнено“.
    pool = ThreadPoolExecutor(max_workers=min(_PARALLEL_MAX, len(calls)))
    futures = {pool.submit(genesis_skills.dispatch_tool_call, name, args): i
               for i, (name, args) in enumerate(calls)}
    try:
        pending = set(futures)
        while pending:
            # С таймаут, не as_completed (ревю 2026-10-22): на Windows (до 3.14)
            # чакане без таймаут не се буди от Ctrl-C — сигналът стигаше чак със
            # следващото готово четене. Измерено с _thread.interrupt_main (сигнал,
            # който не буди чакането): as_completed — 3.3 s, wait(0.2) — 0.4 s.
            finished, pending = wait(pending, timeout=0.2, return_when=FIRST_COMPLETED)
            for fut in finished:
                results[futures[fut]] = fut.result()
    except KeyboardInterrupt:
        for fut, i in futures.items():
            if fut.done() and not fut.cancelled() and fut.exception() is None:
                results[i] = fut.result()
        # Четенията не пишат нищо — недовършените довършват на заден план.
        pool.shutdown(wait=False, cancel_futures=True)
        raise
    pool.shutdown()
    return dict(sorted(results.items()))


# Съобщението спряно ли е от hook UserPromptSubmit (тогава чакащият изход от
# `!команди` не е стигнал до модела и не се изхвърля).
LAST_TURN_BLOCKED = False


def run_turn(messages: "deque", user_input: str, ui: "TurnUI",
             images: list[dict] | None = None) -> "deque":
    """Една реплика на оператора: модел → инструменти → … → отговор.

    Общо за терминала и за `genesis serve` (телефона): двата различават само
    КАК се показва (`ui`), не какво се случва — същият tool цикъл, същата
    проверка на твърденията, същият пазач срещу въртене на място. Връща
    историята, която може да е НОВ deque след компресия.

    Около хода (както в Claude Code): hooks на оператора (UserPromptSubmit
    преди, Stop след — код 2 връща хода на модела), режим план, и снимка на
    файловете, които ходът променя, за /undo.
    """
    from genesis_agent import edit_history, hooks, plan_mode, vision
    hooks.notify = ui.warn
    extra = ""
    try:
        before = hooks.fire("UserPromptSubmit", {"prompt": user_input})
    except Exception:
        log.debug("куката UserPromptSubmit се провали", exc_info=True)
        before = hooks.Outcome()
    global LAST_TURN_BLOCKED
    LAST_TURN_BLOCKED = before.blocked
    if before.blocked:
        ui.warn(f"⛔ hook на оператора спря съобщението: {before.message or '(без обяснение)'}")
        return messages
    if before.context:
        extra += f"\n\n[контекст от hook на оператора]\n{before.context}"
    if plan_mode.active():
        extra += "\n\n" + plan_mode.PROMPT_NOTE
    edit_history.begin_turn(user_input)
    # Тук, не в _run_turn_once: продължението от hook Stop е същият ход и
    # не получава нови 8 картинки (2026-10-15).
    vision.begin_turn()
    watched = _WatchedUI(ui)
    genesis_skills._set_cancel(watched.cancelled)
    # Текстът, докато пристига — само за UI, който го показва (`delta`);
    # терминалът го няма и заявките му остават непоточни (2026-11-23).
    # Вложен ход (под-агент в същата нишка) връща приемника на външния.
    outer_sink = getattr(_TURN_STREAM, "sink", None)
    outer_end = getattr(_TURN_STREAM, "end", None)
    _TURN_STREAM.sink = getattr(ui, "delta", None)
    _TURN_STREAM.end = getattr(ui, "delta_end", None)
    _TURN_STREAM.cut = False
    try:
        messages = _run_turn_once(messages, user_input, watched, extra, images=images)
        for _ in range(_STOP_HOOK_ROUNDS):
            if watched.stopped_for:
                break
            last = next((str(m.get("content") or "") for m in reversed(messages)
                         if m.get("role") == "assistant"), "")
            try:
                stop = hooks.fire("Stop", {"last_assistant_message": last[:4000]})
            except KeyboardInterrupt:
                # Ctrl-C в бавен hook Stop (`pytest -q`, до 60 s) спира само
                # hook-а (одит 2026-10-22). Измерено: KeyboardInterrupt излизаше
                # от run_turn, main() пазеше СТАРАТА история и следващият ход не
                # знаеше за записания notes.txt. Свършеният ход вече е в messages.
                watched.stopped_for = "cancel"
                ui.warn("⏹ hook Stop е прекъснат (Ctrl-C) — ходът остава в историята.")
                break
            except Exception:
                log.debug("куката Stop се провали", exc_info=True)
                break
            if not stop.blocked:
                break
            ui.warn("↻ hook Stop на оператора върна хода на модела")
            messages = _run_turn_once(
                messages, f"[hook Stop на оператора — довърши, преди да спреш]\n{stop.message}", watched, "")
    finally:
        _TURN_STREAM.sink, _TURN_STREAM.end = outer_sink, outer_end
        genesis_skills._set_cancel(None)
        edit_history.end_turn()
    return messages


def _run_turn_once(messages: "deque", user_input: str, ui: "TurnUI", extra: str = "",
                   images: list[dict] | None = None) -> "deque":
    from genesis_agent import vision
    vision.take_pending()   # VIEW_IMAGE от прекъснат ход не отива в този
    content = user_input
    try:
        from genesis_agent.skill_loader import domain_context
        knowledge = domain_context(user_input)
    except Exception:
        log.debug("знанието за домейна не се зареди", exc_info=True)
        knowledge = ""
    if knowledge:
        head = knowledge.splitlines()[0]
        # Веднъж на разговор: всяко продължение („смени цвета на сайта“) пак
        # съвпада със същото ръководство и историята растеше с ~16K знака на
        # ход — 4 копия след 4 реплики (одит 2026-10-07).
        if any(head in vision.text_of(m.get("content")) for m in messages
               if m.get("role") == "user"):
            knowledge = ""
    if knowledge:
        content = f"{user_input}\n\n{knowledge}"
        names = [line.split(": ", 1)[-1] for line in knowledge.splitlines()
                 if line.startswith("## Проверено ")]   # знание + ръководство (2026-10-12)
        ui.info(f"📚 проверено знание: {', '.join(names) or head.split(': ', 1)[-1]}")
    # Наръчникът на оператора (2026-11-17): кое къде стои и как се прави при
    # него. Всяка бележка — веднъж на разговор, както знанието отгоре.
    try:
        from genesis_agent.handbook import fresh_notes
        notes, note_names = fresh_notes(
            user_input, [vision.text_of(m.get("content")) for m in messages if m.get("role") == "user"])
    except Exception:
        log.debug("наръчникът не се зареди", exc_info=True)
        notes, note_names = "", []
    if notes:
        content = f"{content}\n\n{notes}"
        ui.info(f"📒 от наръчника: {', '.join(note_names)}")
    content += extra
    _facts, _fact_asked = "", False
    if genesis_skills and os.environ.get("GENESIS_LOCAL_ONLY") == "1":
        # „Първо прочети c.csv“ и „не чети редовете“ в едно съобщение си противоречат.
        _facts = "" if any(k.hint() and not k.partly() for k in (c(user_input, Path(genesis_skills._WORKSPACE)) for c in _KNOWN_CHECKS)) \
            else claim_check.local_hint(user_input, Path(genesis_skills._WORKSPACE))
        content += _facts
    # Без таван до края на хода: deque(maxlen) изхвърляше посред задачата
    # системния промпт и самата заявка (виж agent_core.bounded_history).
    limit = getattr(messages, "maxlen", None)
    messages = deque(messages)
    _commit = _CommitCheck(user_input, Path(genesis_skills._WORKSPACE) if genesis_skills else Path.cwd())
    _rename = _RenameCheck(user_input, Path(genesis_skills._WORKSPACE) if genesis_skills else Path.cwd())
    if genesis_skills:
        genesis_skills.REMOVAL_ASKED = claim_check.asks_removal(user_input)
        genesis_skills.ASKED_ABOUT = user_input or ""
        genesis_skills.CHANGED_NOW.clear()
    _known_files = [k(user_input, Path(genesis_skills._WORKSPACE) if genesis_skills else Path.cwd()) for k in _KNOWN_CHECKS]
    _lists = [*(c(user_input, Path(genesis_skills._WORKSPACE) if genesis_skills else Path.cwd()) for c in (*_LIST_CHECKS, _ReportCheck)), *_known_files]
    # Две проверки за един файл си пречеха: общата пращаше записа първа, без „видян“, и той се отказваше
    # (жив qwen3:4b, 2027-01-02, „махни повтарящите се редове“: 153 s вместо 25).
    _sure = {k.name for k in _known_files if k.hint() and not k.partly()}
    _lists = [c for c in _lists if c in _known_files or c.name not in _sure]
    _read_once = False
    _unchanged = _UnchangedCheck(user_input, Path(genesis_skills._WORKSPACE) if genesis_skills else Path.cwd())
    if os.environ.get("GENESIS_LOCAL_ONLY") == "1":
        content += _commit.hint() + _rename.hint() + "".join(c.hint() for c in _lists)
    # С картинки — части (vision.user_message); без тях — низ, както винаги.
    operator_msg = vision.user_message(content, images or [])
    messages.append(operator_msg)
    # /rewind намира ходовете след точката по самото съобщение (2026-10-15).
    from genesis_agent import edit_history, plan_mode
    edit_history.mark(operator_msg)
    _remember("user", user_input)

    # Итеративен tool цикъл (design note, 2026-07-25): преди спираше след 1
    # рунд инструменти + 1 "финален" отговор, чиито евентуални НОВИ
    # тул-тагове никога не се изпълняваха — за реална многостъпкова
    # задача (свали → разархивирай tar.gz → инсталирай → symlink)
    # Genesis можеше да свърши само ПЪРВАТА стъпка, после само ОПИСВАШЕ
    # останалите вместо да ги изпълни (точно репортнатият проблем с
    # многостъпкова инсталация). Сега цикълът продължава рунд по рунд,
    # докато Genesis сам спре да вика тулове или се удари в тавана.
    round_i = 0
    _malformed_tag_retries = 0
    _claim_retries = 0
    _promise_retries = 0
    _sums_told = False
    # Какво РЕАЛНО е изпълнено в тази реплика. Терминалът е фронтендът
    # по подразбиране (`genesis`), а до момента беше ЕДИНСТВЕНИЯТ без
    # никаква проверка срещу симулирана работа: claim_check влезе само
    # в agent_core (GUI/Jarvis), а тукашният tool цикъл е отделен код.
    _executed: list[tuple[str, str]] = []
    # Уеб страниците, писани в хода, се отварят в браузър, когато моделът каже
    # „готово“ (genesis_agent.page_check, план Г.11).
    # Модел, който вижда картинки → и снимките на страницата (2026-10-15).
    _page_check = _PageCheck(shots=_vision_on())
    # .py, записан и непуснат след последната промяна (genesis_agent.code_check).
    # Със заявката: буквалните думи от нея („ред ОБЩО“) се сверяват с кода.
    _run_check = _RunCheck(user_input, genesis_skills._WORKSPACE if genesis_skills else None,
                           brief=os.environ.get("GENESIS_LOCAL_ONLY") == "1")
    # Разминаване в изхода на собствената проверка (code_check, 2026-11-05).
    _mismatch = _MismatchCheck()
    _crash = _CrashCheck(user_input)
    _silent = _SilentCheck(user_input, Path(genesis_skills._WORKSPACE) if genesis_skills else Path.cwd())
    _trial = _TrialDataCheck(user_input, Path(genesis_skills._WORKSPACE) if genesis_skills else Path.cwd())
    _option_check = _OptionCheck(user_input)
    # Отказана редакция, която никой не е повторил (claim_check, 2026-12-28).
    _refused = claim_check.RefusedEdits()
    # Редове, изчезнали при редакция, без някой да ги е искал (2027-01-01).
    _lost = claim_check.LostLines(user_input)
    _move_told = False      # готовата редакция е дадена още след неуспешната
    _move_asked = False     # веднъж: преместената функция е и на старото място
    _file_asked = False     # веднъж: поисканият файл го няма (claim_check.wanted_file)
    # Тест отпреди хода, отслабен в него (code_check, 2026-11-05).
    _test_edit = _TestEditCheck(user_input, Path(genesis_skills._WORKSPACE).resolve())
    # Приемни тестове само от заявката (genesis_agent.acceptance): с безплатен
    # модел — включени, с Claude/платен — не; GENESIS_ACCEPTANCE=1/0 решава изрично.
    _accept = _AcceptanceCheck(user_input, Path(genesis_skills._WORKSPACE), rules=knowledge,
                               # Не и с локален модел: qwen3:4b измисля входове, каквито заявката няма,
                               # 30–140 s на ход (2027-01-01: 1 от 1 тест грешен, другите пъти SKIP).
                               on=_acceptance_enabled(_free_turn() and os.environ.get("GENESIS_LOCAL_ONLY") != "1"))
    # Въртене на място: същият извик, същият резултат, пореден път.
    # Таванът го ограничава по цена, но не го разпознава — виж
    # genesis_agent.repeat_guard.
    _guard = _RepeatGuard()
    _spinning = ""
    # Ctrl-C или грешка посред хода: свършеното (записани файлове, резултати)
    # остава в историята и се запазва; Ctrl-C спира хода, не чата. Дотогава
    # ходът изчезваше целия — файловете променени, а моделът не знаеше (одит 2026-10-09).
    _failure: Exception | None = None
    # Готовите резултати на текстовите тагове, докато parse_and_execute_tools
    # още върви (None извън него) — за Ctrl-C посред рунда (2026-10-22).
    _text_done: list[str] | None = None
    try:
        # Цялата заявка е файл, който Genesis вече е сметнал: моделът само повтаряше с две изречения какво
        # е станало (GENESIS_DIRECT=0 го връща) — 12–40 s на ход и измислени подробности („хост 0.0.0.0“, жив qwen3:4b, 2027-01-02).
        _sure_files = [k for k in _known_files if k.sure()] if os.environ.get("GENESIS_LOCAL_ONLY") == "1" and os.environ.get("GENESIS_DIRECT") != "0" and not images and not plan_mode.active() else []
        _direct = _sure_files[0] if len(_sure_files) == 1 and not _commit.hint() and not _rename.hint() \
            and _nothing_else_asked(user_input, [*_sure_files[0]._sources, *_sure_files[0].name.split(", ")]) else None
        if _direct is not None and (_shown := _direct.shown("")):
            ui.info(f"Заявката е ясна — записвам {_direct.name} направо, без да питам модела.")
            response, tool_calls = _shown, None
        elif os.environ.get("GENESIS_LOCAL_ONLY") == "1" and os.environ.get("GENESIS_DIRECT") != "0" and not images and not _commit.hint() and (_answer := whole_answer(_facts, user_input, Path(genesis_skills._WORKSPACE))):
            ui.info("Отговорът е сметнат от файла, без модела.")
            response, tool_calls, _direct = _answer, None, None
        elif os.environ.get("GENESIS_LOCAL_ONLY") == "1" and os.environ.get("GENESIS_DIRECT") != "0" and not images \
                and (_opened := _first_read(user_input, _facts, Path(genesis_skills._WORKSPACE))):
            response, tool_calls, _direct = _opened, None, None
        else:
            _direct = None
            with ui.thinking("Genesis мисли...", "dots2"):
                response, tool_calls = ask_genesis(messages, tools=_turn_tools())
        from genesis_agent import local_context
        _ctx_note = local_context.take_note()
        if _ctx_note:
            ui.info(_ctx_note)

        while True:
            if not tool_calls and str(response or "").lstrip().startswith("[Грешка"):
                # Грешка на веригата не е отговор на модела (bug fix, 2026-10-11).
                # Измерено: след „[Грешка: цялата верига е изчерпана…]“ code_check
                # пращаше подкана (още едно обръщение към изчерпаната верига), а
                # грешката влизаше в историята като реплика на модела. Сега —
                # само към оператора, без подкани, ходът спира тук.
                ui.warn(response)
                ui.stopped("error")
                break
            # Native извикване: текстът си е само текст.
            ui.assistant(response if tool_calls else genesis_skills.spoken_text(response))
            assistant_msg = {"role": "assistant", "content": response}
            if tool_calls:
                _unique_call_ids(tool_calls, round_i)
                assistant_msg["tool_calls"] = tool_calls
            if not tool_calls and os.environ.get("GENESIS_LOCAL_ONLY") == "1":
                for _known in _known_files:
                    assistant_msg["content"] = _known.short(assistant_msg["content"])
            messages.append(assistant_msg)
            _remember("assistant", response if response.strip() else
                      f"[повикани {len(tool_calls or [])} tool(-а)]")
            if ui.cancelled():
                # Преди следващия инструмент, не по средата му. Недовършените
                # tool_calls остават без резултат — затова се махат, иначе
                # следващото обръщение към модела е невалидна история.
                if tool_calls:
                    assistant_msg.pop("tool_calls", None)
                ui.warn("Спряно от оператора.")
                break

            if tool_calls:
                # Native tool-calling (design note, 2026-07-25): моделът поддържа
                # структуриран function-calling — извикваме СЪЩИТЕ backend-и
                # като regex-tag режима (genesis_skills.dispatch_tool_call),
                # но без риск от грешно написан таг/синтаксис.
                asked = ""
                _repeat_note = ""
                _prefetched: dict[int, str] = {}
                try:
                    _parallel_reads(tool_calls, _prefetched)
                except KeyboardInterrupt:
                    # Готовите четения влизат в историята с истинския си резултат;
                    # останалите ги допълва _close_open_tool_calls (2026-10-22).
                    for _i, _tc in enumerate(tool_calls):
                        if _i in _prefetched:
                            _n = (_tc.get("function") or {}).get("name", "")
                            ui.tool(_n, _prefetched[_i])
                            messages.append({"role": "tool", "tool_call_id": _tc.get("id", ""),
                                             "name": _n,
                                             "content": clip_for_context(_prefetched[_i])})
                    raise
                for _tc_i, tc in enumerate(tool_calls):
                    fn = tc.get("function", {}) or {}
                    name = fn.get("name", "")
                    raw_args = fn.get("arguments")
                    try:
                        args = load_tool_arguments(raw_args)
                        call_args: Any = args
                    except (json.JSONDecodeError, TypeError, ValueError):
                        # Счупен JSON не пуска инструмента с {} (TODO_WRITE триеше
                        # списъка, WRITE_FILE казваше „няма име на файл“): моделът
                        # получава „Невалидни аргументи“ и пише пак (одит 2026-10-09).
                        args = {}
                        call_args = raw_args if isinstance(raw_args, str) else json.dumps(raw_args)
                    if asked:
                        # След ASK_USER нищо от същия рунд не тръгва, преди
                        # операторът да отговори (bug fix, 2026-10-11). Измерено:
                        # [ASK_USER „Да сменя ли цената на 0?“, EDIT_FILE] сменяше
                        # цената, докато въпросът още висеше. Резултат-заместител
                        # пази двойката извикване/резултат цяла.
                        _held = f"[{name}] не е изпълнено — чака отговора на оператора."
                        ui.tool(name, _held)
                        messages.append({"role": "tool", "tool_call_id": tc.get("id", ""),
                                         "name": name, "content": _held})
                        continue
                    if _tc_i not in _prefetched:
                        # Телефонът/прозорецът виждат какво върви (проба 2026-10-12:
                        # `sleep 60` минаваше като „Genesis мисли...“).
                        ui.tool_start(name, _tool_detail(args))
                    result = (_prefetched[_tc_i] if _tc_i in _prefetched
                              else genesis_skills.dispatch_tool_call(name, call_args))
                    _page_check.observe(result)
                    _run_check.observe(result)
                    _mismatch.observe(result)
                    _crash.observe(result)
                    _silent.observe(result)
                    _trial.observe(result)
                    _option_check.observe(result)
                    _refused.observe(result)
                    _lost.observe(result)
                    _unchanged.observe(result)
                    _accept.observe(result)
                    _entry = claim_check.counts_as_executed(
                        name, " ".join(str(v) for v in args.values()), result)
                    if _entry:
                        _executed.append(_entry)
                    # Въпросът го показва ui.asked (одит 2026-10-22): тук панелът
                    # „🔧 ASK_USER“ показваше същия въпрос втори път, с вътрешния
                    # маркер __GENESIS_ASK_USER__ отпред.
                    if not (name == "ASK_USER" and genesis_skills.ASK_USER_MARKER in result):
                        ui.tool(name, result)
                    messages.append({"role": "tool", "tool_call_id": tc.get("id", ""),
                                      "name": name,
                                      "content": clip_for_context(result)})
                    _v = _guard.observe(name, args, result)
                    if _v.stop:
                        _spinning = _v.note
                    elif _v.note:
                        _repeat_note = _v.note
                    # Само резултат от ASK_USER е въпрос (bug fix, 2026-10-11).
                    # Измерено: READ_FILE на файл, в който стои маркерът (Genesis
                    # върху собственото си repo), задържаше EDIT_FILE от същия
                    # рунд и ходът свършваше с прочетеното като „въпрос“.
                    if name == "ASK_USER" and genesis_skills.ASK_USER_MARKER in result:
                        asked = result
                if asked:
                    # ASK_USER (design note, 2026-07-27): агентът е попитал → цикълът
                    # СПИРА и чака реален отговор. Без това инструментът е
                    # безсмислен — моделът би задал въпроса и веднага сам би
                    # продължил да гадае, точно поведението, което спираме.
                    q = asked.replace(genesis_skills.ASK_USER_MARKER, "").strip()
                    ui.asked(q)
                    break
                if _spinning:
                    # Нищо ново не може да дойде от още рундове — спираме
                    # СЕГА и казваме защо, вместо да догорим до тавана.
                    ui.spinning(_spinning)
                    break
                if ui.cancelled():
                    # Стоп по време на инструмент (2026-10-15): моделът се питаше
                    # още веднъж и чак отговорът му спираше хода — с истински
                    # модел секунди и платено обръщение след Стоп. Резултатите
                    # вече са в историята, двойките извикване/резултат са цели.
                    ui.warn("Спряно от оператора.")
                    break
                if _repeat_note:
                    messages.append({"role": "system", "content": _repeat_note})
                _attach_viewed(messages)
                round_i += 1
                if round_i >= _TOOL_ROUND_CAP:
                    ui.warn(f"Достигнат таван от {_TOOL_ROUND_CAP} инструмент-рунда "
                            "за това съобщение — спирам тук, продължи с ново съобщение.")
                    break
                with ui.thinking("Анализирам...", "aesthetic"):
                    response, tool_calls = ask_genesis(messages, tools=_turn_tools())
                continue

            # Стар text-tag режим — моделът не поддържа native tool-calling
            # (или просто избра да не вика нищо тази реплика).
            # Таговете тръгват наведнъж: телефонът/прозорецът виждат поне първия.
            _first = genesis_skills.first_tool_tag(response or "")
            if _first:
                ui.tool_start(_first[0], _tool_detail({"command": _first[1]}))
            _text_done = []
            tool_results = parse_and_execute_tools(response, _text_done)
            _text_done = None
            _executed.extend(claim_check.executed_from_text_results(tool_results))
            for _r in tool_results:
                # Резултатът — към оператора, както при native пътя (e2e
                # 2026-10-11). Измерено: с модел на текстови тагове (локалният
                # резервен слой) телефонът не виждаше нито един резултат, а
                # `genesis -p --json` даваше "tools": [] след EDIT_FILE и RUN_CMD.
                _tag = re.match(r"\[([A-Z_]+)[:\]]", _r or "")
                if not (_r or "").startswith(genesis_skills.ASK_USER_MARKER):   # → ui.asked
                    ui.tool(_tag.group(1) if _tag else "инструмент", _r)
                _page_check.observe(_r)
                _run_check.observe(_r)
                _mismatch.observe(_r)
                _crash.observe(_r)
                _silent.observe(_r)
                _trial.observe(_r)
                _option_check.observe(_r)
                _refused.observe(_r)
                _lost.observe(_r)
                _unchanged.observe(_r)
                _accept.observe(_r)
            if not _move_told and any((_r or "").startswith("[EDIT_FILE: ") for _r in tool_results):
                # Веднага след редакцията на стария файл: накрая на хода моделът вече
                # беше изгорил три рунда в същата погрешна редакция (200–240 s).
                _left, _move_note = claim_check.left_behind(user_input, Path(genesis_skills._WORKSPACE))
                _old_file = _left.rsplit(" ", 1)[-1]
                if _left and any(_old_file in (_r or "").split("\n", 1)[0] for _r in tool_results):
                    _move_told = True
                    tool_results[-1] += "\n\n" + _move_note
            if not tool_results:
                # Празно ≠ непременно "приключи" — може да е объркан tool tag
                # (виж agent_core.run_tool_loop, същият фикс, design note
                # 2026-08-11: "Fix local model narrating tool use without
                # ever executing" беше закърпен само тук частично, не в корена).
                if (_malformed_tag_retries < 2
                        and genesis_skills.looks_like_attempted_tool_tag(response)):
                    _malformed_tag_retries += 1
                    # Отрязаният WRITE_FILE получава „раздели записа“, не „грешен
                    # синтаксис“ (одит 2026-10-22) — текстът е общ с agent_core.
                    messages.append({"role": "system",
                                     "content": genesis_skills.malformed_tag_note(response)})
                    with ui.thinking("Анализирам...", "aesthetic"):
                        response, tool_calls = ask_genesis(messages, tools=_turn_tools())
                    continue
                if _page_check.due():
                    with ui.thinking("Проверявам страницата в браузър…", "dots2"):
                        _page_note, _page_line = _page_check.check()
                    if _page_line:
                        ui.tool("проверка в браузър", _page_line)
                    if _page_check.passed:
                        _executed.append(("BROWSE", "page_check"))
                    if _page_note:
                        messages.append({"role": "system", "content": _page_note})
                        if _page_check.images:
                            messages.append(vision.attachment_message(
                                _page_check.images, "снимки на страницата от проверката в браузър"))
                        with ui.thinking("Оправям според браузъра…", "aesthetic"):
                            response, tool_calls = ask_genesis(messages, tools=_turn_tools())
                        continue
                # В режим план планът от бъдещи стъпки („Ще създам…“) Е отговорът
                # (bug fix, 2026-10-11): подканата за „неизпълнено обещание“ караше
                # модела да изпълнява плана, записът се отказваше и `genesis -p
                # --plan` печаташе отказа вместо плана. Кодът и приемните тестове
                # нямат какво да проверят — нищо не е записано.
                _planning = plan_mode.active()
                if not _planning and _test_edit.due(edit_history.turn_originals()):
                    ui.warn("Смени тест, който го имаше преди хода — питам го защо, вместо да поправи кода.")
                    messages.append({"role": "system", "content": _test_edit.note()})
                    with ui.thinking("Сверявам теста…", "aesthetic"):
                        response, tool_calls = ask_genesis(messages, tools=_turn_tools())
                    continue
                if not _planning and (_shown := _run_check.shown()):
                    ui.warn("Сравнявам новата функция със старата.")
                    response = _shown
                    continue
                # Преди „пробвай кода“: пускаше файл, за който вече се знаеше какво не е наред, и 200 s
                # гадаеше защо командата показва само упътването (жив qwen3:4b, 2027-01-02, 2 от 2).
                _list = next((c for c in _lists if c.due() and not c.waits(response)), None) if not _planning else None
                if _list is not None and os.environ.get("GENESIS_LOCAL_ONLY") == "1" and (_shown := _list.shown(response)):
                    ui.warn(f"{_list.name} още не е какъвто се иска — записвам готовия.")
                    response = _shown
                    continue
                if _run_check.due() and not _planning:
                    ui.warn("Написа код — казвам му да го пробва и извън примерите.")
                    messages.append({"role": "system", "content": _run_check.note()})
                    with ui.thinking("Пробвам кода…", "aesthetic"):
                        response, tool_calls = ask_genesis(messages, tools=_turn_tools())
                    continue
                if _option_check.due() and not _planning:
                    ui.warn("Новата опция не работи — казвам му да я поправи.")
                    messages.append({"role": "system", "content": _option_check.note()})
                    with ui.thinking("Поправям опцията…", "aesthetic"):
                        response, tool_calls = ask_genesis(messages, tools=_turn_tools())
                    continue
                if _crash.due() and not _planning:
                    ui.warn("Смененият код гърми — казвам му да го поправи.")
                    messages.append({"role": "system", "content": _crash.note()})
                    with ui.thinking("Поправям грешката…", "aesthetic"):
                        response, tool_calls = ask_genesis(messages, tools=_turn_tools())
                    continue
                if _silent.due() and not _planning:
                    ui.warn("Програмата не отпечата нищо — казвам му да я поправи.")
                    messages.append({"role": "system", "content": _silent.note()})
                    with ui.thinking("Търся защо мълчи…", "aesthetic"):
                        response, tool_calls = ask_genesis(messages, tools=_turn_tools())
                    continue
                _list = next((c for c in _lists if c.due() and not c.waits(response)), None) if not _planning else None
                if _list is not None:
                    ui.warn("Файлът не е какъвто се иска — казвам му какво липсва.")
                    messages.append({"role": "system", "content": _list.note()})
                    with ui.thinking("Довършвам файла…", "aesthetic"):
                        response, tool_calls = ask_genesis(messages, tools=_turn_tools())
                    continue
                if not _planning and (_shown := _unchanged.shown(response)):
                    ui.warn(f"Показа промяната в {_unchanged.name}, без да я запише — записвам я.")
                    response = _shown
                    continue
                if not _planning and _unchanged.due(response, asked=_claim_retries > 0):
                    ui.warn(f"{_unchanged.name} е същият — казвам му да направи промяната.")
                    _claim_retries += 1         # едно питане стига: това е по-конкретното
                    messages.append({"role": "system", "content": _unchanged.note()})
                    with ui.thinking("Правя промяната…", "aesthetic"):
                        response, tool_calls = ask_genesis(messages, tools=_turn_tools())
                    continue
                if not _planning and _rename.due():
                    ui.warn(f"Старото име {_rename.old} още стои — казвам му да го смени и там.")
                    messages.append({"role": "system", "content": _rename.note()})
                    with ui.thinking("Довършвам преименуването…", "aesthetic"):
                        response, tool_calls = ask_genesis(messages, tools=_turn_tools())
                    continue
                if _mismatch.due(response) and not _planning:
                    ui.warn("Собствената му проверка печата разминаване — казвам му да го сравни с условието.")
                    messages.append({"role": "system", "content": _mismatch.note()})
                    with ui.thinking("Сверявам разминаването…", "aesthetic"):
                        response, tool_calls = ask_genesis(messages, tools=_turn_tools())
                    continue
                if _accept.due() and not _planning:
                    with ui.thinking("Приемни тестове само от заявката…", "dots2"):
                        _acc_note, _acc_line = _accept.check()
                    if _acc_line:
                        ui.tool("приемни тестове", _acc_line)
                    if _acc_note:
                        messages.append({"role": "system", "content": _acc_note})
                        with ui.thinking("Сверявам със заявката…", "aesthetic"):
                            response, tool_calls = ask_genesis(messages, tools=_turn_tools())
                        continue
                if not _planning and _refused.due(response):
                    ui.warn("Последната промяна беше отказана — напомням му.")
                    messages.append({"role": "system", "content": _refused.note()})
                    with ui.thinking("Довършвам промяната…", "aesthetic"):
                        response, tool_calls = ask_genesis(messages, tools=_turn_tools())
                    continue
                _promise = "" if _planning else claim_check.unfinished_promise(response)
                if _promise and _promise_retries < 1:
                    _promise_retries += 1
                    ui.warn("Обещава работа и спира — казвам му да я направи.")
                    messages.append({"role": "system", "content": claim_check.promise_nudge(_promise)})
                    with ui.thinking("Продължавам…", "aesthetic"):
                        response, tool_calls = ask_genesis(messages, tools=_turn_tools())
                    continue
                # И твърденията — в режим план нищо не може да е записано, тоест
                # „създадох план“ описва самия план (2026-10-11): подканата искаше
                # WRITE_FILE/RUN_CMD (отказани там) и `genesis -p --plan` печаташе
                # втория отговор вместо плана.
                _unsupported = ([] if _planning
                                else claim_check.unsupported_claims(
                                    response, _executed, Path(genesis_skills._WORKSPACE)))
                if _unsupported and _claim_retries < 1:
                    _claim_retries += 1
                    ui.warn("Твърди свършена работа, която никой "
                            "изпълнен инструмент не доказва — питам пак.")
                    messages.append({"role": "system",
                                      "content": claim_check.nudge_text(_unsupported, node_command(
                                          edit_history.turn_originals(), Path(genesis_skills._WORKSPACE)))})
                    with ui.thinking("Проверявам…", "aesthetic"):
                        response, tool_calls = ask_genesis(messages, tools=_turn_tools())
                    continue
                _sums = math_check.wrong_sums(response)
                if _sums and not _sums_told:
                    _sums_told = True
                    ui.warn("Сметката в отговора не излиза — казвам му вярната.")
                    messages.append({"role": "system", "content": math_check.note(_sums)})
                    with ui.thinking("Смятам наново…", "aesthetic"):
                        response, tool_calls = ask_genesis(messages, tools=_turn_tools())
                    continue
                if _sums:
                    ui.warn(f"{math_check.WARNING}: {'; '.join(_sums)}.")
                # След подканите за обещание и твърдение: те назовават същото по-точно.
                _wanted = "" if _planning else claim_check.wanted_file(
                    user_input, response, Path(genesis_skills._WORKSPACE))
                if _wanted and not (_file_asked or _promise_retries or _claim_retries):
                    _file_asked = True
                    ui.warn(f"Поисканият {_wanted} го няма — казвам му да го запише.")
                    messages.append({"role": "system", "content": claim_check.wanted_file_nudge(_wanted)})
                    with ui.thinking("Записвам файла…", "aesthetic"):
                        response, tool_calls = ask_genesis(messages, tools=_turn_tools())
                    continue
                _left, _move_note = ("", "") if _planning else claim_check.left_behind(
                    user_input, Path(genesis_skills._WORKSPACE))
                if _left and not _move_asked:
                    _move_asked = True
                    ui.warn(f"{_left} — казвам му да я махне оттам.")
                    messages.append({"role": "system", "content": _move_note})
                    with ui.thinking("Довършвам преместването…", "aesthetic"):
                        response, tool_calls = ask_genesis(messages, tools=_turn_tools())
                    continue
                if _left:
                    ui.warn(f"{claim_check.MOVE_WARNING}: {_left}.")
                if not _planning and _commit.due(response):
                    ui.warn("Поисканият комит го няма — казвам му да го направи.")
                    messages.append({"role": "system", "content": _commit.note()})
                    with ui.thinking("Правя комита…", "aesthetic"):
                        response, tool_calls = ask_genesis(messages, tools=_turn_tools())
                    continue
                if _facts and not _fact_asked and (_fact := missing_numbers(_facts, response)):
                    # Едно кратко питане (7 s) вместо грешен отговор: „сумата по месеци е 26“ (2027-01-02).
                    _fact_asked = True
                    ui.warn("В отговора липсват сметнатите числа — питам го пак.")
                    messages.append({"role": "system", "content": f"[Система]: В отговора липсват сметнатите числа. {_fact} Отговори с всички тях, без да смяташ."})
                    with ui.thinking("Довършвам отговора…", "aesthetic"):
                        response, tool_calls = ask_genesis(messages, tools=_turn_tools())
                    continue
                for _line in () if _planning else (_crash.still(), _silent.still(), _rename.warning(), _unchanged.warning(response),
                                                     *(c.warning() for c in _lists), _trial.still()):
                    if _line:
                        ui.warn(_line)
                if _facts and (_fact := missing_numbers(_facts, response)):
                    ui.warn(f"{_FACT_WARNING}: {_fact}")
                if not _planning and _commit.missing(response):
                    ui.warn(f"{_COMMIT_WARNING}: промените още не са записани в git.")
                _red_rc = claim_check.green_claim_after_red(_unsupported, _executed)
                if _red_rc:
                    ui.warn(f"{claim_check.RED_TESTS_WARNING} (rc={_red_rc}).")
                _crash_rc = claim_check.works_claim_after_red(_unsupported, _executed)
                if _crash_rc:
                    ui.warn(f"{claim_check.RED_RUN_WARNING} (rc={_crash_rc}).")
                _phantom = claim_check.missing_file_after_claim(
                    _unsupported, response, _executed, Path(genesis_skills._WORKSPACE))
                if _phantom:
                    ui.warn(f"{claim_check.MISSING_FILE_WARNING}: «{_phantom}»")
                elif _wanted:
                    ui.warn(f"{claim_check.WANTED_FILE_WARNING}: {_wanted}")
                _idle = "" if _phantom else claim_check.nothing_done(_unsupported, _executed)
                if _idle:
                    ui.warn(f"{claim_check.NOTHING_DONE_WARNING}: «{_idle}»")
                _open_tag = "" if _planning else genesis_skills.unfinished_block(response)
                if _open_tag:
                    ui.warn(f"{claim_check.UNRUN_TAG_WARNING} {_open_tag} — файлът НЕ е записан.")
                _unedited = "" if _planning else _refused.false_done(response)
                if _unedited:
                    ui.warn(f"{claim_check.REFUSED_EDIT_WARNING}: {_unedited}")
                _noop = "" if _planning else _option_check.still_bad()
                if _noop:
                    ui.warn(f"{_noop} — провери я, преди да разчиташ на нея.")
                _gone = "" if _planning else _lost.unmentioned(response)
                if _gone:
                    ui.warn(f"При редакцията изчезнаха и редове, за които не си говорил — {_gone}")
                if getattr(_TURN_STREAM, "cut", False):
                    # „таван“ в реда → `genesis -p` го отчита като недовършен.
                    ui.warn("Отговорът е отрязан на тавана на изходните токени — "
                            "недовършен е. Кажи „продължи“ за останалото.")
                break
            _text_note = ""
            for _r in tool_results:
                _v = _guard.observe_text_result(_r)
                if _v.stop:
                    _spinning = _v.note
                elif _v.note:
                    _text_note = _v.note
            asked = next((r for r in tool_results
                          if genesis_skills.ASK_USER_MARKER in r), "")
            # Спре ли ходът тук (въпрос, въртене, таван), резултатите от този рунд
            # пак влизат в историята — както при native пътя. Губеха се: след
            # [READ_FILE][ASK_USER] прочетеното го нямаше в следващия ход (одит 2026-10-09).
            _last_results = {"role": "system", "content": "[Резултат]:\n" +
                             "\n\n".join(clip_for_context(r) for r in tool_results)}
            if asked:
                messages.append(_last_results)
                q = asked.replace(genesis_skills.ASK_USER_MARKER, "").strip()
                ui.asked(q)
                break
            if _spinning:
                messages.append(_last_results)
                ui.spinning(_spinning)
                break
            if ui.cancelled():      # същото като при native пътя (2026-10-15)
                messages.append(_last_results)
                ui.warn("Спряно от оператора.")
                break
            if _text_note:
                messages.append({"role": "system", "content": _text_note})
            round_i += 1
            if round_i >= _TOOL_ROUND_CAP:
                messages.append(_last_results)
                ui.warn(f"Достигнат таван от {_TOOL_ROUND_CAP} инструмент-рунда "
                        "за това съобщение — спирам тук, продължи с ново съобщение.")
                break
            _ready_list = _report = ""
            if os.environ.get("GENESIS_LOCAL_ONLY") == "1" and not plan_mode.active():
                _clean = not any("❌" in (r or "").split("\n", 1)[0] for r in tool_results)
                if _clean and os.environ.get("GENESIS_DIRECT") != "0" and not any(c.due() for c in _lists) and (_command := _run_check.ready_run()):
                    ui.info("Пробвам записания код.")
                    _ran = parse_and_execute_tools(_command)
                    _executed.extend(claim_check.executed_from_text_results(_ran))
                    for _r in _ran:
                        ui.tool("RUN_CMD", _r)
                        for _watch in (_run_check, _mismatch, _crash, _silent, _trial, _option_check, _refused, _accept):
                            _watch.observe(_r)
                    tool_results = [*tool_results, *_ran]
                    if _run_check._steps:       # моите пробни записи — веднага, не в края: ходът може да бъде спрян
                        _trial.restore()
                if _clean and os.environ.get("GENESIS_DIRECT") != "0" and not any(c.due() for c in _lists):
                    _report = _run_check.report(user_input, tool_results)
                for _known in _known_files:
                    tool_results = [_known.brief(r) for r in tool_results]
                if not _read_once:
                    _root = Path(genesis_skills._WORKSPACE)
                    _full, tool_results = tool_results, [brief_overview(user_input, brief_js(user_input, brief_page(user_input, brief_code(user_input, r, _root), _root), _root), _root) for r in tool_results]
                    _read_once = _full != tool_results
                _ready_list = "".join(c.after(tool_results) for c in _lists) or _run_check.after(tool_results)
                # След файла, не преди него: казано в заявката, не личеше и той преписваше всичко (4 от 4, 2027-01-02).
                if not _ready_list and len(tool_results) == 1 and tool_results[0].startswith("[READ_FILE: ") and not _run_check._written:
                    _ready_list = "".join(f"\n\n{h}" for h in _command_hint(user_input, Path(genesis_skills._WORKSPACE)))
            # Инструкцията живее в budget, за да я маха budget_history от
            # старите резултати — пречеше на опашката им (2026-10-11).
            messages.append({"role": "system",
                              "content": "[Резултат]:\n" +
                              "\n\n".join(clip_for_context(r) for r in tool_results) + _ready_list +
                              TEXT_RESULT_FOLLOWUP})
            _attach_viewed(messages)
            if _direct is not None and not _direct.wrong() and not any("❌" in r.split("\n", 1)[0] for r in tool_results):
                response, tool_calls, _direct = _direct.done_text(), None, None
                continue
            _direct = None      # отказан или непълен запис: оттук нататък е работа на модела
            if _report:
                response, tool_calls = _report, None
                continue
            with ui.thinking("Анализирам...", "aesthetic"):
                response, tool_calls = ask_genesis(messages, tools=_turn_tools())
    except KeyboardInterrupt:
        if _text_done is not None:
            # Таг-режим (одит 2026-10-22): parse_and_execute_tools връщаше
            # резултатите чак накрая и Ctrl-C в RUN_CMD изхвърляше вече записания
            # made.py — в историята оставаха само таговете, без „[Резултат]“.
            for _r in _text_done:
                _tag = re.match(r"\[([A-Z_]+)[:\]]", _r or "")
                if not (_r or "").startswith(genesis_skills.ASK_USER_MARKER):
                    ui.tool(_tag.group(1) if _tag else "инструмент", _r)
            if _text_done:
                messages.append({"role": "system", "content": "[Резултат]:\n" +
                                 "\n\n".join(clip_for_context(r) for r in _text_done)})
        ui.stopped("cancel")
        ui.warn("⏹ Прекъснато (Ctrl-C) — ходът спря; свършеното дотук е в историята.")
    except Exception as e:  # noqa: BLE001 — пази историята, после се хвърля наново (raise _failure)
        _failure = e
    _back, _tidied = _trial.restore()       # и при Ctrl-C: данните са на човека
    if _back:
        ui.warn(_back)
    if _tidied:
        ui.info(_tidied)
    _close_open_tool_calls(messages)

    # Превантивна компресия на историята — преди cutoff-а на deque(maxlen=30),
    # не при него. Пести токени в дълги разговори, "помни" повече чрез резюме.
    before_len = len(messages)
    pre_compact = [m for m in messages if m.get("role") in ("user", "assistant")]
    uncompacted = messages
    try:
        # `genesis -p` няма следващ ход: резюмето и запомнянето бяха две обръщения
        # след готовия отговор (120 s от 399 s с жив qwen3:4b, 2026-12-31).
        if PERSIST_HISTORY:
            messages = _compact_messages(messages)
        if len(messages) < before_len:
            # Както /compact: „по доставчика“ оставаше на заявката отпреди
            # компресията (прегледът на одита, 2026-11-05).
            forget_last_request(messages)
            ui.info(f"🗜 История компресирана ({before_len} → {len(messages)} съобщения)")
            # Компресията е моментът, в който старото съдържание се изхвърля —
            # записваме трайното от НЕкомпресираната история, докато я имаме.
            # Без това дълга сесия губи ранните решения (auto_capture на изход
            # вижда само последните ~10 съобщения), а при рязко прекъсване
            # (kill, затворен прозорец, спрян ток) се губи всичко от сесията.
            try:
                from genesis_agent import workspace_memory as _wm
                saved = _wm.auto_capture(pre_compact)
                if any(saved.values()):
                    ui.info(f"🧠 Запомнено преди компресията: {_memory_note(saved)}")
            except Exception:
                log.debug("запомнянето преди компресията не стана", exc_info=True)
    except KeyboardInterrupt:
        # Ctrl-C, докато моделът за резюмето отговаря (одит 2026-10-22): само
        # компресията се пропуска. Измерено: KeyboardInterrupt излизаше от
        # run_turn и ходът (WRITE_FILE + отговорът) изчезваше от историята.
        messages = uncompacted
        ui.stopped("cancel")
        ui.warn("⏹ Компресията е прекъсната (Ctrl-C) — историята остава цяла.")

    try:
        _save_session(messages)
    except KeyboardInterrupt:
        # Записът е атомарен (старият файл остава цял); ходът е в паметта и
        # следващият ход пак ще го запише (одит 2026-10-22).
        ui.stopped("cancel")
        ui.warn("⏹ Записът на разговора е прекъснат (Ctrl-C) — ще се запише със следващия ход.")
    from genesis_agent.agent_core import bounded_history
    if _failure is not None:
        # Грешката продължава нагоре (headless и телефонът я показват), но
        # носи историята със свършеното (bug fix, 2026-10-11). Измерено:
        # WRITE_FILE made.py, после ReadTimeout → main() и телефонът пазеха
        # СТАРАТА история (само системния промпт), моделът забравяше made.py,
        # а следващият ход презаписваше файла на сесията без него.
        try:
            _failure.genesis_messages = bounded_history(messages, limit)  # type: ignore[attr-defined]
        except Exception:
            log.debug("историята не се закачи към грешката", exc_info=True)
        raise _failure
    return bounded_history(messages, limit)


def history_after_error(error: BaseException, messages: "deque") -> "deque":
    """Историята, с която чатът продължава след грешка в run_turn: тази със
    свършеното в хода, ако грешката я носи, иначе досегашната."""
    kept = getattr(error, "genesis_messages", None)
    return kept if kept is not None else messages


def _unique_call_ids(tool_calls: list, round_i: int) -> None:
    """Еднакви или празни id на tool_calls → уникални (Anthropic API отказва
    повторени tool_use id; резултатите се закачаха към грешното извикване)."""
    seen: set[str] = set()
    for i, tc in enumerate(tool_calls):
        if not isinstance(tc, dict):
            continue
        cid = str(tc.get("id") or "")
        if not cid or cid in seen:
            cid = f"call_{round_i}_{i}"
            tc["id"] = cid
        seen.add(cid)


def _close_open_tool_calls(messages: "deque") -> None:
    """Извикванията от последния рунд без резултат (прекъснат ход) получават
    резултат „[прекъснато]“ — иначе следващото обръщение е невалидна история."""
    items = list(messages)
    idx = next((i for i in range(len(items) - 1, -1, -1)
                if items[i].get("role") == "assistant" and items[i].get("tool_calls")), None)
    if idx is None:
        return
    j = idx + 1
    answered = set()
    while j < len(items) and items[j].get("role") == "tool":
        answered.add(items[j].get("tool_call_id"))
        j += 1
    missing = [tc for tc in items[idx]["tool_calls"]
               if isinstance(tc, dict) and tc.get("id") not in answered]
    if not missing:
        return
    filler = [{"role": "tool", "tool_call_id": tc.get("id", ""),
               "name": (tc.get("function") or {}).get("name", ""),
               "content": "[прекъснато от оператора — не е изпълнено]"} for tc in missing]
    messages.clear()
    messages.extend(items[:j] + filler + items[j:])


def _with_attachments(user_input: str, pending_shell: list[str],
                      images: list[dict] | None = None) -> str:
    """Съобщението с прикачените `@файлове` и изхода от `!команди` преди него.

    `@` се разгъва само в написаното от оператора — не и в изхода на командите,
    където `@нещо` е текст от програма, не молба да се прикачи файл.
    `images` (2026-10-15): тук влизат `@картинка.png` и пуснатите с мишката
    пътища до картинки — като части за модела, не като текст."""
    from genesis_agent import mentions
    try:
        user_input, notes = mentions.expand(user_input, Path(WORKSPACE), images)
    except Exception as e:
        log.debug("@-споменаванията не се разгънаха", exc_info=True)
        notes = [f"@: {e}"]
    for note in notes:
        console.print(Text(f"📎 {note}", style="dim"))
    if pending_shell:
        user_input = "\n\n".join([*pending_shell, user_input])
    return user_input


def _continue_session(messages: "deque", system_prompt: str) -> "deque":
    """`genesis -c`: последният разговор в тази папка, ако има такъв."""
    from genesis_agent import session_index
    path = session_index.latest(HISTORY_DIR, Path(WORKSPACE))
    if path is None:
        console.print("[yellow]Няма предишен разговор в тази папка — започвам нов.[/]")
        return messages
    try:
        # Валиден JSON, но не списък от съобщения, сриваше старта (одит 2026-10-09).
        restored = _restore_session(session_index.read(path), system_prompt)
    except (OSError, ValueError, TypeError, AttributeError) as e:
        console.print(Text(f"⚠ {path.name} не се зарежда: {e} — започвам нов.", style="yellow"))
        return messages
    _new_session()   # продължението — в нов файл, старият остава (както /history)
    last = next((m["content"] for m in reversed(restored) if m.get("role") == "assistant"
                 and isinstance(m.get("content"), str) and m["content"]), "")
    console.print(f"[green]✓ Продължавам разговора от {path.name} ({len(restored)} съобщения)[/]")
    if last:
        console.print(Panel(Text(_terminal_safe(last[:600]) + ("…" if len(last) > 600 else "")),
                            title="[dim]последният отговор[/]", border_style="dim"))
    return restored


def _resume_at_start(messages: "deque", argv: list[str]) -> "deque":
    """`genesis -r [номер]`: /resume още при старта (като `claude --resume`)."""
    from genesis_agent import chat_commands
    flag = next(i for i, a in enumerate(argv) if a in ("-r", "--resume"))
    pick = argv[flag + 1] if flag + 1 < len(argv) and argv[flag + 1].isdigit() else ""
    res = chat_commands.handle(
        f"/resume {pick}".strip(), messages=messages, workspace=Path(WORKSPACE),
        out=_command_out,
        ask=console.input, conversations=_conversations(), choose=console.input)
    return res.messages if res is not None and res.messages is not None else messages


_NO_MODEL_HINT = ("⚠ Няма нито един API ключ (и локален Ollama) — съобщението НЕ е пратено "
                  "към модел. Пусни `genesis setup` и напиши пак.")
_YES_ANSWERS = ("", "да", "д", "d", "da", "y", "yes")


def _no_model_guard() -> bool:
    """True — няма кой да отговори и ходът се пропуска.

    Одит 2026-10-11: без ключове едно „здравей“ печаташе 25 реда „[Brain] ✗ …
    skip: no KEY“ и кутия с грешка — първото, което вижда нов потребител след
    инсталацията. Тук то е едно изречение; в терминал се предлага настройката
    веднага и след нея съобщението тръгва нормално."""
    # Закачен доставчик, който Brain не познава (GitHub Models, LM Studio,
    # локален Ollama със свой модел), отговаря по стария път и сам казва
    # грешката си. any_model_reachable() гледа само веригите на Brain —
    # измерено 2026-10-11: без *_API_KEY пазачът спираше всяко съобщение,
    # а ask_genesis би отговорил „Здравей от github“. Условието е същото
    # като в ask_genesis.
    if not _brain_handles(current_provider) and not os.environ.get("GENESIS_LOCAL_ONLY"):
        return False
    # Claude абонаментът отговаря без ключ — стига CLI-то да е тук (2026-10-12).
    if current_provider == "claude_cli":
        from genesis_agent import claude_cli
        if claude_cli.available():
            return False
    try:
        from genesis_agent.brain import any_model_reachable
        if any_model_reachable():
            return False
    except Exception:
        log.debug("проверката за достъпен модел се провали", exc_info=True)
        return False   # проверката не бива да спира чата
    console.print(f"[bold yellow]{_NO_MODEL_HINT}[/]", highlight=False)
    try:
        interactive = sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        interactive = False
    if not interactive:
        return True
    answer = console.input("[cyan]Да пусна ли настройката сега? (Enter = да / не) > [/]")
    if answer.strip().lower() not in _YES_ANSWERS:
        return True
    try:
        from genesis_agent.setup_wizard import run as _setup_run
        _setup_run()
    except SystemExit:   # Ctrl-C в настройката връща в чата, не го затваря
        pass
    try:
        from genesis_agent.brain import any_model_reachable
        return not any_model_reachable()
    except Exception:
        log.debug("проверката за достъпен модел се провали", exc_info=True)
        return False


def _worth_capturing(convo: list[dict]) -> bool:
    """Има ли в разговора поне един истински отговор на модела. Само грешки
    („[Грешка: цялата верига…]“) → извличащият пас би минал през веригата пак
    за нищо (13 реда „[Brain] ✗“ при изход без ключове, одит 2026-10-11)."""
    for m in convo:
        text = str(m.get("content") or "").strip() if m.get("role") == "assistant" else ""
        if m.get("role") == "assistant" and text and not text.startswith(("[Грешка", "Error:")):
            return True
    return False


# Командите на главния цикъл без аргументи. Сравняваше се целият ред:
# `/help me`, `/clear now`, `/model gpt-4o` отиваха при модела като задача
# (одит 2026-10-22). Показващите пренебрегват думите след себе си; тези, които
# променят нещо, казват как се пишат, вместо да гадаят.
_SHOW_ONLY = frozenset({"/help", "/status", "/skills", "/умения", "/tasks", "/задачи", "/state",
                        "/models", "/history"})
_NO_ARGS = frozenset({"/clear", "/backup", "/update", "/ъпдейт", "/maxcoding", "/макскод",
                      "/local_model_max", "/локален_макс", "/local_model_normal", "/локален_нормал"})
_EXIT_WORDS = ("exit", "quit", "изход", "/exit", "/quit")
_SECOND_CTRL_C = 2.0   # s — второ Ctrl-C на подканата в този прозорец затваря чата


def main():
    reset_usage()

    print_minimal_banner()

    # ── Резултат от /update, стартирано в ПРЕДИШНА сесия ──────────────────
    # Обновяването тръгва на заден план чак след като старият процес излезе
    # (genesis_agent.self_update) — затова отговорът чака точно тук, при
    # следващото стартиране, а не веднага след `/update`.
    try:
        from genesis_agent import self_update
        pending = self_update.report_pending()
        if pending:
            console.print(pending)
            console.print()
    except Exception:
        log.debug("отложеното обновяване не се показа", exc_info=True)

    # Седмична проверка на моделите, на заден план — не бави старта. Мъртвите
    # (404/410) Brain прескача сам от следващото обръщение (виж model_check).
    try:
        from genesis_agent import model_check
        if model_check.needs_check():
            import threading
            threading.Thread(target=model_check.run_check, daemon=True,
                             name="model-check").start()
    except Exception:
        log.debug("седмичната проверка на моделите не тръгна", exc_info=True)
    try:
        _renew_outdated_free_list()
    except Exception:
        log.debug("списъкът с безплатни модели не се обнови", exc_info=True)
    SYSTEM_PROMPT, briefing_text = build_system_prompt()
    try:
        from genesis_agent import mcp_client as _mcp_client
        for _line in _mcp_client.last_start:
            console.print(f"[dim]{_line}[/]", highlight=False)
    except Exception:
        log.debug("редовете от старта на MCP не се показаха", exc_info=True)

    # Проактивно отваряне: потребителят вижда веднага какво е отворено и кое е
    # следващото, вместо да се сеща сам или да пита.
    if briefing_text:
        console.print(Panel(Text(briefing_text[:1800]),
                            title="[bold cyan]📋 Оттук продължаваме[/]",
                            border_style="cyan", padding=(1, 2)))

    messages = deque([{"role": "system", "content": SYSTEM_PROMPT}], maxlen=_HISTORY_MAXLEN)
    # Под-агентите показват в конзолата какво правят, докато работят.
    from genesis_agent import agents as _agents
    _agents.progress = lambda text: console.print(Text(text, style="dim"))
    if any(a in ("-c", "--continue") for a in sys.argv[1:]):
        messages = _continue_session(messages, SYSTEM_PROMPT)
    elif any(a in ("-r", "--resume") for a in sys.argv[1:]):
        messages = _resume_at_start(messages, sys.argv[1:])
    # Изходът на `!команда` чака следващото съобщение — моделът го вижда с него.
    pending_shell = []
    # Редът от /listen (потвърден от оператора) — следващият вход, като написан.
    queued_input: list[str] = []
    global VOICE_ON
    try:
        from genesis_agent import voice as _voice
        VOICE_ON = _voice.settings().speak_answers
    except Exception:
        log.debug("настройките за глас не се прочетоха", exc_info=True)
        VOICE_ON = False
    from genesis_agent import chat_commands as _chat_commands
    from genesis_agent.chat_input import read_message
    from genesis_agent.model_router import CONFIRM_COMMANDS, command_for_request
    last_ctrl_c = -_SECOND_CTRL_C

    while True:
        try:
            # Статус редът е украса: грешка в него не бива да спира чата. Тук
            # беше в общия try — изключението прескачаше input(), следващият
            # кръг гърмеше пак и чатът печаташе грешката безкрайно (bench, 2026-09-26:
            # 1.2M реда за 5 минути, без нито един прочетен ред вход).
            try:
                show_status_bar()
            except Exception as e:
                log.debug("статус лентата не се показа", exc_info=True)
                console.print(f"[dim]⚠ статус: {e}[/]")

            if queued_input:
                user_input = queued_input.pop(0)
                console.print(Text.assemble(("🎙 ❯ ", "bold green"), user_input))
            else:
                try:
                    user_input = read_message(lambda: console.input("[bold green]❯[/] "))
                except EOFError:
                    break   # Ctrl-D или затворен stdin на подканата — изход
                except KeyboardInterrupt:
                    # Едно Ctrl-C отказва реда, второто до 2 s затваря чата — като
                    # в Claude Code. Беше изход от първото, после auto_capture
                    # (ход към модела) — одит 2026-10-22.
                    if time.monotonic() - last_ctrl_c < _SECOND_CTRL_C:
                        break
                    last_ctrl_c = time.monotonic()
                    console.print("[dim]Ctrl-C пак или exit — изход[/]")
                    continue
            if not user_input: continue

            _voice_handled, _heard = _voice_command(user_input)
            if _voice_handled:
                if _heard:
                    queued_input.append(_heard)
                continue

            # `!команда` — операторът пуска сам, без модела (като в Claude Code).
            from genesis_agent import shell_mode
            if shell_mode.is_bang(user_input):
                try:
                    pending_shell.append(shell_mode.run(
                        user_input[1:].strip(), Path(WORKSPACE),
                        lambda line: console.print(line, markup=False, highlight=False)))
                except KeyboardInterrupt:
                    # Второ Ctrl-C докато командата се спира — спира нея, не чата.
                    console.print("[yellow]прекъснато[/]")
                continue

            # Заявка, която е точно вградена команда („направи бекъп"), не
            # стига до модела. Командите, които променят нещо, питат; „не" →
            # към модела, както досега. Останалите само показват — тръгват веднага.
            _cmd = command_for_request(user_input)
            if _cmd in CONFIRM_COMMANDS:
                _ans = console.input(f"[cyan]↪ Това е командата [bold]{_cmd}[/] — без модел. "
                                     "Пусни я? (Enter = да / не = питай модела) > [/]")
                if _ans.strip().lower() in ("", "да", "д", "d", "da", "y", "yes"):
                    user_input = _cmd
            elif _cmd:
                console.print(f"[dim]↪ {_cmd} (без модел)[/]")
                user_input = _cmd

            # ── Commands ──
            if user_input.lower() in _EXIT_WORDS:
                break

            # Вградените — по първата дума, не по целия ред (_SHOW_ONLY).
            _head, _rest = _chat_commands._split(user_input)
            _head = _head.lower()
            if _rest and _head in ("/model", "/agent"):
                console.print(Text(pick_model_by_name(_rest)))
                continue
            if _rest and _head in _SHOW_ONLY:
                user_input = _head
            elif _rest and _head in _NO_ARGS:
                console.print(Text(f"{_head} е без аргументи — напиши само {_head} (/help — командите)",
                                   style="yellow"))
                continue

            if user_input.lower() == "/agent":
                show_agent_menu()
                continue

            if user_input.lower() == "/clear":
                # Наново: GENESIS.md, MCP инструментите (/mcp restart) и паметта
                # важат от новия разговор — както /memory и /mcp обещават.
                try:
                    SYSTEM_PROMPT, _ = build_system_prompt()
                except Exception as e:
                    log.debug("системният промпт не се обнови при /clear", exc_info=True)
                    console.print(Text(f"⚠ системният промпт не се обнови: {e}", style="yellow"))
                messages = deque([{"role": "system", "content": SYSTEM_PROMPT}], maxlen=_HISTORY_MAXLEN)
                pending_shell.clear()
                from genesis_agent import edit_history as _edit_history
                from genesis_agent import todos as _todos
                _todos.clear()
                # Ходовете за /undo са на стария разговор: без това /undo
                # връщаше хода отпреди /clear (одит 2026-10-21).
                _edit_history.clear()
                reset_usage()
                _new_session()
                print_minimal_banner()
                continue

            if user_input.lower() == "/backup":
                # Целта се задава от потребителя — не гадаем устройство и не
                # монтираме дискове вместо него. Без GENESIS_BACKUP_DIR просто
                # обясняваме какво липсва, вместо да пишем някъде наслуки.
                dest = get_setting("GENESIS_BACKUP_DIR").strip()
                if not dest:
                    console.print(
                        "[yellow]Задай GENESIS_BACKUP_DIR (къде да пази архива), напр.:[/]\n"
                        + ('  setx GENESIS_BACKUP_DIR "D:\\backup\\genesis"   (после нов терминал)'
                           if os.name == "nt" else
                           "  export GENESIS_BACKUP_DIR=/mnt/backup/genesis"))
                    continue
                console.print(f"[cyan]💾 Архивирам {WORKSPACE} → {dest} …[/]")
                ok, err = _backup_workspace(WORKSPACE, Path(dest).expanduser())
                if ok:
                    console.print("[green]✅ Архивирането завърши.[/]")
                else:
                    console.print(f"[red]❌ Архивирането се провали:[/] {err[:200]}")
                continue

            if user_input.lower().split(" ", 1)[0] in ("/export", "/предай"):
                # Zip + GENESIS_REPORT.md на текущия workspace (deliver.py) —
                # без модел: отчетът се взима от проекта, не от разговора.
                _arg = user_input.split(" ", 1)[1].strip() if " " in user_input else ""
                # Пътят с интервали е в кавички (Windows, пуснат с мишката файл) —
                # те не са част от името. Бяха: `"my out.zip".zip` и дърво от
                # папки `'`, `'/tmp`… в проекта, което тръгваше със следващия
                # export (одит 2026-10-22). Същото правило като /image.
                if len(_arg) >= 2 and _arg[0] == _arg[-1] and _arg[0] in "'\"":
                    _arg = _arg[1:-1].strip()
                try:
                    from genesis_agent.deliver import export, summary
                    with console.status("[cyan]📦 Опаковам проекта и пускам тестовете…[/]"):
                        _d = export(WORKSPACE, _arg or None)
                    console.print(summary(_d), markup=False, highlight=False)
                except (ValueError, OSError) as e:
                    console.print(f"[red]❌ {e}[/]")
                continue

            # ── /update — реално обновяване от GitHub, не само проверка ──
            # `genesis update` (CLI) нарочно само пита; тук питаме за
            # потвърждение и, при „да", НАСРОЧВАМЕ обновяването на заден
            # план (genesis_agent.self_update), защото pipx би подменил
            # точно този процес, докато чатът чака отговор от нас — а на
            # Windows заключен .exe не се презаписва. Затова резултатът се
            # вижда чак при следващото `genesis`, не веднага тук.
            if user_input.lower() in ("/update", "/ъпдейт"):
                from genesis_agent import self_update, version_info
                with console.status("[dim]Питам GitHub...[/]", spinner="dots"):
                    check = version_info.check_update()
                if check.src is None:
                    console.print("[yellow]Това копие не е инсталирано от git (чекаут за "
                                  "разработка или разархивирано) — няма с какво да се сравни. "
                                  "В чекаут: `git pull`.[/]")
                    continue
                if check.latest is None:
                    console.print("[red]Не можах да питам GitHub (мрежа или лимит). Ръчно:\n[/]"
                                  f"  {version_info.install_command(check.src)}")
                    continue
                if check.up_to_date:
                    console.print(f"[green]✅ Вече си на последното "
                                  f"({check.src.short}, {check.src.ref or 'основния клон'}).[/]")
                    continue
                console.print(f"[cyan]⬆ Има по-ново на {check.src.ref or 'основния клон'}: "
                              f"{check.src.short} → {check.latest[:7]}[/]")
                subjects = version_info.changelog(
                    check.src.owner_repo, check.src.commit, check.latest)
                if subjects:
                    console.print("[dim]  Какво носи:[/]")
                    for s in subjects:
                        # Заглавие с `[/x]` е MarkupError (одит 2026-10-27).
                        console.print(f"[dim]    • {rich_escape(s)}[/]")
                confirm = console.input("[bold yellow]Обнови сега? (да/не) > [/]").strip().lower()
                if confirm not in ("да", "d", "y", "yes", "д"):
                    console.print("[dim]Пропуснато.[/]")
                    continue
                self_update.request_update(pid=os.getpid(), url=check.src.url, ref=check.src.ref)
                console.print(
                    "[green]✓ Обновяването е насрочено на заден план.[/]\n"
                    "[dim]  Приключва СЛЕД като излезеш оттук (`exit`) — файлът не може да "
                    "бъде презаписан, докато тече. Следващото `genesis` ще каже дали е минало.[/]")
                continue

            if user_input.lower() == "/model":
                show_agent_menu()
                continue

            # ── /maxcoding — най-силните БЕЗПЛАТНИ модели за работа по код ──
            # Нужен е като отделен режим, защото обикновеният ред на веригата е
            # компромис между качество, скорост и квота: за чат това е правилно,
            # за редакция на чужд код — не. Тук изборът е изричен и се плаща в
            # скорост и квота, не в пари.
            if user_input.lower() in ("/maxcoding", "/макскод"):
                globals()["_CODING_MODE"] = not _CODING_MODE
                if _CODING_MODE:
                    from genesis_agent.brain import _load_coding_chain
                    chain = _load_coding_chain()
                    console.print("[bold green]🛠️  Кодинг режим ВКЛЮЧЕН[/] — "
                                  "най-силните безплатни модели за код:")
                    for i, c in enumerate(chain, 1):
                        console.print(f"   [cyan]{i}.[/] {c['provider']}/{c['model']}")
                    console.print("[dim]   По-бавно и харчи повече квота — затова не е по подразбиране.[/]")
                    if current_provider or current_model_id:
                        # Ръчният пин би държал избрания модел пръв и би обезсмислил
                        # режима — казваме го, вместо да го оставим да мълчи.
                        console.print("[dim]   Ръчно избраният модел (/model) се игнорира, докато режимът е включен.[/]")
                else:
                    console.print("[yellow]🛠️  Кодинг режим ИЗКЛЮЧЕН[/] — обичайната верига.")
                continue

            # ── /local_model_max, /local_model_normal — изричен офлайн режим ──
            # Форсира Brain да ползва САМО локален Ollama модел (GENESIS_LOCAL_ONLY),
            # без изобщо да пипа облака. Две фиксирани нива, каквото е реално
            # инсталирано на машината: 14B (най-мощен, бавен) и 7B (по-лек, бърз).
            # Повторно извикване на същата команда изключва режима обратно към
            # облак-пръв ред; извикване на другата команда, докато режимът вече
            # е включен, само сменя нивото.
            if user_input.lower() in ("/local_model_max", "/локален_макс"):
                from genesis_agent.brain import LOCAL_TIER_MAX, set_local_only
                globals()["_LOCAL_ONLY_MODEL"] = (
                    None if _LOCAL_ONLY_MODEL == LOCAL_TIER_MAX else LOCAL_TIER_MAX
                )
                set_local_only(_LOCAL_ONLY_MODEL)
                if _LOCAL_ONLY_MODEL:
                    console.print(f"[bold green]🏠 Локален режим ВКЛЮЧЕН (MAX)[/] — {LOCAL_TIER_MAX} "
                                  "(14B, най-мощният локален модел, бавен)")
                    console.print("[dim]   Само локално — облакът не се пипа, докато режимът е включен.[/]")
                else:
                    console.print("[yellow]🏠 Локален режим ИЗКЛЮЧЕН[/] — обратно към облачната верига.")
                continue

            if user_input.lower() in ("/local_model_normal", "/локален_нормал"):
                from genesis_agent.brain import LOCAL_TIER_NORMAL, set_local_only
                globals()["_LOCAL_ONLY_MODEL"] = (
                    None if _LOCAL_ONLY_MODEL == LOCAL_TIER_NORMAL else LOCAL_TIER_NORMAL
                )
                set_local_only(_LOCAL_ONLY_MODEL)
                if _LOCAL_ONLY_MODEL:
                    console.print(f"[bold green]🏠 Локален режим ВКЛЮЧЕН (NORMAL)[/] — {LOCAL_TIER_NORMAL} "
                                  "(7B, по-лек и по-бърз)")
                    console.print("[dim]   Само локално — облакът не се пипа, докато режимът е включен.[/]")
                else:
                    console.print("[yellow]🏠 Локален режим ИЗКЛЮЧЕН[/] — обратно към облачната верига.")
                continue

            if user_input.lower() == "/status":
                ctx_used, ctx_remain, ctx_pct = get_context_stats()
                console.print(f"[cyan]Модел:[/] {current_model_id}"
                              + ("  [green](кодинг режим — веригата е друга)[/]" if _CODING_MODE else ""))
                if _LOCAL_ONLY_MODEL:
                    console.print(f"[cyan]Доставчик:[/] 🏠 Локален режим — {_LOCAL_ONLY_MODEL} (облакът е спрян)")
                else:
                    console.print(f"[cyan]Доставчик:[/] {PROVIDERS[current_provider]['name']}")
                console.print(f"[cyan]Време:[/] {get_elapsed_time()}")
                console.print(f"[cyan]Контекст:[/] ~{ctx_used} от {DEFAULT_CONTEXT_WINDOW} ({ctx_pct}%), "
                              f"остава ~{ctx_remain}")
                console.print(f"[cyan]Токени за сесията:[/] ~{total_input_tokens + total_output_tokens}")
                continue

            if user_input.lower() == "/help":
                help_table = Table(box=box.ROUNDED, border_style="cyan", show_header=False, padding=(0, 2))
                help_table.add_column("Команда", style="bold cyan", width=20)
                help_table.add_column("Описание", style="white")
                help_table.add_row("/model [име]", "Смяна на AI модел/доставчик (без име — менюто; и /agent)")
                help_table.add_row("/models", f"Покажи целия fallback chain ({len(FALLBACK_CHAIN)} модела)")
                help_table.add_row("/maxcoding", "Вкл./изкл. най-силните БЕЗПЛАТНИ модели за код")
                help_table.add_row("/local_model_max", "Вкл./изкл. офлайн режим — само qwen3:14b (мощен, бавен)")
                help_table.add_row("/local_model_normal", "Вкл./изкл. офлайн режим — само qwen2.5-coder:7b (лек, бърз)")
                help_table.add_row("/clear", "Нов разговор (изчиства историята)")
                help_table.add_row("/status", "Системна информация и статистика")
                help_table.add_row("/history", "Преглед и зареждане на стари сесии")
                help_table.add_row("/backup", "Архивиране към GENESIS_BACKUP_DIR")
                help_table.add_row("/export [файл.zip]", "Проектът за предаване: zip + отчет (тестове, как се пуска, допускания)")
                help_table.add_row("/update", "Провери и обнови от GitHub (питa за потвърждение)")
                help_table.add_row("/skills", "Списък с уменията (без модел, мигновено)")
                help_table.add_row("/tasks", "Състояние на работата — отворени нишки, решения")
                help_table.add_row("/done <id>", "Затвори нишка като готова (/drop <id> = изхвърли)")
                help_table.add_row("/init", "Напиши GENESIS.md — инструкциите за проекта, четени всяка сесия")
                help_table.add_row("/memory", "Кои инструкции за проекта важат (GENESIS.md/AGENTS.md/CLAUDE.md)")
                help_table.add_row("/plan [задача]", "Режим план: само чете и планира; /plan пак = изпълни")
                help_table.add_row("/undo", "Върни файловете от последния ход, който ги промени")
                help_table.add_row("/rewind [номер]", "Назад до твое съобщение: реже разговора и връща файловете след него")
                help_table.add_row("/resume [номер]", "По-ранен разговор от тази папка (genesis -r при старта)")
                help_table.add_row("/compact", "Компресирай историята сега")
                help_table.add_row("/review [клон]", "Прегледай промените за грешки (незаписаните или спрямо клона)")
                help_table.add_row("/context", "С какво е пълен контекстът: промпт, инструменти, разговор")
                help_table.add_row("/agents", "Собствените под-агенти (.genesis/agents/*.md)")
                help_table.add_row("/todos", "Списъкът със задачи, който агентът води")
                help_table.add_row("/doctor [--models]", "Работи ли всичко: git, Python, ruff/pytest, ключове, MCP, Chromium, claude")
                help_table.add_row("/listen (/mic)", "Кажи съобщението: запис → текст → Enter праща, e поправя, Esc отказва")
                help_table.add_row("/voice on|off", "Отговорите и на глас (кратко; кодът и подробностите остават на екрана)")
                help_table.add_row("!команда", "Пусни команда сам (без модела); изходът отива при модела със следващото съобщение")
                help_table.add_row("@път", "Прикачи файл или списък на папка към съобщението")
                help_table.add_row("/image <път> [въпрос]",
                                   "Картинка към модела (и @shot.png, и пуснат с мишката път)")
                help_table.add_row("/hooks [trust]", "Твоите команди около работата (hooks.json)")
                help_table.add_row("/permissions [add|remove|clear]", "Командите без въпрос: за сесията и постоянните за проекта")
                help_table.add_row("/commands", "Твоите команди от .genesis/commands/*.md")
                help_table.add_row("/bg", "Фоновите команди (dev сървъри) — състояние")
                help_table.add_row("/mcp [trust|restart]", "MCP сървърите (~/.genesis/mcp.json, .mcp.json) и инструментите им")
                help_table.add_row('"""', "Съобщение на много редове: \"\"\" … \"\"\" (поставеният текст е едно съобщение и без това)")
                help_table.add_row("exit / /exit", "Изход (и quit, /quit; Ctrl-C два пъти)")
                console.print(Panel(help_table, title="[bold cyan]◈ GENESIS КОМАНДИ ◈[/]", border_style="cyan"))
                continue

            if user_input.lower() in ("/skills", "/умения"):
                try:
                    from genesis_agent.skill_loader import format_skill_list
                    console.print(format_skill_list(), markup=False, highlight=False)
                except Exception as e:
                    log.debug("/skills се провали", exc_info=True)
                    console.print(f"[red]⚠ {e}[/]")
                continue

            # ── Затваряне/изхвърляне на нишка (хигиена) ──
            # По първата дума, не по префикс: `/dropbox x` е собствена команда
            # на оператора, не `/drop` (e2e 2026-10-11).
            if user_input.lower().split(" ", 1)[0] in ("/done", "/drop", "/готово"):
                parts_cmd = user_input.split()
                if len(parts_cmd) < 2:
                    console.print("[yellow]Дай номер: `/done 3` (готово) или `/drop 3` (изхвърли)[/]")
                    continue
                try:
                    from genesis_agent import workspace_memory as _wm
                    drop = user_input.lower().startswith("/drop")
                    for ident in parts_cmd[1:]:
                        console.print(f"[dim]{_wm.close_thread(ident, drop=drop)}[/]")
                except Exception as e:
                    log.debug("/done или /drop се провали", exc_info=True)
                    console.print(f"[red]⚠ {e}[/]")
                continue

            # ── Състояние на работата (workspace памет) ──
            if user_input.lower() in ("/tasks", "/задачи", "/state"):
                try:
                    from genesis_agent import workspace_memory as _wm
                    b = _wm.briefing(max_threads=20, max_decisions=10)
                    st = _wm.stats()
                    console.print(Panel(
                        Text(b if b else "Още нищо не е записано."),
                        title=f"[bold cyan]📋 Работа — {st['open']} отворени, "
                              f"{st['blocked']} блокирани, {st['done']} готови[/]",
                        border_style="cyan", padding=(1, 2)))
                except Exception as e:
                    log.debug("/tasks се провали", exc_info=True)
                    console.print(f"[red]⚠ {e}[/]")
                continue

            # ── Show full fallback chain ──
            if user_input.lower() == "/models":
                console.print()
                fb_table = Table(
                    title=f"[bold cyan]◈ FALLBACK CHAIN — {len(FALLBACK_CHAIN)} модела ◈[/]",
                    box=box.ROUNDED, border_style="cyan", show_lines=True
                )
                fb_table.add_column("#",       style="bold white",  width=4)
                fb_table.add_column("Доставчик", style="bold",       width=18)
                fb_table.add_column("Модел",    style="cyan")
                fb_table.add_column("Тип",      width=10)
                for idx, fb in enumerate(FALLBACK_CHAIN, 1):
                    prov_key = fb['provider']
                    mod = fb['model']
                    pname = PROVIDERS.get(prov_key, {}).get('name', prov_key)
                    badge = model_badge(prov_key, mod)
                    active = " [yellow bold]◀ ACTIVE[/]" if prov_key == current_provider and mod == current_model_id else ""
                    fb_table.add_row(str(idx), pname, f"{mod}{active}", badge)
                console.print(fb_table)
                console.print(f"[dim]Текущ: [cyan]{current_provider}[/] / [bold]{current_model_id}[/][/]")
                continue

            if user_input.lower() == "/history":
                history_files = sorted(glob.glob(str(HISTORY_DIR / "session_*.json")), reverse=True)
                if not history_files:
                    console.print("[yellow]Няма намерена история.[/]")
                    continue

                # Само показаните са избираеми (bug fix, 2026-08-12): таблицата
                # реже на 10, а валидацията долу приемаше номер до дължината на
                # ЦЕЛИЯ списък — с 25 запазени сесии "15" зареждаше файл, който
                # операторът никога не е виждал на екрана.
                shown = history_files[:10]
                table = Table(title="[bold cyan]История на сесиите[/]", box=box.ROUNDED, border_style="cyan")
                table.add_column("#", style="bold white")
                table.add_column("Файл")
                table.add_column("Дата")
                for i, hf in enumerate(shown, 1):
                    dt = datetime.fromtimestamp(os.path.getmtime(hf)).strftime("%Y-%m-%d %H:%M:%S")
                    table.add_row(str(i), Path(hf).name, dt)
                table.add_row("0", "Назад", "")
                console.print(table)

                # Ctrl-C/EOF в избора е „0 Назад“, не изход от чата — както
                # /resume (одит 2026-10-22: тук чатът свършваше с „Довиждане!“).
                from genesis_agent.chat_commands import answer as _answer
                try:
                    hsel = int(_answer(console.input, "\n[bold cyan]Избери сесия за зареждане > [/]",
                                       "0").strip())
                    if 0 < hsel <= len(shown):
                        with open(shown[hsel - 1], "r", encoding="utf-8") as f:
                            loaded = json.load(f)
                        messages = _restore_session(loaded, SYSTEM_PROMPT)
                        forget_last_request(messages)   # като /resume (одит 2026-10-31)
                        _new_session()   # продължението — в нов файл, старият остава
                        # Както /clear и /resume: /undo връщаше хода от разговора
                        # отпреди /history (одит 2026-10-22).
                        from genesis_agent import edit_history as _edit_history
                        from genesis_agent import todos as _todos
                        _edit_history.clear()
                        _todos.clear()
                        console.print(f"[green]✓ Сесията е заредена! ({len(messages)} съобщения)[/]")
                    elif hsel != 0:
                        console.print("[red]Невалиден избор.[/]")
                except (ValueError, OSError, json.JSONDecodeError):
                    console.print("[red]Невалиден избор.[/]")
                continue


            # Командите, които управляват агента като в Claude Code (/init,
            # /memory, /plan, /undo, /compact, /hooks, /commands, /bg) и
            # собствените на оператора от .genesis/commands/*.md.
            _res = _chat_commands.handle(
                user_input, messages=messages, workspace=Path(WORKSPACE),
                out=_command_out,   # без Rich разметка, дълъг адрес — цял ред
                ask=console.input, compact=_force_compact, context=context_info,
                conversations=_conversations(), choose=console.input)
            _images: list[dict] = []
            _unknown = _chat_commands.unknown_command(user_input, Path(WORKSPACE)) if _res is None else None
            if _unknown:
                console.print(Text(_unknown, style="yellow"))
                continue
            if _res is not None:
                if _res.messages is not None:
                    messages = _res.messages
                    forget_last_request(messages)   # /compact, /resume, /rewind, /undo (одит 2026-10-31)
                if not _res.prompt:
                    continue
                user_input = _res.prompt
                _images = list(_res.images or [])   # /image

            if _no_model_guard():
                continue
            turn_input = _with_attachments(user_input, pending_shell, _images)
            RICH_UI.last_text = ""
            # images само когато ги има: заместители на run_turn (тестове, телефонът)
            # с подписа отпреди картинките продължават да работят.
            messages = run_turn(messages, turn_input, RICH_UI,
                                **({"images": _images} if _images else {}))
            if VOICE_ON and RICH_UI.last_text.strip():
                from genesis_agent import voice as _voice
                _voice.speak(RICH_UI.last_text,
                             on_error=lambda m: console.print(Text(f"🔇 {m}", style="yellow")))
            if not LAST_TURN_BLOCKED:   # спряно от hook → изходът чака следващото
                pending_shell.clear()

        except (KeyboardInterrupt, EOFError):
            # Ctrl-C/Ctrl-D във въпрос на команда (менюто на /model, „да/не“ на
            # /undo и /rewind, /history) или в дълга команда (/export) отказва
            # командата, не чата: беше `break` — изход и auto_capture (одит
            # 2026-10-22). EOF на самата подкана излиза горе, така че затворен
            # stdin не върти безкрайно.
            console.print("[yellow]отказано[/]")
            continue
        except Exception as e:
            log.debug("ходът в чата завърши с грешка", exc_info=True)
            messages = history_after_error(e, messages)
            console.print(f"[red]⚠ {e}[/]")

    try:
        from genesis_agent import browser as _browser_mod
        _browser_mod.close()  # затваря headless Chromium, ако е бил отворен
    except Exception:
        log.debug("браузърът не се затвори", exc_info=True)

    # ── Автоматично запомняне на трайното от сесията ────────────────────────
    # Не разчитаме моделът да е викал REMEMBER/TASK_ADD по време на чата —
    # тестове на живо показаха, че често НЕ го прави (тръгва да решава
    # задачата и забравя да запише). Тук един евтин извличащ пас гарантира,
    # че решенията, предпочитанията и недовършеното оцеляват за следващия път.
    try:
        from genesis_agent import workspace_memory as _wm
        convo = [m for m in messages if m.get("role") in ("user", "assistant")]
        if len(convo) >= 2 and _worth_capturing(convo):
            with console.status("[dim]Запомням какво свършихме...[/]", spinner="dots"):
                saved = _wm.auto_capture(list(convo))
            if any(saved.values()):
                console.print(f"[dim]🧠 Запомнено: {_memory_note(saved)}[/]")
    except Exception:
        log.debug("запомнянето в края на сесията не стана", exc_info=True)

    console.print("\n[dim]Довиждане![/]")

if __name__ == "__main__":
    main()