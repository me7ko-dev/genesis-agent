"""„Преименувай X на Y навсякъде“: къде още стои старото име.

Жив qwen3:4b, 2027-01-01: ключът user_name беше сменен в settings.json, app.py
остана с `cfg['user_name']` и гърмеше, а отговорът беше „успешно изпълнена“.
Файловете се гледат, не думите: преди хода — къде е името, след него — къде още е."""
from __future__ import annotations

import os
import re
from pathlib import Path

WARNING = "⚠ Преименуването не е довършено"
_KIND = (r"(?:функци\w*|клас\w*|ключ\w*|променлив\w*|метод\w*|констант\w*|пол(?:е|ето)|колон\w*|параметър\w*|"
         r"the|function|class|key|variable|method|constant|field|column|parameter)")
_ASK = re.compile(
    rf"\b(?:преименувай|прекръсти|rename)\s+(?P<kind>(?:{_KIND}\s+){{0,2}})(?P<q>[`'\"„“]?)(?P<old>[A-Za-z_]\w*)(?![\w.]*[./]\w)"
    r"[`'\"“”]?(?:\(\))?\s+(?:от\s+\S+\s+|(?:във|в)\s+\S+\s+|in\s+\S+\s+)?(?:на|to)\s+[`'\"„“]?(?P<new>[A-Za-z_]\w*)(?![\w.]*[./]\w)",
    re.IGNORECASE)
_EVERYWHERE = re.compile(r"\b(?:навсякъде|всички\s+места|където|everywhere|all\s+(?:uses|usages|references))\b", re.IGNORECASE)
_ONLY = re.compile(r"\b(?:само|единствено|only)\b", re.IGNORECASE)
_MAX_FILES, _MAX_BYTES = 2000, 300_000


def _places(name: str, root: Path) -> dict[str, list[str]]:
    """файл → редовете с цялата дума; тайни, зависимости и големи файлове — не."""
    from genesis_agent import sandbox
    from genesis_skills import _SKIP_DIRS
    word, seen = re.compile(rf"\b{re.escape(name)}\b"), 0
    found: dict[str, list[str]] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS and not d.startswith("."))
        for file in sorted(filenames):
            path = Path(dirpath) / file
            seen += 1
            if seen > _MAX_FILES:
                return found
            try:
                if path.is_symlink() or not path.is_file() or path.stat().st_size > _MAX_BYTES \
                        or sandbox.file_secret_reason(path):
                    continue
                text = path.read_text(encoding="utf-8")
            except (OSError, ValueError):
                continue
            lines = [f"ред {i}: {ln.strip()[:120]}" for i, ln in enumerate(text.splitlines(), 1) if word.search(ln)]
            if lines:
                found[path.relative_to(root).as_posix()] = lines
    return found


class RenameCheck:
    def __init__(self, request: str, root: Path) -> None:
        self._root, self._nudged = root, False
        self.old = self.new = ""
        m = _ASK.search(request or "")
        if not m or _ONLY.search(request) or m["old"] == m["new"]:
            return
        # `name` и `total` без „функцията“ отпред са и обикновени думи.
        if not (m["kind"] or m["q"] or re.search(r"_|\d|[a-z][A-Z]", m["old"])):
            return
        self._sure = bool(_EVERYWHERE.search(request) and re.search(r"_|\d|[a-z][A-Z]", m["old"]))
        self._before = _places(m["old"], root)
        if self._before:
            self.old, self.new = m["old"], m["new"]

    def hint(self) -> str:
        """Преди хода, само за локален модел; "" — няма преименуване или е в един файл."""
        if not self.old or not 1 < len(self._before) <= 12:
            return ""
        return f"\n\n({self.old} стои в {', '.join(self._before)} — смени го във всеки от тях.)"

    def left(self) -> dict[str, list[str]]:
        """Старото име, след като новото вече е влязло някъде (иначе нищо не е започнато)."""
        if not self.old or not _places(self.new, self._root):
            return {}
        return {f: lines for f, lines in _places(self.old, self._root).items() if f in self._before}

    def due(self) -> bool:
        return not self._nudged and bool(self.left())

    def note(self) -> str:
        self._nudged = True
        where = "\n".join(f"{f} — {'; '.join(lines[:5])}" for f, lines in list(self.left().items())[:8])
        return (f"[Система]: {self.old} е сменено на {self.new}, но още стои тук:\n{where}\nСмени го и там СЕГА "
                "с EDIT_FILE. Ако някое от тях е друго нещо със същото име, остави го и го кажи.")

    def warning(self) -> str:
        """За човека накрая; започва с WARNING (неуспех) само при „навсякъде“ и име, което не е обща дума."""
        if not (left := self.left()):
            return ""
        return f"{WARNING if self._sure else '⚠ Старото име още се среща'}: {self.old} в {', '.join(list(left)[:8])}"
