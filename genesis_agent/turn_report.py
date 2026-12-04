"""Локален отчет за последния работен ход. Не пази промптове, команди или изход."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from genesis_agent import claim_check, execution_evidence, paths
from genesis_agent.sandbox import file_secret_reason

log = logging.getLogger(__name__)
_CATEGORIES = ("created", "edited", "deleted")
_MAX_FILES = 80
_MAX_BYTES = 100_000
_STOP_LABELS = {
    "cancel": "Спрян от оператора", "error": "Завършил с грешка",
    "ask": "Чака отговор от оператора", "cap": "Достигнат лимит",
    "spin": "Спрян заради повтаряне",
}


def _location(workspace: Path) -> Path:
    key = hashlib.sha256(os.fsencode(os.path.normcase(workspace.resolve()))).hexdigest()
    return paths.GENESIS_HOME / "turn-reports" / (key + ".json")


def _files(workspace: Path, changes: dict[str, list[str]]) -> tuple[dict[str, list[str]], bool]:
    out: dict[str, list[str]] = {kind: [] for kind in _CATEGORIES}
    allow = _MAX_FILES
    omitted = False
    root = workspace.resolve()
    for kind in _CATEGORIES:
        for raw in changes.get(kind, []):
            path = Path(raw)
            try:
                rel = path.relative_to(root).as_posix()
                if (not path.resolve().is_relative_to(root) or file_secret_reason(path)
                        or file_secret_reason(path.resolve()) or not rel.isprintable()
                        or len(rel) > 400 or not allow):
                    omitted = True
                    continue
            except (OSError, ValueError, RuntimeError):
                omitted = True
                continue
            out[kind].append(rel)
            allow -= 1
    return out, omitted


def _checks(executed: list[tuple[str, str]]) -> tuple[list[int], bool]:
    codes: list[int] = []
    later_operation = False
    for name, args in executed:
        if claim_check._is_test_entry((name, args)):
            codes.append(claim_check._failed_rc((name, args))[1])
            later_operation = False
        elif codes and name.upper() in {"RUN_CMD", "RUN_BG", "WRITE_FILE", "EDIT_FILE",
                                         "CREATE_FILE", "AGENT", "RUN_SKILL", "APPLY_PATCH"}:
            # След теста друга команда или запис може да е сменил кода.
            later_operation = True
    return codes[-50:], later_operation


def save(workspace: Path, changes: dict[str, list[str]], executed: list[tuple[str, str]],
         stopped_for: str, *, incomplete_file_tracking: bool = False,
         operations: list[execution_evidence.Outcome] | None = None) -> None:
    try:
        files, omitted = _files(workspace, changes)
        codes, later = _checks(executed)
        if not (any(files.values()) or omitted or incomplete_file_tracking or codes or stopped_for or operations):
            return  # обикновен чат не изтрива последния работен отчет
        data = {"version": 1, "when": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "stop": stopped_for if stopped_for in _STOP_LABELS else "",
                "files": files, "files_incomplete": omitted or incomplete_file_tracking,
                "test_codes": codes, "after_test_operation": later,
                "operations": (operations or [])[-36:]}
        if codes:
            from genesis_agent.report_revision import snapshot
            data["revision"] = snapshot(workspace, [p for group in files.values() for p in group])
        target = _location(workspace)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent,
                                         delete=False) as out:
            tmp = Path(out.name)
            try:
                json.dump(data, out, ensure_ascii=False)
                out.close()
                tmp.replace(target)
            finally:
                tmp.unlink(missing_ok=True)
    except (OSError, ValueError, RuntimeError):
        log.debug("работният отчет не се записа", exc_info=True)


def read(workspace: Path) -> dict[str, Any] | None:
    try:
        with _location(workspace).open(encoding="utf-8") as file:
            data: Any = json.loads(file.read(_MAX_BYTES))
        if (not isinstance(data, dict) or data.get("version") != 1
                or not isinstance(data.get("files"), dict)
                or not isinstance(data.get("test_codes"), list)
                or not all(type(code) is int for code in data["test_codes"])):
            return None
        return data
    except (OSError, ValueError, RuntimeError):
        return None


def render(workspace: Path) -> str:
    data = read(workspace)
    if data is None:
        return "Няма запазен работен отчет за тази папка."
    label = _STOP_LABELS.get(str(data.get("stop")), "Ходът приключи")
    when = data.get("when")
    lines = [f"Последен работен отчет · {when} · {label}"]
    for kind, title in zip(_CATEGORIES, ("Създадени", "Променени", "Изтрити")):
        values = data["files"].get(kind, [])
        if isinstance(values, list):
            shown = [v for v in values if isinstance(v, str) and v.isprintable()]
            if shown:
                lines.append(f"{title}: {', '.join(shown)}")
    if data.get("files_incomplete"):
        lines.append("Списъкът с файлове е непълен.")
    else:
        lines.append("Само проследените промени в проекта са включени.")
    if "operations" in data:
        lines.extend(execution_evidence.lines(data["operations"]))
    codes = data["test_codes"]
    if codes:
        lines.append("Последни разпознати тестови пускания: " +
                     ", ".join("минало" if rc == 0 else
                               "прекъснато/неприключило" if rc < 0 else f"неуспех ({rc})"
                               for rc in codes))
        if data.get("after_test_operation"):
            lines.append("След последния тест е имало друга операция; крайното състояние не е потвърдено.")
        from genesis_agent.report_revision import state
        lines.append(state(workspace, data))
    else:
        lines.append("Няма потвърдено тестово пускане в този ход.")
    return "\n".join(lines)


def resume_note(workspace: Path) -> str:
    """Само информация: не зарежда инструкции в промпта и не пуска тестове."""
    data = read(workspace)
    if not data:
        return ""
    codes = data["test_codes"]
    if not codes:
        return "Има предишен работен отчет (/report), но без потвърдено тестово пускане."
    from genesis_agent.report_revision import state
    last = ("преминал" if codes[-1] == 0 else
            "прекъснат" if codes[-1] < 0 else f"неуспешен ({codes[-1]})")
    return f"Последен отчет за проекта (/report): последният тест е {last}. {state(workspace, data)}"
