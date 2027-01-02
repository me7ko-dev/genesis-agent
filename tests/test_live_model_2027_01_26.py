"""Тридесета проба с жив qwen3:4b (2027-01-02): дописано README без стария ред и JavaScript, търсен в интернет."""
from __future__ import annotations

import pytest

import genesis_skills as gs
from genesis_agent import claim_check, code_check
from genesis_agent.list_check import AddCheck

WAS = "# Сметач\n\nСмята.\n\n## Лиценз\n\nMIT\n"
ASK = "Допиши в README.md как се пуска app.py, с пример."


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "README.md").write_text(WAS, encoding="utf-8")
    return tmp_path


def rewrite(ask, ws, now):
    c = AddCheck(ask, ws)
    gs.parse_and_execute_tools("[READ_FILE: README.md]")
    gs.parse_and_execute_tools(f"[WRITE_FILE: README.md]\n{now}[END_WRITE]")
    return c


def test_the_old_row_comes_back_with_the_new_text(ws):
    c = rewrite(ASK, ws, WAS.replace("Смята.", "Пускане:\n\n```bash\npython3 app.py 1 2\n```"))
    assert "изчезнаха: Смята." in c.wrong()
    gs.parse_and_execute_tools(c.shown("Готово."))
    assert (ws / "README.md").read_text(encoding="utf-8") == WAS.replace("Смята.", "Смята.\n\nПускане:\n\n```bash\npython3 app.py 1 2\n```")
    assert not c.wrong()


@pytest.mark.parametrize("ask, now", [
    (ASK, WAS + "\n## Пускане\n\npython3 app.py 1 2\n"),
    (ASK, WAS.replace("Смята.", "Смята сбор.") + "\npython3 app.py\n"),        # само подобрен ред
    ("Пренапиши README.md по app.py", "# Ново\n"), ("Допиши app.py да чете README.md", "# Ново\n")])
def test_what_is_not_lost(ws, ask, now):
    assert not rewrite(ask, ws, now).wrong()


@pytest.mark.parametrize("name, code, want", [
    ("cart.js", "function total(x) {}\n\nmodule.exports = { total };\n", "const m = require('./cart.js'); console.log(m.total(<вход>))"),
    ("a.js", "exports.sum = (a) => a;\n", "m.sum(<вход>)"), ("main.js", "console.log(1);\n", "[RUN_CMD: node main.js]"),
    ("page.js", "document.title = 'a';\n", ""), ("m.js", "export const a = 1;\n", ""), ("a.ts", "const a = 1;\n", "")])
def test_the_way_to_run_javascript(ws, monkeypatch, name, code, want):
    monkeypatch.setattr(code_check.shutil, "which", lambda _: "node")
    (ws / name).write_text(code, encoding="utf-8")
    command = code_check.node_command([ws / name, ws / "README.md"], ws)
    assert want in command and bool(want) == bool(command)
    claims = [claim_check.Claim("работещ код", "Кодът работи", "пускане на кода (RUN_CMD)")]
    assert (f"например: {command}" in claim_check.nudge_text(claims, command)) == bool(command)
    monkeypatch.setattr(code_check.shutil, "which", lambda _: None)
    assert not code_check.node_command([ws / name], ws)


def test_the_described_program_is_read_first(ws):
    (ws / "app.py").write_text("import sys\n", encoding="utf-8")
    assert "Първо прочети app.py" in claim_check.local_hint(ASK, ws)
    assert "Първо прочети" not in claim_check.local_hint("Допиши в README.md лиценз MIT.", ws)
