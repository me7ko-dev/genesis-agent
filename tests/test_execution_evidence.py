from collections import deque

import pytest

from genesis_agent import execution_evidence as evidence
from genesis_agent import turn_report


@pytest.mark.parametrize(("cmd", "rc", "kind", "status"), [
    ("npm ci", "0", "install", "exited"),
    (r'".venv\Scripts\python.exe" -m pip install demo', "0", "install", "exited"),
    ("uv pip install --no-deps demo", "2", "install", "exited"),
    ("winget install Vendor.App", "None", "install", "interrupted"),
    ("npm.cmd run build", "0", "build", "exited"),
    ("python -m py_compile app.py", "0", "build", "exited"),
    ("cargo build", "101", "build", "exited"),
    ("node server.js", "0", "run", "exited"),
    ("python app.py", "1", "run", "exited"),
])
def test_direct_tool_outcomes(cmd, rc, kind, status):
    assert evidence.observe("RUN_CMD", f"[RUN_CMD: {cmd}]  (rc={rc})\nignored-output") == (
        kind, status, None if rc == "None" else int(rc))


@pytest.mark.parametrize("cmd", [
    "echo npm install", "npm install || true", "python app.py &", "npm run build --help",
    "npm install --package-lock-only", "npm run check", "python -m pytest", "python test_app.py",
    "python setup.py > output.txt", "npm start --dry-run",
])
def test_does_not_infer_work_from_shell_output_or_non_execution(cmd):
    assert evidence.observe("RUN_CMD", f"[RUN_CMD: {cmd}]  (rc=0)\nWorks!") is None


def test_rejects_missing_header_and_does_not_call_background_ready():
    assert evidence.observe("RUN_CMD", "[RUN_CMD: npm ci]\n[SANDBOX DECLINED]") is None
    assert evidence.observe("READ_FILE", "[RUN_CMD: npm ci]  (rc=0)") is None
    assert evidence.observe("RUN_CMD", "[RUN_CMD: npm ci]\n[RUN_CMD: npm ci]  (rc=0)") is None
    pending = evidence.observe("RUN_BG", "[RUN_BG: npm run dev] ▶ пуснато във фона като bg1.")
    assert pending == ("run", "background", None)
    assert "готовността не е проверена" in " ".join(evidence.lines([pending]))


def test_distinguishes_existing_install_from_new_install():
    result = "[RUN_CMD: python -m pip install pytest]  (rc=0)\nВече е инсталирано (pytest 9)."
    assert evidence.observe("RUN_CMD", result) == ("install", "present", 0)


def test_terminal_persists_results_without_command_arguments_or_tool_stdout(tmp_path, monkeypatch):
    import genesis_skills
    import genesis_terminal_agent as gta
    from genesis_agent import hooks

    monkeypatch.setattr(genesis_skills, "_WORKSPACE", tmp_path)
    monkeypatch.setattr(hooks, "fire", lambda *_: hooks.Outcome())

    def work(messages, user_input, ui, extra, **kwargs):
        ui.tool("RUN_CMD", "[RUN_CMD: npm install --registry=secret-url]  (rc=2)\nsecret-output")
        ui.tool("RUN_CMD", "[RUN_CMD: npm run build]  (rc=0)")
        ui.tool("RUN_CMD", "[RUN_BG: npm run dev] ▶ пуснато във фона като bg1.")
        return messages

    monkeypatch.setattr(gta, "_run_turn_once", work)
    gta.run_turn(deque(), "do not store operator text", gta.RichTurnUI())
    saved = turn_report.read(tmp_path)
    assert saved is not None
    assert saved["operations"] == [["install", "exited", 2], ["build", "exited", 0],
                                   ["run", "background", None]]
    assert "secret-" not in repr(saved) and "do not store" not in repr(saved)
    report = turn_report.render(tmp_path)
    assert "Инсталация: командата не успя (код 2)" in report
    assert "Компилация: командата завърши с код 0" in report
    assert "готовността не е проверена" in report
    assert "Няма потвърдено тестово пускане" in report


def test_real_terminal_reports_install_probe_build_and_run(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    from fake_openai_provider import FakeProvider

    repo = Path(__file__).resolve().parents[1]
    work = tmp_path / "work"
    work.mkdir()
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("GENESIS_") and not any(w in k for w in ("KEY", "TOKEN", "SECRET"))}
    for name in ("HOME", "DATA_DIR", "SANDBOX_DIR", "MEMORY_DIR", "HISTORY_DIR"):
        folder = tmp_path / name.lower()
        folder.mkdir(exist_ok=True)
        env["GENESIS_" + name] = str(folder)
    env.update(PYTHONPATH=str(repo), GENESIS_WORKSPACE=str(work), GENESIS_NO_PROJECT_ENV="1",
               GENESIS_ACCEPTANCE="0", PYTHONUTF8="1", GROQ_API_KEY="fake")
    py = f'"{sys.executable}"'
    steps = [[{"name": "WRITE_FILE", "arguments": {
        "path": "app.py", "content": 'print("installation smoke")\n'}}]]
    steps.extend([[{"name": "RUN_CMD", "arguments": {"command": command}}]
                 for command in (f"{py} -m pip install pytest", f"{py} -m py_compile app.py", f"{py} app.py")])
    with FakeProvider(steps) as provider:
        p = subprocess.run([sys.executable, "-m", "genesis_agent.cli"],
                           cwd=work, input="Напиши и пусни малък локален скрипт.\n/report\nизход\n",
                           env={**env, "GENESIS_MODEL_GATEWAY": provider.url},
                           text=True, encoding="utf-8", errors="replace", timeout=60, capture_output=True, check=False)
    assert p.returncode == 0, p.stderr[-3000:]
    assert "Създадени: app.py" in p.stdout
    assert "Инсталация: вече налична; не е преинсталирано." in p.stdout
    assert "Компилация: командата завърши с код 0." in p.stdout
    assert "Пробно изпълнение: командата завърши с код 0; готовността не е проверена." in p.stdout
