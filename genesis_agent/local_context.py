"""Колко контекст дава Ollama на локалния модел и събиране на заявката в него.

2026-12-31, мерено: `_trim_messages` режеше всичко до 6000 знака, а само
инструкциите са 11 206 — от втория рунд нататък задачата и прочетените файлове
оставаха с последните си 400 знака, дори при 64K контекст. Ollama пък реже
мълчаливо: пази системните съобщения и последното, тоест задачата отпада първа
(server/prompt.go), а с под 24 GB видеопамет контекстът ѝ е 4096 токена.
"""
from __future__ import annotations

import logging
import re
import threading
from typing import Any

import requests

from genesis_agent.budget import _is_tool_result
from genesis_agent.vision import content_chars, is_attachment

log = logging.getLogger(__name__)

_URL = "http://localhost:11434"
DEFAULT_CONTEXT = 4096      # колкото дава Ollama под 24 GB видеопамет
SMALL_CONTEXT = 8192        # под толкова операторът научава, че пречи
_STALE_CHARS = 400
_CUT = "\n…[съкратено — контекстът на модела е малък]…\n"

_lock = threading.Lock()
_known: dict[str, int] = {}
_noted: set[str] = set()
_pending: list[str] = []


def _same_model(model: str, name: str) -> bool:
    return name == model or (":" not in model and name == f"{model}:latest")


def _loaded_context(model: str) -> int:
    r = requests.get(f"{_URL}/api/ps", timeout=2)
    for m in r.json().get("models") or []:
        if any(_same_model(model, str(m.get(k) or "")) for k in ("name", "model")):
            return int(m.get("context_length") or 0)
    return 0


def context_for(model: str, load_timeout: float) -> int:
    """Контекстът, с който Ollama държи модела. Незареден се зарежда с празна
    заявка — първото обръщение така или иначе щеше да го зареди."""
    with _lock:
        known = _known.get(model, 0)
    try:
        ctx = _loaded_context(model)
        if not ctx and not known:
            requests.post(f"{_URL}/api/generate", json={"model": model}, timeout=load_timeout)
            ctx = _loaded_context(model)
    except Exception:
        log.debug("Ollama не каза контекста на %s", model, exc_info=True)
        return known or DEFAULT_CONTEXT
    with _lock:
        # И непознатият се помни: стара Ollama без context_length не се зарежда всеки път.
        _known[model] = ctx or known or DEFAULT_CONTEXT
        if 0 < ctx < SMALL_CONTEXT and model not in _noted:
            _noted.add(model)
            _pending.append(
                f"ℹ Ollama дава на {model} само {ctx} токена контекст: инструкциите се съкращават, а дълги "
                "файлове и разговори се режат. За повече: приложението Ollama → Settings → Context length "
                "16K, или OLLAMA_CONTEXT_LENGTH=16384 и рестарт на Ollama.")
        return _known[model]


def note_thinking(model: str, chars: int) -> None:
    """Модел, който размишлява и при изключен размисъл (2026-12-31: под името
    `qwen3:4b` стои Thinking-2507 — над 3000 токена размисъл преди едно четене,
    а вариантът instruct отговори за 13 s)."""
    key = f"think:{model}"
    with _lock:
        if chars > 1000 and key not in _noted:
            _noted.add(key)
            _pending.append(f"ℹ {model} размишлява дълго преди всеки отговор и това не се изключва. За работа "
                            "с файлове вариант „instruct“ на същия модел (напр. qwen3:4b-instruct) е много по-бърз.")


def take_note() -> str:
    """Чакащата бележка за оператора — веднъж за модел."""
    with _lock:
        return _pending.pop(0) if _pending else ""


# Всяка цифра е отделен токен при qwen, и знакът до нея. Мерено на 2027-01-02: лог от 79 реда е
# 1492 токена, а сметката даваше 732; CSV с числа — 1919 срещу 552. Така лог от 300 реда не се
# съкращаваше и Ollama отказваше заявката (5881 от 4096).
_LONE = re.compile(r"[0-9]|(?<=[0-9])[^\w ]|[^\w ](?=[0-9])", re.ASCII)


def estimate_tokens(text: str) -> int:
    """По-скоро повече, отколкото по-малко: кирилицата е ~2 знака на токен, кодът ~3.5."""
    ascii_chars, lone = len(text.encode("ascii", "ignore")), len(_LONE.findall(text))
    return int(lone + max(ascii_chars - lone, 0) / 3.5 + (len(text) - ascii_chars) / 2) + 4


_TOO_LONG = re.compile(r"\((\d+) tokens\) exceeds the available context size \((\d+) tokens\)")


def refit(messages: list[dict], error: str, tools: Any = None) -> list[dict] | None:
    """По-къса заявка след отказ „не се побира“; None — отказът е за друго или няма какво да се реже.

    Сметката по знаци не познава всеки модел, а отказът казва точното число."""
    if not (said := _TOO_LONG.search(error)):
        return None
    real, ctx = int(said[1]), int(said[2])
    guess = sum(map(_tokens, messages)) + (estimate_tokens(str(tools)) if tools else 0)
    shorter = fit(messages, int(ctx * min(guess / max(real, 1), 1) * 0.9), tools)
    return shorter if shorter != messages else None


def _tokens(m: dict) -> int:
    content = m.get("content")
    if isinstance(content, list):
        return content_chars(content) // 3
    return estimate_tokens(str(content or "")) + (estimate_tokens(str(m["tool_calls"])) if m.get("tool_calls") else 0)


def _clip(m: dict, tokens: int) -> dict:
    """Началото и краят на съобщението в `tokens`; картинките не се режат."""
    text = m.get("content")
    if not isinstance(text, str) or _tokens(m) <= tokens:
        return m
    keep = max(int(len(text) * tokens / _tokens(m)) - len(_CUT), 80)
    return {**m, "content": text[:keep * 2 // 3] + _CUT + text[-(keep // 3):]}


# Къс вариант на вградените инструкции: пълните са ~3000 токена от 4096.
_FULL_START = "CRITICAL IDENTITY: You are Genesis Agent"
_FACTS = "## СРЕДАТА"
_TOOLS = "\nTOOLS — emit these EXACT tags"
_SHORT_RULES = """You are Genesis Agent, a coding agent on the operator's own machine. Reply in the operator's language.
- Do the work with the tools below, step by step, until it is done; then report briefly what happened.
- Name files relative to the working directory, without the folder in front.
- Read a file before you edit it. Run the code or the tests to check the result.
- NEVER say something is done unless a tool result above shows it. If a tool failed, say so.
- If it is unclear which files to delete, move or overwrite, ask first.

"""
_SHORT_TOOLS = """
TOOLS — write these EXACT tags, never inside ``` fences. They run for real; results come in the next message:
[READ_FILE: path] or [READ_FILE: path | first line | number of lines]
[LIST_DIR: path]   [GLOB: **/*.py]   [SEARCH_CODE: regex]
[RUN_CMD: command]
[WRITE_FILE: path]
whole content of a NEW file
[END_WRITE]
[EDIT_FILE: path]
exact existing text
---GENESIS-REPLACE-WITH---
new text
[END_EDIT]
[WEB_SEARCH: query]   [WEB_FETCH: https://…]   [ASK_USER: question]
"""


def short_instructions(system: str) -> str:
    """Вградените правила и таговете — накратко; средата, инструкциите на
    проекта и паметта остават. Чужд (config.yaml) промпт не се пипа."""
    facts, tools = system.find(_FACTS), system.rfind(_TOOLS)
    if not system.startswith(_FULL_START) or not 0 < facts < tools:
        return system
    return _SHORT_RULES + system[facts:tools].rstrip() + "\n" + _SHORT_TOOLS


def fit(messages: list[dict], ctx: int, tools: Any = None) -> list[dict]:
    """Съобщенията, събрани в `ctx` токена с място за отговора. Инструкциите и
    задачата остават; първо се свиват старите резултати, после отпадат старите
    съобщения, накрая се реже последното. Входът не се променя."""
    room = ctx - min(2048, ctx // 5) - (estimate_tokens(str(tools)) if tools else 0)
    msgs = list(messages)

    def over() -> int:
        return sum(map(_tokens, msgs)) - room

    if not msgs or over() <= 0:
        return msgs
    if msgs[0].get("role") == "system" and _tokens(msgs[0]) > ctx // 3:
        msgs[0] = {**msgs[0], "content": short_instructions(str(msgs[0].get("content") or ""))}
    lead = next((i for i, m in enumerate(msgs) if m.get("role") != "system" or _is_tool_result(m)), len(msgs))
    task = next((m for m in reversed(msgs[lead:]) if m.get("role") == "user" and not is_attachment(m)), None)
    results = [i for i in range(lead, len(msgs) - 1) if _is_tool_result(msgs[i])]
    for i in results:
        if over() <= 0:
            return msgs
        msgs[i] = _clip(msgs[i], _STALE_CHARS // 3)
    # Най-старото след инструкциите, но не задачата и не последния рунд: без
    # собственото си извикване моделът го повтаря, а native резултатът е невалиден.
    call = next((m for m in reversed(msgs[lead:-1]) if m.get("role") == "assistant"), msgs[-1])
    while over() > 0:
        end = next(i for i, m in enumerate(msgs) if m is call)
        old = next((i for i in range(lead, end) if msgs[i] is not task), None)
        if old is None:
            break
        del msgs[old]
        while old < end - 1 and msgs[old].get("role") == "tool":
            del msgs[old]       # резултат без извикването си е невалидна история
    # Първо последният резултат, чак после задачата. Повторно, защото сметката
    # по дължина е приблизителна при смесен текст.
    for keep_task in (True, False):
        for _ in range(4):
            at = len(msgs) - 1 if keep_task else next((i for i, m in enumerate(msgs) if m is task), -1)
            if over() <= 0 or at < lead or (keep_task and msgs[at] is task):
                break
            cut = _clip(msgs[at], max(_tokens(msgs[at]) - over() - 20, 150))
            if not keep_task:
                task = cut
            msgs[at] = cut
    return msgs
