"""Текстът, докато пристига, без суровите извиквания (2026-12-31).

Модел на текстови тагове пишеше в Desktop `<tool_call>{…}` или целия файл от
WRITE_FILE дума по дума, а крайният отговор (genesis_skills.spoken_text) после
ги махаше. Филтърът спира пред първото извикване извън код; каквото е задържал
напразно, идва с крайния отговор.
"""
from __future__ import annotations

import re
from collections.abc import Callable

_NAMES = ("READ_FILE|LIST_DIR|GLOB|SEARCH_CODE|RUN_CMD|RUN_BG|BG_OUTPUT|BG_KILL|WEB_SEARCH|WEB_FETCH|"
          "ASK_USER|EXPLORE|TODO_WRITE|WRITE_FILE|EDIT_FILE|USE_SKILL|MCP|AGENT|BROWSE|DELEGATE|REMEMBER|RESEARCH")
_OPEN_RE = re.compile(
    rf"\[(?ai:(?:{_NAMES}|[A-Z]+(?:_[A-Z]+)+):|(?:REPO_MAP|TASK_LIST|BROWSER_READ|TOOL_CALLS)\])"
    r"|<(?:tool_call|function_calls|invoke|function=)|<[|｜]|\*\*\* Begin Patch")
# Краят може да е начало на таг: `[READ_F`, `<tool_c`, `*** Beg`.
_MAYBE_RE = re.compile(r"(?:\[[A-Za-z_]{0,24}|<[a-z_]{0,14}|\*{1,3}(?: [A-Za-z ]{0,10})?)\Z")
# Целият отговор е JSON извикване, и началото, от което още не личи.
_JSON_RE = re.compile(r'\s*(?:```(?:json)?\s*)?\{\s*"(?:name|tool|tool_name)"')
_MAYBE_JSON_RE = re.compile(r'\s*(?:`{0,2}|```(?:j|js|jso|json)?\s*)(?:\{\s*(?:"[a-z_]{0,9})?)?')
_TICKS_RE = re.compile(r"`+")


class LiveText:
    """Обвива приемника на stream_deltas: `(text, start)` навътре и навън."""

    def __init__(self, sink: Callable[[str, bool], None]) -> None:
        self._sink = sink
        self._reset()

    def _reset(self) -> None:
        self._text = ""
        self._at = 0            # дотук е разчетено
        self._shown = 0
        self._fence = 0         # ширина на отворената ``` ограда
        self._held = False
        self._started = False

    def __call__(self, text: str, start: bool = False) -> None:
        if start:
            self._reset()
        if self._held:
            return
        self._text += text
        upto = self._scan()
        chunk = self._text[self._shown:upto]
        # Само празни редове пред извикване не са балон.
        if chunk and (self._started or chunk.strip()):
            self._shown = upto
            first, self._started = not self._started, True
            self._sink(chunk, first)

    def _scan(self) -> int:
        """Докъде може да се покаже."""
        text = self._text
        if not self._at:
            self._held = bool(_JSON_RE.match(text))
            if self._held or _MAYBE_JSON_RE.fullmatch(text):
                return 0
        while True:
            if self._fence:
                close = re.compile(rf"^[ \t]*`{{{self._fence},}}[ \t]*\r?\n", re.MULTILINE).search(text, self._at)
                if close is None:
                    self._at = max(self._at, text.rfind("\n") + 1)
                    return len(text)
                self._at, self._fence = close.end(), 0
                continue
            tick, call = _TICKS_RE.search(text, self._at), _OPEN_RE.search(text, self._at)
            if call and (tick is None or call.start() < tick.start()):
                self._held = True
                return call.start()
            if tick is None:
                maybe = _MAYBE_RE.search(text, self._at)
                self._at = maybe.start() if maybe else len(text)
                return self._at
            line_end = text.find("\n", tick.end())
            width = len(tick[0])
            opens = width >= 3 and not text[text.rfind("\n", 0, tick.start()) + 1:tick.start()].strip(" \t")
            if opens and line_end >= 0 and "`" not in text[tick.end():line_end]:
                self._at, self._fence = line_end + 1, width
                continue
            close = next((c for c in _TICKS_RE.finditer(text, tick.end(), line_end if line_end >= 0 else len(text))
                          if len(c[0]) == width and c.end() < len(text)), None)
            if close:
                self._at = close.end()
            elif line_end >= 0:
                self._at = tick.end()       # незатворен ` не крие нищо
            else:
                self._at = tick.start()     # още не се знае дали е код
                return self._at
