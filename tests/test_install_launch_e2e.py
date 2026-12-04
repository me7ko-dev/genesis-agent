"""Offline regression for the terminal's install → launch → verify workflow."""
from __future__ import annotations

import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from fake_openai_provider import FakeProvider

APP = """\
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from genesis_fixture_dep import STATUS

class App(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/health":
            self.send_error(404)
            return
        body = json.dumps({"status": STATUS}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

with HTTPServer(("127.0.0.1", 0), App) as server:
    port_file = Path("health-port.tmp")
    port_file.write_text(str(server.server_port), encoding="utf-8")
    port_file.replace("health-port")
    server.serve_forever()
"""

CHECK = """\
import json
import time
import unittest
from pathlib import Path
from urllib.request import build_opener, ProxyHandler

class HealthTest(unittest.TestCase):
    def test_application_health(self):
        deadline = time.monotonic() + 5
        port_file = Path("health-port")
        while not port_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        port = int(port_file.read_text(encoding="utf-8"))
        opener = build_opener(ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/health", timeout=2) as reply:
            self.assertEqual(reply.status, 200)
            self.assertEqual(json.load(reply), {"status": "ready"})
"""


def _fixture_wheel(work: Path, health: str) -> str:
    """A local wheel, not importable until installed. No index or build tool."""
    version = "genesis_fixture_dep-1.0"
    name = f"{version}-py3-none-any.whl"
    info = f"{version}.dist-info"
    files = {
        "genesis_fixture_dep.py": f"STATUS = {health!r}\n",
        f"{info}/METADATA": "Metadata-Version: 2.1\nName: genesis-fixture-dep\nVersion: 1.0\n",
        f"{info}/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    files[f"{info}/RECORD"] = "".join(f"{p},,\n" for p in (*files, f"{info}/RECORD"))
    with zipfile.ZipFile(work / name, "w") as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    return name


@pytest.mark.parametrize(("health", "approve"), [("ready", True), ("degraded", True), ("ready", False)],
                         ids=["healthy", "wrong-response", "installation-declined"])
def test_install_launch_verify_in_clean_workspace(tmp_path: Path, health: str, approve: bool) -> None:
    repo = Path(__file__).resolve().parents[1]
    work = tmp_path / "work"
    work.mkdir()
    wheel = _fixture_wheel(work, health)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("GENESIS_", "PIP_"))
           and not any(w in k for w in ("KEY", "TOKEN", "SECRET"))}
    for name in ("HOME", "DATA_DIR", "SANDBOX_DIR", "MEMORY_DIR", "HISTORY_DIR"):
        folder = tmp_path / name.lower()
        folder.mkdir()
        env["GENESIS_" + name] = str(folder)
    env.update(PYTHONPATH=str(repo), GENESIS_WORKSPACE=str(work), GENESIS_NO_PROJECT_ENV="1",
               GENESIS_ACCEPTANCE="0", PYTHONUTF8="1", GROQ_API_KEY="fake",
               PIP_NO_INDEX="1", PIP_CONFIG_FILE=os.devnull, COLUMNS="220")
    vpy = ".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python"
    def command(value: str) -> dict:
        return {"name": "RUN_CMD", "arguments": {"command": value}}

    steps = [
        {"name": "WRITE_FILE", "arguments": {"path": "app.py", "content": APP}},
        {"name": "WRITE_FILE", "arguments": {"path": "test_health.py", "content": CHECK}},
        command(f'"{sys.executable}" -m venv .venv'),
        command(f"{vpy} -m pip install --no-index --no-deps ./{wheel}"),
        command(f"{vpy} -m py_compile app.py"),
        {"name": "RUN_CMD", "arguments": {"command": f"{vpy} app.py", "background": True}},
        command(f"{vpy} -m unittest -v test_health"),
        {"name": "BG_KILL", "arguments": {"id": "bg1"}},
    ]
    if not approve:
        steps = steps[:4]
    answer = "y" if approve else "n"
    with FakeProvider([[step] for step in steps], final="Проверката приключи.") as provider:
        result = subprocess.run(
            [sys.executable, "-m", "genesis_agent.cli"],
            cwd=work, input=("Напиши локално приложение, инсталирай зависимостта и провери /health.\n"
                             f"{answer}\n/report\nизход\n"),
            env={**env, "GENESIS_MODEL_GATEWAY": provider.url},
            text=True, encoding="utf-8", errors="replace", timeout=80, capture_output=True, check=False,
        )
    trace = result.stdout + "\n" + result.stderr
    assert result.returncode == 0, trace
    if not approve:
        assert "[SANDBOX DECLINED]" in trace, trace
        assert "Инсталация: не е потвърдена в този ход" in trace, trace
        assert "Няма потвърдено тестово пускане" in trace, trace
        assert not (work / "health-port").exists()
        return
    assert "Инсталация: командата завърши с код 0." in trace, trace
    assert "Компилация: командата завърши с код 0." in trace, trace
    assert "пуснато във фона; готовността не е проверена" in trace, trace
    assert "Successfully installed genesis-fixture-dep-1.0" in trace, trace
    assert (work / "health-port").is_file(), trace
    assert "[BG_KILL: bg1] ■ спряна" in trace, trace
    expected = "минало" if health == "ready" else "неуспех (1)"
    assert f"Последни разпознати тестови пускания: {expected}" in trace, trace
    if health != "ready":
        assert "FAILED (failures=1)" in trace, trace
