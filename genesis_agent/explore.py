"""
genesis_agent.explore — a read-only sub-agent for questions about the code
(Claude Code's Explore agent).

"Where is the price computed and who calls it?" takes a dozen searches and
reads. Done in the main conversation, every file read stays in its history
and is paid for on every later request. EXPLORE runs that search in a fresh,
separate conversation with only the tools that look (READ_FILE, GLOB,
SEARCH_CODE, REPO_MAP, LIST_DIR) and hands back only the answer, with file
and line references. It cannot write, run commands or explore further
itself — the tools are not offered, and anything else is refused.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Callable
from typing import Any

log = logging.getLogger("genesis.explore")

TOOLS = ("READ_FILE", "GLOB", "SEARCH_CODE", "REPO_MAP", "LIST_DIR")
MAX_ROUNDS = 10
_MAX_ANSWER = 6000
_ANSWER_CUT = ("\n\n… [отрязани {cut} знака от средата на отговора — ако ти трябват, "
               "задай по-тесен въпрос] …\n\n")

PROMPT = """You are a read-only code explorer working for another agent. Answer ONE
question about the project in the workspace by searching and reading the code.

- Use SEARCH_CODE and GLOB to find things, READ_FILE (with offset/limit for big
  files) to confirm them. Several independent tool calls in one round are fine.
- You cannot change anything and you do not need to: no writing, no commands.
- Stop as soon as you can answer. Then reply with the answer only: concrete,
  with `path:line` references for every claim, the relevant snippets kept
  short. Say plainly what you could not find. No preamble, no plan.
- Answer in the language of the question.
- Your ONLY tools are READ_FILE, GLOB, SEARCH_CODE, REPO_MAP and LIST_DIR. Any
  other tool or tag you may see described (RUN_CMD, WRITE_FILE, …) is not
  yours and is ignored."""

# Аргументът носи скоби до две нива (`app/[id]/page.tsx`) — като _SIMPLE_RE.
_BRACKETS = r"\[(?:[^\[\]]|\[[^\[\]]*\])*\]"
_TAG = re.compile(r"\[(READ_FILE|GLOB|SEARCH_CODE|REPO_MAP|LIST_DIR)(?::\s*((?:[^\[\]]|"
                  + _BRACKETS + r")*))?\]", re.IGNORECASE | re.ASCII)
_MAX_CALLS = 8


def _tags(text: str) -> list[re.Match]:
    """Таговете в текста, и в смесен регистър (2026-12-22, като главния парсер
    от 16.12): `[List_Dir: src]` от малък модел ставаше „отговорът“ на EXPLORE
    с 0 прегледа. Гола дума с малки букви (`[glob](адрес)`, `x[glob]`) е текст."""
    return [m for m in _TAG.finditer(text)
            if m[1].isupper() or m[2] or m[1].upper() in ("REPO_MAP", "LIST_DIR")]


def _schemas() -> list[dict]:
    from genesis_agent.tool_schemas import FULL_TOOLS
    return [t for t in FULL_TOOLS if t["function"]["name"] in TOOLS]


def _clip(text: str) -> str:
    try:
        from genesis_agent.budget import clip_for_context
        return clip_for_context(text)
    except Exception:
        log.debug("clip_for_context се провали — режем до 8000 знака", exc_info=True)
        return text[:8000]


def _answer(text: str) -> str:
    # Не `text[:6000]`: краят се губеше мълчаливо и отговорът изглеждаше пълен
    # (одит 2026-10-22, както докладът на AGENT) — без средата и с бележка.
    from genesis_agent.budget import clip_for_context
    return clip_for_context(text, _MAX_ANSWER, notice=_ANSWER_CUT)


def explore(question: str, workspace: str = "", *,
            complete: Callable[..., Any] | None = None,
            max_rounds: int = MAX_ROUNDS) -> str:
    """The answer to `question`, found in a separate read-only conversation."""
    import genesis_skills as gs
    question = question.strip()
    if not question:
        return "[EXPLORE] ❌ Няма въпрос."
    if complete is None:
        from genesis_agent.brain import Brain
        complete = Brain().complete
    system = PROMPT
    try:
        from genesis_agent.agent_core import env_facts
        system += "\n\n" + env_facts(workspace or str(gs._WORKSPACE))
    except Exception:
        log.debug("env_facts не се добави към промпта", exc_info=True)
    messages: list[dict] = [{"role": "system", "content": system},
                            {"role": "user", "content": question}]
    # Какво е „видял“ главният агент не се мени от прочетеното тук: иначе след
    # EXPLORE WRITE_FILE презаписваше файл, който главният никога не е чел
    # (одит 2026-10-08).
    seen_before = set(gs._SEEN_PATHS)
    # Също отпечатъците и видяното отчасти (одит 2026-10-22): иначе диапазон,
    # прочетен тук, допълваше прочетеното от главния до „видян цял“.
    stamps_before, partly_before = dict(gs._SEEN_STAMPS), dict(gs._PARTLY_SEEN)
    try:
        return _loop(question, messages, complete, max_rounds, gs)
    finally:
        gs._SEEN_PATHS.clear()
        gs._SEEN_PATHS.update(seen_before)
        gs._SEEN_STAMPS.clear()
        gs._SEEN_STAMPS.update(stamps_before)
        gs._PARTLY_SEEN.clear()
        gs._PARTLY_SEEN.update(partly_before)


def _loop(question: str, messages: list[dict], complete: Callable[..., Any],
          max_rounds: int, gs: Any) -> str:
    schemas = _schemas()
    reads = 0
    last = ""
    for round_i in range(max_rounds):
        # „Стоп“ на оператора спира и изследователя, както AGENT (bug fix,
        # 2026-10-11). Измерено: след Стоп EXPLORE викаше модела и 10-те рунда.
        if gs._cancelled():
            return (f"[EXPLORE: {question[:80]}] ⏹ Спрян от оператора след {round_i} рунда "
                    f"({reads} прегледа).{' Последно: ' + _answer(last) if last else ''}")
        final = round_i == max_rounds - 1
        if final:  # последният рунд — без инструменти: отговор с каквото е намерено
            # system, за да остане въпросът задачата в request_window (виж agents._loop).
            messages.append({"role": "system", "content":
                             "Стига търсене. Отговори сега с каквото намери (с път:ред)."})
        reply = complete(messages, tools=None if final else schemas)
        text = (getattr(reply, "raw_text", "") or "").strip()
        if text.startswith("Error:"):
            return f"[EXPLORE] ❌ {text[:300]}"
        last = text or last
        if final and not text:
            break
        calls = [] if final else (getattr(reply, "tool_calls", None) or [])
        if calls:
            calls = calls[:_MAX_CALLS]
            messages.append({"role": "assistant", "content": text, "tool_calls": calls})
            for tc in calls:
                fn = tc.get("function") or {}
                name = str(fn.get("name") or "")
                if name in TOOLS:
                    result = gs.dispatch_tool_call(name, fn.get("arguments") or {})
                    reads += 1
                else:
                    result = f"[{name}] ❌ Изследователят само чете: {', '.join(TOOLS)}."
                messages.append({"role": "tool", "tool_call_id": tc.get("id", ""),
                                 "name": name, "content": _clip(result)})
            continue
        from genesis_agent.tool_schemas import blank_thinking, text_tool_calls
        native = [] if final else text_tool_calls(blank_thinking(text))
        if native:      # `<tool_call>{…}</tool_call>` на локален модел (2026-12-23)
            outs = []
            for _s, _e, name, call_args in native[:_MAX_CALLS]:
                if name in TOOLS:
                    outs.append(_clip(gs.dispatch_tool_call(name, call_args)))
                    reads += 1
                else:
                    outs.append(f"[{name}] ❌ Изследователят само чете: {', '.join(TOOLS)}.")
            messages.append({"role": "assistant", "content": text})
            messages.append({"role": "system", "content": "[Резултат]:\n" + "\n\n".join(outs)})
            continue
        tags = [] if final else _tags(blank_thinking(text))
        if tags:
            outs = []
            for m in tags[:_MAX_CALLS]:
                name = m.group(1).upper()
                args = _text_args(name, (m.group(2) or "").strip())
                outs.append(_clip(gs.dispatch_tool_call(name, args)))
                reads += 1
            messages.append({"role": "assistant", "content": text})
            # system „[Резултат]:“ като в agents._loop — иначе budget_history не
            # свива старите и request_window ги взима за задачата (одит 2026-10-22).
            messages.append({"role": "system", "content": "[Резултат]:\n" + "\n\n".join(outs)})
            continue
        answer = _answer(text)
        return f"[EXPLORE: {question[:80]}] ({reads} прегледа)\n{answer}"
    return (f"[EXPLORE: {question[:80]}] спря след {max_rounds} рунда ({reads} прегледа) без "
            f"окончателен отговор. Последно:\n{_answer(last)}")


def _text_args(tool: str, arg: str) -> dict:
    if tool == "SEARCH_CODE":
        return {"pattern": arg}
    if tool == "GLOB":
        return {"pattern": arg}
    if tool == "READ_FILE":
        return {"path": arg}
    if tool == "LIST_DIR":
        return {"path": arg or "."}
    return {"path": arg}
