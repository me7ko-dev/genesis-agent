"""Трета проба с жив qwen3:4b-instruct (2027-01-01): нова функция в проект, JSON
настройка, гърмящ скрипт, търсене на стойност. Преди: 0 от 3 редакции в срока и
„няма такъв файл“ за нещо, което стои в b/web.py."""
import json

import pytest

import genesis_skills as gs


@pytest.fixture
def ws(monkeypatch, tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    monkeypatch.setattr(gs, "_WORKSPACE", root)
    monkeypatch.chdir(root)
    return root


def _edit(ws, name, src, body, read=True):
    (ws / name).write_text(src, encoding="utf-8", newline="")
    if read:
        gs.parse_and_execute_tools(f"[READ_FILE: {name}]")
    out = gs.parse_and_execute_tools(f"[EDIT_FILE: {name}]\n{body}\n[END_EDIT]")[0]
    return out, (ws / name).read_bytes().decode("utf-8")


CONF = '{\n  "host": "localhost",\n  "port": 8000,\n  "debug": true\n}\n'
SCRIPT = ("import json\n\n\ndef load():\n    return json.load(open('data.json'))\n\n\n"
          "for r in load():\n    print(r['name'], r['sum'] / r['count'])\n")


@pytest.mark.parametrize("name, src, new", [
    ("config.json", CONF, CONF.replace("8000", "9090").replace("true", "false")),
    ("report.py", SCRIPT, SCRIPT.replace(
        "    print(r['name'], r['sum'] / r['count'])",
        "    if r['count'] == 0:\n        print(r['name'], 0)\n    else:\n        print(r['name'], r['sum'] / r['count'])")),
    ("notes.txt", "едно\nдве\nтри\n", "едно\nдве и половина\nтри\n"),
])
def test_the_whole_new_file_through_edit(ws, name, src, new):
    out, text = _edit(ws, name, src, new.rstrip("\n"))
    assert "✓" in out and text == new


def test_json_with_escaped_quotes(ws):
    new = CONF.replace("8000", "9090")
    out, text = _edit(ws, "config.json", CONF, new.replace('"', '\\"').rstrip("\n"))
    assert "✓" in out and text == new
    escaped = new.replace('"', '\\"')
    out = gs.parse_and_execute_tools(f"[WRITE_FILE: b.json]\n{escaped}[END_WRITE]")[0]
    assert "✓" in out and json.loads((ws / "b.json").read_text(encoding="utf-8"))["port"] == 9090
    gs.parse_and_execute_tools('[WRITE_FILE: c.json]\n{"a": "каза \\"да\\""}\n[END_WRITE]')
    assert json.loads((ws / "c.json").read_text(encoding="utf-8")) == {"a": 'каза "да"'}


def test_a_fence_around_a_text_file_is_not_its_content(ws):
    gs.parse_and_execute_tools("[WRITE_FILE: t.txt]\n```\na b\nc d\n```\n[END_WRITE]")
    gs.parse_and_execute_tools("[WRITE_FILE: t.md]\n```\na b\n```\n[END_WRITE]")
    gs.parse_and_execute_tools("[WRITE_FILE: u.txt]\nпример:\n```\na b\n```\n[END_WRITE]")
    assert (ws / "t.txt").read_text(encoding="utf-8").split("\n")[:2] == ["a b", "c d"]
    assert "```" in (ws / "t.md").read_text(encoding="utf-8") and "```" in (ws / "u.txt").read_text(encoding="utf-8")


THREE = "def add(a, b):\n    return a + b\n\n\ndef old(a):\n    return a\n\n\ndef mul(a, b):\n    return a * b\n"


def test_the_same_file_without_a_piece_deletes_it(ws):
    new = THREE.replace("def old(a):\n    return a\n\n\n", "")
    out, text = _edit(ws, "calc.py", THREE, new.rstrip("\n"))
    assert "✓" in out and text == new and "def old(a):" in out
    for part in (THREE[:THREE.index("def mul")], THREE[THREE.index("def old"):]):      # откъс, не файлът
        out, text = _edit(ws, "calc.py", THREE, part.strip("\n"))
        assert "❌" in out and text == THREE


HTML = "<html>\n<body>\n  <h1>Добре дошли</h1>\n  <p>Текст.</p>\n</body>\n</html>\n"


def test_a_line_lost_on_the_way_is_named(ws):
    new = HTML.replace("Добре дошли", "Пекарна").replace("<p>Текст.</p>", '<p><a href="menu.html">Меню</a></p>')
    out, text = _edit(ws, "index.html", HTML, new.rstrip("\n"))
    assert "✓" in out and text == new
    assert "Вече ги няма във файла: <p>Текст.</p>\n" in out       # h1 е сменен, не загубен
    out, _ = _edit(ws, "index.html", HTML, HTML.replace("  <p>", "  <a>Меню</a>\n  <p>").rstrip("\n"))
    assert "✓" in out and "няма във файла" not in out


def _turn(ws, monkeypatch, capsys, request, replies):
    import genesis_terminal_agent as gta
    from genesis_agent import headless
    (ws / "index.html").write_text(HTML, encoding="utf-8")
    asked = []

    def ask(messages, tools=None):
        asked.append(str(messages[-1]["content"]))
        return replies.pop(0), None
    monkeypatch.setattr(gta, "ask_genesis", ask)
    code = headless.run([request, "--output-format", "json"])
    return code, json.loads(capsys.readouterr().out.splitlines()[-1]), asked


WIPED = HTML.replace("Добре дошли", "Пекарна").replace("<p>Текст.</p>", '<a href="menu.html">Меню</a>')


def test_a_lost_line_is_reported_to_the_user(ws, monkeypatch, capsys):
    replies = ["[READ_FILE: index.html]", f"[EDIT_FILE: index.html]\n{WIPED}[END_EDIT]", "Добавих линка."]
    code, out, asked = _turn(ws, monkeypatch, capsys, "смени h1 и добави линк към менюто", replies)
    assert code == 0 and len(asked) == 3
    assert any("index.html: <p>Текст.</p>" in w for w in out["warnings"])


@pytest.mark.parametrize("request_text, answer", [
    ("махни текста и сложи линк", "Готово е."), ("сложи линк към менюто", "Добавих линка и премахнах параграфа.")])
def test_a_wanted_deletion_is_not_questioned(ws, monkeypatch, capsys, request_text, answer):
    replies = ["[READ_FILE: index.html]", f"[EDIT_FILE: index.html]\n{WIPED}[END_EDIT]", answer]
    _code, out, asked = _turn(ws, monkeypatch, capsys, request_text, replies)
    assert not out["warnings"] and len(asked) == 3 and out["result"] == answer


def test_the_file_as_it_already_is(ws):
    out, text = _edit(ws, "index.html", HTML, HTML.rstrip("\n"))
    assert "вече е във файла" in out and "разделителят" not in out and text == HTML
    from genesis_agent.claim_check import RefusedEdits
    refused = RefusedEdits()
    refused.observe(out)
    assert not refused.due("Готово е.")


def test_windows_line_ends_survive_it(ws):
    out, text = _edit(ws, "config.json", CONF.replace("\n", "\r\n"), CONF.replace("8000", "9090").rstrip("\n"))
    assert "✓" in out and text == CONF.replace("8000", "9090").replace("\n", "\r\n")


@pytest.mark.parametrize("name, src, body, read", [
    ("config.json", CONF, CONF.replace("8000", "9090"), False),                       # не е четен
    ("config.json", CONF, CONF.replace('  "debug": true\n', "").replace("8000,", "9090"), True),      # изчезва ред
    ("config.json", CONF, CONF.replace("8000,", "9090"), True),                        # счупен JSON
    ("notes.txt", "1\n2\n3\n4\n5\n6\n", "1\n2\n3\n4 ново", True),                    # само началото
    ("notes.txt", "1\n2\n3\n4\n", "1\n2\n... останалото\n4", True),                    # съкратено
    ("notes.txt", "1\n2\n3\n4\n", "1\nа\nб\nв", True),                                 # друг текст
])
def test_what_is_not_surely_the_whole_file_is_refused(ws, name, src, body, read):
    out, text = _edit(ws, name, src, body.rstrip("\n"), read)
    assert "❌" in out and text == src


def test_a_new_function_lands_before_the_code_that_runs(ws):
    src = "def a():\n    return 1\n\n\nif __name__ == '__main__':\n    print(a())\n"
    out, text = _edit(ws, "m.py", src, "def b():\n    return 2")
    assert "✓" in out and text == src.replace("return 1\n", "return 1\n\n\ndef b():\n    return 2\n")


def test_a_bare_method_is_not_added_as_a_function(ws):
    src = "class A:\n    def x(self):\n        return 1\n"
    out, text = _edit(ws, "m.py", src, "def y(self):\n    return 2")
    assert "❌" in out and text == src


def test_a_wrong_guess_shows_the_real_files(ws):
    for name in ("a/db.py", "b/web.py", ".env", "node_modules/x.js"):
        (ws / name).parent.mkdir(exist_ok=True)
        (ws / name).write_text("x = 1\n", encoding="utf-8")
    missing = gs.parse_and_execute_tools("[READ_FILE: main.py]")[0]
    listing = gs.parse_and_execute_tools("[LIST_DIR: .]")[0]
    for out in (missing, listing):
        assert "a/db.py, b/web.py" in out and "x.js" not in out
    assert ".env" not in missing


def test_a_big_project_is_not_listed(ws):
    (ws / "a").mkdir()
    for i in range(50):
        (ws / "a" / f"f{i}.py").write_text("", encoding="utf-8")
    assert "Файловете в проекта" not in gs.parse_and_execute_tools("[READ_FILE: main.txt]")[0]


def test_a_local_model_writes_no_acceptance_tests(ws, monkeypatch, capsys):
    import genesis_terminal_agent as gta
    from genesis_agent import headless
    seen = []
    real = gta._AcceptanceCheck
    monkeypatch.delenv("GENESIS_ACCEPTANCE", raising=False)
    monkeypatch.setattr(gta, "_free_turn", lambda: True)
    monkeypatch.setattr(gta, "_AcceptanceCheck", lambda *a, **k: (seen.append(k["on"]), real(*a, **{**k, "on": False}))[1])
    monkeypatch.setattr(gta, "ask_genesis", lambda m, tools=None: ("Здравей.", None))
    for local in ("1", "0"):
        monkeypatch.setenv("GENESIS_LOCAL_ONLY", local)
        headless.run(["здравей", "--output-format", "json"])
    assert seen == [False, True] and json.loads(capsys.readouterr().out.splitlines()[-1])["ok"]
