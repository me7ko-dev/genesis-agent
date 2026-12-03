"""Идентичност на провереното работно копие, без съдържание в отчета."""
from __future__ import annotations

import hashlib
import os
import stat
import subprocess
from pathlib import Path
from typing import Any

from genesis_agent.mentions import secret_reason
from genesis_agent.sandbox import file_secret_reason

_MAX_PATHS = 100
_MAX_CONTENT = 8 * 1024 * 1024


def _git(root: Path, *args: str) -> bytes:
    # Не ползваме Git среда за друго хранилище, нито обновяваме индекса
    # при четене на статус. Няма достъп до мрежата.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    return subprocess.run(["git", "-C", str(root), *args], env=env, check=True,
                          capture_output=True, timeout=2).stdout


def snapshot(workspace: Path, extra_paths: list[str]) -> dict[str, str] | None:
    try:
        root = workspace.resolve()
        top = Path(os.fsdecode(_git(root, "rev-parse", "--show-toplevel").rstrip(b"\r\n"))).resolve()
        if top != root:
            return None  # Не четем файлове извън зададената работна папка.
        head = _git(root, "rev-parse", "--verify", "HEAD").strip().decode("ascii")
        if len(head) not in (40, 64):
            return None
        status = _git(root, "status", "--porcelain=v1", "--no-renames", "--untracked-files=no", "-z")
        dirty = [os.fsdecode(row[3:]) for row in status.split(b"\0") if row]
        names = sorted(set(dirty) | set(extra_paths))
        if len(names) > _MAX_PATHS:
            return None
        index = _git(root, "diff", "--cached", "--raw", "--no-abbrev", "--no-renames", "-z", head, "--")
        digest = hashlib.sha256(status + b"\0" + index)
        budget = _MAX_CONTENT
        for name in names:
            rel = Path(name)
            if rel.is_absolute() or ".." in rel.parts:
                return None
            file = root / rel
            if (not file.resolve().is_relative_to(root) or file_secret_reason(file) or secret_reason(file)):
                return None
            digest.update(os.fsencode(name) + b"\0")
            try:
                info = file.lstat()
            except FileNotFoundError:
                digest.update(b"missing\0")
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_size > budget:
                return None
            with file.open("rb") as stream:
                raw = stream.read(budget + 1)
            if len(raw) > budget:
                return None
            budget -= len(raw)
            digest.update(str(info.st_mode).encode("ascii") + b"\0" + hashlib.sha256(raw).digest())
        return {"head": head, "fingerprint": digest.hexdigest()}
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return None


def state(workspace: Path, data: dict[str, Any]) -> str:
    saved = data.get("revision")
    if not isinstance(saved, dict) or not isinstance(saved.get("head"), str):
        return "Не мога да потвърдя, че старите тестове важат за текущия код."
    if data.get("stop") or data.get("after_test_operation") or data.get("files_incomplete"):
        return "Последният тест не потвърждава крайното състояние на предишния ход."
    paths = [p for items in data["files"].values() if isinstance(items, list)
             for p in items if isinstance(p, str)]
    head = saved["head"][:12]
    now = snapshot(workspace, paths)
    if now is None:
        return f"Тестовете са от {head}; текущото състояние не може да се потвърди."
    if now != saved:
        return f"Кодът се е променил след отчета ({head}). Не приемай старите тестове за актуални."
    return f"Комит {head}: проследеният код съвпада с отчета. Не са пускани нови тестове."
