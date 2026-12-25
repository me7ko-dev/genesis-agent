"""Opt-in, outbound-only Agent Radar reports for a single print-mode turn."""
from __future__ import annotations

import json
import sys
import threading
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import requests


def _endpoint(base: str) -> str:
    url = urlsplit(base)
    if (not url.hostname or url.username is not None or url.password is not None
            or url.query or url.fragment or url.path not in ("", "/")
            or "\\" in base or any(c.isspace() for c in base)
            or not (url.scheme == "https" or
                    (url.scheme == "http" and url.hostname in ("127.0.0.1", "::1")))):
        raise ValueError("Invalid Radar endpoint")
    return base.rstrip("/") + "/api/agent/event"


def connect(cwd: Path, plan: bool) -> Radar | None:
    try:
        cfg = json.loads((Path.home() / ".shtab-2" / "config.json").read_text(encoding="utf-8-sig"))
        if not isinstance(cfg, dict) or cfg.get("off"):
            raise ValueError
        token = cfg.get("token")
        if not isinstance(token, str) or not token.strip():
            raise ValueError
        name = cwd.name if cwd != Path.home() else "Начална папка"
        return Radar(_endpoint(str(cfg.get("url", ""))), token, name or "Проект", plan)
    except (OSError, ValueError, RuntimeError):
        print("Щабът 2 е изключен или липсва валидна настройка. Работя без отчет.", file=sys.stderr)
        return None


class Radar:
    """Only numeric observations and fixed labels cross the boundary."""

    def __init__(self, url: str, token: str, project: str, plan: bool):
        self.url = url
        self._token = token
        self.project = project[:80]
        self.sid = "genesis-one-" + uuid.uuid4().hex
        self.mode = "План" if plan else "Задача"
        self.steps = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._heartbeat, daemon=True)

    def _send(self, status: str, text: str, reason: str = "") -> bool:
        task = {"text": "Genesis One · " + text,
                "status": {"working": "in_progress", "waiting": "pending", "done": "completed"}[status]}
        payload = {"sid": self.sid, "project": self.project, "status": status,
                   "tasks": [task], "reason": reason}
        try:
            with requests.Session() as session:
                session.trust_env = False
                headers = {"Authorization": "Bearer " + self._token, "Content-Type": "application/json"}
                with session.post(self.url, data=json.dumps(payload).encode("utf-8"), headers=headers,
                                  timeout=(2, 3), allow_redirects=False, stream=True) as response:
                    return response.status_code == 200 and response.json().get("ok") is True
        except (requests.RequestException, ValueError, AttributeError, OSError):
            return False

    def _heartbeat(self) -> None:
        while not self._stop.wait(30):
            self._send("working", f"{self.mode} · Действия {self.steps}")

    def start(self) -> None:
        if not self._send("working", self.mode):
            print("Щабът 2 не потвърди началото. Продължавам локално.", file=sys.stderr)
        self._thread.start()

    def finish(self, code: int, receipt: dict[str, int | str | None] | None, changes: dict,
               cost: float | None, coverage: dict, seconds: float) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=6)
            if self._thread.is_alive():
                print("Щабът 2 не отговаря. Няма потвърден краен отчет.", file=sys.stderr)
                return
        rc = receipt["exit_code"] if receipt else None
        pytest = "няма данни" if not receipt else "незавършен" if rc is None else (
            "няма тестове" if rc == 5 else f"код {rc}")
        reason = {3: "Genesis има въпрос. Виж терминала.", 130: "Задачата е прекъсната."}.get(
            code, "Грешка при изпълнение. Виж терминала." if code else "")
        if not reason and receipt and rc != 0:
            reason = "Провери последния pytest в терминала."
        files = "/".join(str(len(changes[k])) for k in ("created", "edited", "deleted"))
        amount = "неизвестно" if cost is None else f"${cost:.6g}"
        summary = (f"{self.mode} {round(seconds)} сек · Действия {self.steps} · Файлове {files} · "
                   f"pytest {pytest} · Известно {amount} ({coverage['with_cost']}/{coverage['recorded_entries']})")
        if not self._send("waiting" if reason else "done", summary, reason):
            print("Щабът 2 не потвърди крайния отчет.", file=sys.stderr)
        print("Genesis One · " + summary, file=sys.stderr)
