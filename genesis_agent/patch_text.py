"""`*** Begin Patch` (apply_patch) и unified diff → редакции за нашите инструменти.

GPT моделите редактират така по навик; дотук извикването беше „няма такъв
инструмент“, а diff в EDIT_FILE — „липсва разделителят“ (проба 2026-12-30).
Тук нищо не се пипа на диска: връщат се извиквания на EDIT_FILE/WRITE_FILE,
които минават през обичайните проверки. Номерата на редове в `@@ -1,2 +1,2 @@`
не се ползват — моделите ги бъркат; мястото го намира самият текст.
"""
from __future__ import annotations

import re

_BEGIN = "*** Begin Patch"
_END = "*** End Patch"
_FILE_RE = re.compile(r"\*\*\* (Update|Add|Delete) File: *(.+)")
_PATCH_START_RE = re.compile(r"\s*(?:```\w*[ \t]*\r?\n\s*)?(?:\*\*\* Begin Patch|diff --git |--- [^\n]*\n\+\+\+ |@@)")
# Между файловете в git diff; не носят промяна в съдържанието.
_NOISE = ("diff --git ", "index ", "new file mode ", "old mode ", "new mode ", "similarity index ")


class PatchError(ValueError):
    """Защо пачът не може да се приложи — за модела."""


def looks_like_patch(text: object) -> bool:
    return isinstance(text, str) and bool(_PATCH_START_RE.match(text.replace("\r\n", "\n")))


def _header_path(raw: str) -> str:
    """`a/src/x.py\\t2026-…` → `src/x.py`; "" за /dev/null."""
    path = raw.split("\t")[0].strip().strip('"')
    if path == "/dev/null":
        return ""
    return path[2:] if path[:2] in ("a/", "b/") else path


def _edit(path: str, hunk: list[str]) -> tuple[str, dict]:
    while hunk and not hunk[-1].strip():
        hunk.pop()      # празен ред преди следващия файл, не контекст
    old = [ln[1:] for ln in hunk if ln[:1] in (" ", "-", "")]
    new = [ln[1:] for ln in hunk if ln[:1] in (" ", "+", "")]
    if not any(ln.strip() for ln in old):
        raise PatchError(f"парче за {path} само добавя редове, без ред от файла около тях — "
                         "не е ясно къде. Добави съседни редове с интервал отпред.")
    return "EDIT_FILE", {"path": path, "old": "\n".join(old) + "\n",
                         "new": "\n".join(new) + "\n" if new else ""}


def _same_file(a: str, b: str) -> bool:
    a, b = (p.replace("\\", "/").removeprefix("./") for p in (a, b))
    return a == b or a.endswith("/" + b) or b.endswith("/" + a)


def patch_calls(text: str, path: str = "") -> list[tuple[str, dict]]:
    """[(EDIT_FILE | WRITE_FILE, аргументи)] в реда на пача. `path` — файлът от
    извикването, ако го има. PatchError при всичко неясно: по-добре нищо,
    отколкото половин пач на грешно място."""
    lines = text.replace("\r\n", "\n").strip("\n").split("\n")
    if lines[0].lstrip().startswith("```"):
        lines = lines[1:-1] if lines[-1].strip() == "```" else lines[1:]
    enveloped = lines[0].strip() == _BEGIN
    if enveloped:
        while lines and not lines[-1].strip():
            lines.pop()
        if lines[-1].strip() != _END:
            raise PatchError(f"липсва „{_END}“ — пачът е отрязан.")
        lines = lines[1:-1]

    calls: list[tuple[str, dict]] = []
    target, mode, hunk, seen = path, "edit", [], []  # type: str, str, list[str], list[str]

    def flush() -> None:
        nonlocal hunk
        if mode == "add":
            if any(ln[:1] != "+" for ln in hunk if ln.strip()):
                raise PatchError(f"нов файл {target}: всеки ред трябва да започва с „+“.")
            calls.append(("WRITE_FILE", {"path": target, "new_file": True,
                                         "content": "".join(ln[1:] + "\n" for ln in hunk if ln[:1] == "+")}))
        elif any(ln[:1] in ("+", "-") for ln in hunk):
            if not target:
                raise PatchError("не пише за кой файл е.")
            calls.append(_edit(target, hunk))
        hunk = []

    def start(name: str, new_mode: str) -> None:
        nonlocal target, mode
        if path and not _same_file(path, name):
            raise PatchError(f"извикването е за {path}, а пачът — за {name}.")
        target, mode = path or name, new_mode
        seen.append(name)

    i, open_hunk = 0, not enveloped and lines[0].startswith("@@")
    while i < len(lines):
        line = lines[i]
        i += 1
        header = _FILE_RE.fullmatch(line.rstrip()) if enveloped else None
        if header or line.startswith("diff --git ") or (
                not enveloped and line.startswith("--- ") and i < len(lines) and lines[i].startswith("+++ ")):
            if seen or open_hunk:
                flush()
            open_hunk = False
            mode = "edit"
            if header:
                if header[1] == "Delete":
                    raise PatchError(f"изтриване на {header[2]} не се прави с пач — ползвай RUN_CMD.")
                start(header[2].strip(), "add" if header[1] == "Add" else "edit")
                open_hunk = True
            elif line.startswith("--- "):
                old, new = _header_path(line[4:]), _header_path(lines[i][4:])
                i += 1
                if not new:
                    raise PatchError(f"изтриване на {old} не се прави с пач — ползвай RUN_CMD.")
                if old and old != new:
                    raise PatchError(f"преименуване ({old} → {new}) не се прави с пач — ползвай RUN_CMD.")
                start(new, "edit" if old else "add")
            continue
        if line.startswith(("*** Move to:", "rename from ", "rename to ")):
            raise PatchError("преименуване не се прави с пач — ползвай RUN_CMD.")
        if line.startswith(("*** End of File", "\\ No newline")):
            continue
        if line.startswith("@@"):
            if mode == "edit":
                flush()
            open_hunk = True
            continue
        if not open_hunk:
            if line.strip() and not line.startswith(_NOISE):
                raise PatchError(f"неочакван ред извън парче: „{line[:80]}“.")
            continue
        if line[:1] not in (" ", "+", "-", ""):
            raise PatchError(f"ред без „+“, „-“ или интервал отпред: „{line[:80]}“.")
        hunk.append(line)
    if seen or open_hunk:
        flush()
    if not calls:
        raise PatchError("в него няма промяна.")
    return calls
