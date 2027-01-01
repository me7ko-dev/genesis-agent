"""Поискан комит: готови команди преди хода и проверка по самото хранилище след него.

Жив qwen3:4b, 2027-01-01: „Направи комит на промените“ → git status, log и diff, после
„Комитът е изпълнен“ — без git commit. claim_check гледа думите и познаваше само
„направих комит“; тук се гледа HEAD, затова формулировката няма значение."""
from __future__ import annotations

import re
from pathlib import Path

WARNING = "⚠ Поисканият комит го няма"
_WORD = r"(?:ком+ит|къмит|commit)"
_ASKS = re.compile(
    rf"(?<!не )(?<!не го )\b(?:(?:направи|пусни|make|create)\s+(?:\w+\s+){{0,2}}?{_WORD}\b"
    rf"(?!\s*(?:съобщени|message))|(?:ком+ит|къмит|commit-?)ни\b|commit\s+(?:it|this|the|my|all|changes)\b)",
    re.IGNORECASE)
# Отговорът сам казва, че комит няма. „Няма промени“ не е сред тях: missing() вече е
# видял промени, а моделът го твърдеше, без да е пуснал git (2 от 2).
_ADMITS = re.compile(r"\bне\s+(?:успях|можах|мога|беше|е|го|направих|съм)\b(?!\s+нуж)|отказ|неуспеш|няма\s+комит|❌|"
                     r"\b(?:cannot|can't|unable|failed|did\s*n[o']t)\b", re.IGNORECASE)

_NO_CHANGES = re.compile(r"\bняма\s+(?:\w+\s+)?промени|\b(?:no\s+changes|nothing\s+to\s+commit)\b", re.IGNORECASE)


def asks_commit(request: str) -> bool:
    return bool(_ASKS.search(request or ""))


class CommitCheck:
    def __init__(self, request: str, root: Path) -> None:
        self._root = root
        self._nudged = False
        self._asked = asks_commit(request) and (root / ".git").exists()
        self._head = self._git("rev-parse", "HEAD") if self._asked else ""

    def _git(self, *args: str) -> str:
        from genesis_agent.review import safe_git
        try:
            rc, out = safe_git(self._root, *args, extra=("-c", "core.quotepath=off"), timeout=10)
        except OSError:
            return ""
        return out.rstrip() if rc == 0 else ""

    def _commands(self) -> str:
        from genesis_agent import sandbox
        names = [ln[3:].split(" -> ")[-1] for ln in self._git("status", "--porcelain").splitlines()]
        names = [n for n in names if not sandbox.file_secret_reason(self._root / n)]
        # Чуждо име (интервали, кавички) или дълъг списък — без готов ред: моделът избира.
        ready = 0 < len(names) <= 8 and all(re.fullmatch(r"[\w./-]+", n) and n[0] != "-" for n in names)
        return (f"[RUN_CMD: git add {' '.join(names) if ready else '<файловете>'}] и после "
                '[RUN_CMD: git commit -m "<какво е сменено>"]')

    def hint(self) -> str:
        """Преди хода, само за локален модел; "" — не е поискан комит."""
        if not self._asked:
            return ""
        # Самите промени тук („-x = 1 +x = 5“) моделът взе за задача и отказа комита
        # (1 от 2); трите команди наведнъж дадоха измислено съобщение.
        return ("\n\n(Има промени, които не са в git. Първо само [RUN_CMD: git diff HEAD]; щом ги видиш: "
                f"{self._commands()}.)") if self._git("status", "--porcelain") else ""

    def missing(self, reply: str) -> bool:
        """Поискан е, има какво да влезе в него, а HEAD е същият."""
        admits = _ADMITS.search(reply or "") and not _NO_CHANGES.search(reply or "")
        return (self._asked and not admits and self._git("rev-parse", "HEAD") == self._head
                and bool(self._git("status", "--porcelain")))

    def due(self, reply: str) -> bool:
        return not self._nudged and self.missing(reply)

    def note(self) -> str:
        self._nudged = True
        return (f"[Система]: Поискан е комит, а в хранилището нов комит няма. Направи го СЕГА: {self._commands()}. "
                "Ако не бива да се прави, кажи защо.")
