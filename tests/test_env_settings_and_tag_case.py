"""Настройките от .env.example важат и от .env; таг в смесен регистър се
познава и извън главния парсер (2026-12-22, след d303aa3 и 214c0b1)."""
from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import genesis_skills as gs
from genesis_agent import dna, explore, model_router, paths

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    for key in ("GENESIS_STRICT_AUTHORITY", "GENESIS_OPERATOR", "GENESIS_CHAT_ROUTING",
                "GENESIS_BROWSER_VISIBLE", "GENESIS_WORKSPACE", "GENESIS_REQUIRE_VERIFIED",
                "GENESIS_BACKUP_DIR"):
        monkeypatch.delenv(key, raising=False)
    path = tmp_path / "settings.env"
    monkeypatch.setattr(paths, "ENV_FILES", (str(path),))

    def write(text: str) -> None:
        path.write_text(text, encoding="utf-8")
    return write


# ── .env ────────────────────────────────────────────────────────────────────
def test_strict_authority_from_env_file_refuses_strangers(env_file):
    env_file("GENESIS_STRICT_AUTHORITY=1\nGENESIS_OPERATOR=metko\n")
    with pytest.raises(dna.GenesisDNAError):
        dna.assert_operator_if_strict("someone-else")
    dna.assert_operator_if_strict("metko")


def test_strict_authority_from_env_file_fails_closed_without_operator(env_file):
    env_file("GENESIS_STRICT_AUTHORITY=1\nGENESIS_OPERATOR=\n")
    with pytest.raises(dna.GenesisDNAError):
        dna.assert_operator_if_strict("metko")


def test_real_environment_wins_even_when_empty(env_file, monkeypatch):
    env_file("GENESIS_STRICT_AUTHORITY=1\nGENESIS_OPERATOR=metko\n")
    monkeypatch.setenv("GENESIS_OPERATOR", "ana")
    assert dna.sovereign_operators() == ("ANA",)
    monkeypatch.setenv("GENESIS_STRICT_AUTHORITY", "")
    dna.assert_operator_if_strict("someone-else")


def test_chat_routing_off_from_env_file(env_file):
    ask = [{"role": "user", "content": "какво е рекурсия?"}]
    env_file("")
    assert model_router.is_light_turn(ask)
    env_file("GENESIS_CHAT_ROUTING=0\n")
    assert not model_router.is_light_turn(ask)


def test_workspace_from_env_file_expands_home(env_file, tmp_path, monkeypatch):
    env_file(f"GENESIS_WORKSPACE={tmp_path}\n")
    assert paths.workspace_dir() == tmp_path
    # Шелът разгъва `~` при export; в .env няма кой.
    env_file("GENESIS_WORKSPACE=~/proj\n")
    assert paths.workspace_dir() == Path.home() / "proj"
    monkeypatch.setenv("GENESIS_WORKSPACE", str(tmp_path / "other"))
    assert paths.workspace_dir() == tmp_path / "other"


def test_every_setting_in_env_example_is_read_from_env_file():
    """Документирана в .env.example настройка, четена само от os.environ, не
    прави нищо — и не казва."""
    names = set(re.findall(r"^(?:# )?(GENESIS_\w+)=", (ROOT / ".env.example")
                           .read_text(encoding="utf-8"), re.MULTILINE))
    assert "GENESIS_STRICT_AUTHORITY" in names
    source = "\n".join(p.read_text(encoding="utf-8") for p in
                       [*(ROOT / "genesis_agent").glob("*.py"), *ROOT.glob("genesis_*.py")])
    missing = [n for n in sorted(names)
               if not re.search(rf"(?:get_setting|read_env_files)\(\s*\"{n}\"", source)]
    assert missing == []


# ── смесен регистър ─────────────────────────────────────────────────────────
def _explore(first: str, monkeypatch) -> tuple[str, list]:
    ran: list = []
    monkeypatch.setattr(gs, "dispatch_tool_call", lambda n, a: ran.append((n, a)) or "ok")
    replies = iter([first, "ANSWER"])
    out = explore.explore("q", complete=lambda m, tools=None: SimpleNamespace(
        raw_text=next(replies), tool_calls=None))
    return out, ran


@pytest.mark.parametrize("text, call", [
    ("[List_Dir: src]", ("LIST_DIR", {"path": "src"})),
    ("[read_file: a.py]", ("READ_FILE", {"path": "a.py"})),
    ("[Repo_Map]", ("REPO_MAP", {"path": ""})),
    ("[READ_FILE: app/[id]/page.tsx]", ("READ_FILE", {"path": "app/[id]/page.tsx"})),
])
def test_explorer_runs_mixed_case_tags(text, call, monkeypatch):
    out, ran = _explore(text, monkeypatch)
    assert ran == [call] and "ANSWER" in out


@pytest.mark.parametrize("text", ["Виж [glob](https://docs.python.org) в a.py:3",
                                  "`handlers[glob]` в a.py:3"])
def test_explorer_answer_with_lowercase_word_in_brackets_is_an_answer(text, monkeypatch):
    out, ran = _explore(text, monkeypatch)
    assert ran == [] and text in out


@pytest.mark.parametrize("text", ["[List_Dir: .]", "[run_cmd: ls]", "[Glob: *.py]", "[Repo_Map]",
                                  "[Write_File: a.py]\nx", "[LIST_DIR: .]"])
def test_light_model_asking_for_a_tool_escalates(text):
    assert model_router.light_reply_needs_escalation(text, None)


@pytest.mark.parametrize("text", ["`data[start_idx:]` взима края.", "[glob](https://x.y) търси файлове.",
                                  "[Note: това е важно]", "d[read_only]"])
def test_light_prose_does_not_escalate(text):
    assert not model_router.light_reply_needs_escalation(text, None)


def test_first_tool_tag():
    assert gs.first_tool_tag("Гледам [Run_Cmd: echo ok]") == ("RUN_CMD", "echo ok")
    assert gs.first_tool_tag("[Note: x] после [LIST_DIR: src]") == ("LIST_DIR", "src")
    assert gs.first_tool_tag("само текст [x: 1]") is None
