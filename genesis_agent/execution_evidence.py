"""Доказателства от пускача за /report, без аргументи или изход в записа."""
from __future__ import annotations

import re
import shlex
from typing import TypeAlias

from genesis_agent import claim_check

# При недвусмислена команда кодът е на самата операция. При shell верига
# не приемаме кода на последната команда за успех на първата.
_COMPLEX = re.compile(r"[\r\n;&|<>\x60]|\$\(|\|\|")
_HEADER = re.compile(r"\[RUN_CMD: ([^\r\n]+)\]  \(rc=(-?\d+|None)\)")
_BG = re.compile(r"\[RUN_BG: ([^\r\n]+)\] ▶ пуснато във фона като [A-Za-z0-9_-]+\.")
_PYTHON = re.compile(r"(?:python(?:\d+(?:\.\d+)?)?|py)$")
_OPERATION_LABELS = {
    "install": "Инсталация",
    "build": "Компилация",
    "run": "Пробно изпълнение",
}
Outcome: TypeAlias = tuple[str, str, int | None]


def _kind(command: str) -> str | None:
    if _COMPLEX.search(command):
        return None
    try:
        # posix=False пази обратните наклонени черти в Windows пътища.
        args = [s.strip("\"'").lower() for s in shlex.split(command, posix=False)]
    except ValueError:
        return None
    if not args:
        return None
    app = re.split(r"[/\\]", args[0])[-1].removesuffix(".exe").removesuffix(".cmd")
    rest = args[1:]
    if not rest or any(t.split("=", 1)[0] in {"--help", "-h", "--version", "--dry-run",
                                               "--help-full", "/?", "-help", "--whatif", "--pretend",
                                               "--lockfile-only", "--package-lock-only"} for t in rest):
        return None
    if _PYTHON.fullmatch(app) and rest[:3] == ["-m", "pip", "install"]:
        return "install"
    if (app in {"pip", "pip3", "pipx", "winget", "choco", "scoop", "brew", "npm", "pnpm", "yarn", "bun"}
            and (rest[0] == "install" or app == "npm" and rest[0] == "ci")):
        return "install"
    if app == "uv" and (rest[0] == "sync" or rest[:2] == ["pip", "install"]):
        return "install"
    if (_PYTHON.fullmatch(app) and rest[:2] in (["-m", "build"], ["-m", "compileall"], ["-m", "py_compile"])):
        return "build"
    if (app in {"cargo", "go", "dotnet", "uv"} and rest[0] == "build"
            or app == "cmake" and rest[0] == "--build"):
        return "build"
    if app in {"npm", "pnpm", "yarn", "bun"}:
        script = rest[1:2] if rest[0] == "run" else rest[:1]
        if script == ["build"]:
            return "build"
        if script in (["start"], ["dev"], ["serve"], ["preview"]):
            return "run"
    if (app in {"cargo", "go", "dotnet"} and rest[0] == "run"
            or app in {"node", "deno", "bun"} and rest[0].endswith((".js", ".cjs", ".mjs", ".ts"))
            or _PYTHON.fullmatch(app) and (rest[0].endswith(".py")
                                         or rest[:2] in (["-m", "uvicorn"], ["-m", "http.server"]))):
        return None if claim_check.is_test_run(command) else "run"
    if app in {"uvicorn", "gunicorn"} and not rest[0].startswith("-"):
        return "run"
    return None


def observe(tool: str, result: str) -> Outcome | None:
    """Само разпознат резултат от пускача. Пуснато ≠ готово за работа."""
    if tool not in {"RUN_CMD", "RUN_BG"}:
        return None
    head = result.split("\n", 1)[0].rstrip("\r")
    m = _HEADER.fullmatch(head) if tool == "RUN_CMD" else None
    if m:
        command, rc_text = m.groups()
        kind = _kind(command)
        if not kind:
            return None
        entry = claim_check.counts_as_executed("RUN_CMD", "", result)
        if entry is None:
            return None
        rc = None if rc_text == "None" else claim_check._failed_rc(entry)[1]
        if kind == "install" and rc == 0 and result.partition("\n")[2].startswith("Вече е инсталирано ("):
            return kind, "present", rc
        return kind, "exited" if rc is not None else "interrupted", rc
    bg = _BG.match(head)
    if bg and _kind(bg.group(1)) == "run":
        return "run", "background", None
    return None


def lines(raw: object) -> list[str]:
    groups: dict[str, list[str]] = {k: [] for k in _OPERATION_LABELS}
    if not isinstance(raw, list):
        return []
    for row in raw[-36:]:
        if not isinstance(row, (list, tuple)) or len(row) != 3:
            continue
        kind, state, rc = row
        if not isinstance(kind, str) or kind not in groups:
            continue
        if state == "present" and kind == "install" and rc == 0:
            entry = "вече налична; не е преинсталирано"
        elif state == "background" and kind == "run" and rc is None:
            entry = "пуснато във фона; готовността не е проверена"
        elif state == "interrupted" and rc is None:
            entry = "неприключило"
        elif state == "exited" and type(rc) is int:
            if rc == 0:
                entry = ("командата завърши с код 0; готовността не е проверена"
                         if kind == "run" else "командата завърши с код 0")
            else:
                entry = f"командата не успя (код {rc})"
        else:
            continue
        groups[kind].append(entry)
    return [f"{title}: {'; '.join(groups[kind]) if groups[kind] else 'не е потвърдена в този ход'}."
            for kind, title in _OPERATION_LABELS.items()]
