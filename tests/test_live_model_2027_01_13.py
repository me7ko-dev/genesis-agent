"""Седемнадесета проба с жив qwen3:4b-instruct (2027-01-01): „добави import os“ удвои целия db.py."""
import pytest

import genesis_skills as gs

DB = ("HOST = 'localhost'\nPASSWORD = os.environ.get('DB_PASSWORD')\n\n\n"
      "def dsn():\n    return f'postgres://app:{PASSWORD}@{HOST}/shop'\n")
SEP = "---GENESIS-REPLACE-WITH---"


@pytest.fixture
def ws(monkeypatch, tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    monkeypatch.setattr(gs, "_WORKSPACE", root)
    monkeypatch.chdir(root)
    return root


def _edit(ws, name, source, old, new):
    (ws / name).write_text(source, encoding="utf-8")
    gs.parse_and_execute_tools(f"[READ_FILE: {name}]")
    gs.parse_and_execute_tools(f"[EDIT_FILE: {name}]\n{old}\n{SEP}\n{new}\n[END_EDIT]")
    return (ws / name).read_text(encoding="utf-8")


def test_the_whole_file_in_place_of_one_line_is_the_whole_file(ws):
    new = "import os\n\n" + DB.strip().replace("\n\n\n", "\n\n")
    assert _edit(ws, "db.py", DB, "HOST = 'localhost'", new).strip() == new


def test_the_same_in_a_plain_list(ws):
    new = "# Покупки\nхляб\nмляко\nсирене\nкафе"
    assert _edit(ws, "todo.txt", "хляб\nмляко\nсирене\n", "хляб", new).strip() == new


@pytest.mark.parametrize("old, new", [
    ("HOST = 'localhost'", "import os\n\nHOST = 'db1'"),
    ("PASSWORD = os.environ.get('DB_PASSWORD')", "PASSWORD = os.environ.get('DB_PASSWORD')\nPORT = 5432"),
    ("HOST = 'localhost'", "HOST = 'localhost'\n\n\ndef dsn():\n    return 1")])
def test_a_partial_edit_stays_partial(ws, old, new):
    assert _edit(ws, "db.py", DB, old, new) == DB.replace(old, new)
