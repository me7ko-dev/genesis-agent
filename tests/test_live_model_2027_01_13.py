"""Седемнадесета проба с жив qwen3:4b-instruct (2027-01-01): „добави import os“ удвои целия db.py."""
import pytest

import genesis_skills as gs
from genesis_agent.claim_check import local_hint
from genesis_agent.code_check import RunCheck
from genesis_agent.list_check import CommentCheck, SecretCheck
from genesis_agent.tool_schemas import css_rules
from genesis_agent.unchanged_check import UnchangedCheck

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


BIG = "".join(f"def f{i}(x):\n    return x + {i}\n\n\n" for i in range(40)) + "def area(w, h):\n    return w + h\n"
SHOWN = "Промяната е извършена:\n```python\ndef area(w, h):\n    return w * h\n```\nГотово."


def _check(ws, monkeypatch, name="many.py", source=BIG, local="1"):
    monkeypatch.setenv("GENESIS_LOCAL_ONLY", local)
    (ws / name).write_text(source, encoding="utf-8")
    gs.parse_and_execute_tools(f"[READ_FILE: {name}]")
    return UnchangedCheck(f"area в {name} връща грешно лице. Поправи я.", ws)


def test_a_fix_that_is_only_shown_gets_written(ws, monkeypatch):
    c = _check(ws, monkeypatch)
    gs.parse_and_execute_tools(c.shown(SHOWN))
    assert (ws / "many.py").read_text(encoding="utf-8") == BIG.replace("w + h", "w * h")
    assert not c.shown(SHOWN)


def test_a_css_rule_that_is_only_shown_gets_written(ws, monkeypatch):
    c = _check(ws, monkeypatch, "a.css", "p {\n  color: red;\n}\n\na {\n  color: blue;\n}\n")
    gs.parse_and_execute_tools(c.shown("Ето:\n```css\na {\n  color: green;\n}\n```\n"))
    assert (ws / "a.css").read_text(encoding="utf-8") == "p {\n  color: red;\n}\n\na {\n  color: green;\n}\n"


@pytest.mark.parametrize("reply", [
    SHOWN.replace("w * h", "w + h"), SHOWN.replace("def area", "def lice"), SHOWN + "\n" + SHOWN,
    SHOWN + " Да го запиша ли?", "```python\nprint(area(2, 3))\n```\n", "```\nне е код (\n```\n"])
def test_other_blocks_are_not_written(ws, monkeypatch, reply):
    assert not _check(ws, monkeypatch).shown(reply)


def test_the_shown_fix_reaches_the_disk_in_a_turn(ws, monkeypatch):
    import genesis_terminal_agent as gta
    from genesis_agent import headless
    monkeypatch.setenv("GENESIS_LOCAL_ONLY", "1")
    (ws / "many.py").write_text(BIG, encoding="utf-8")
    replies = ["[READ_FILE: many.py]", SHOWN]
    monkeypatch.setattr(gta, "ask_genesis", lambda messages, tools=None: (replies.pop(0) if replies else "Готово.", None))
    headless.run(["area в many.py връща грешно лице. Поправи я.", "--output-format", "json"])
    assert "return w * h" in (ws / "many.py").read_text(encoding="utf-8")


def test_a_big_model_is_asked_instead(ws, monkeypatch):
    assert not _check(ws, monkeypatch, local="0").shown(SHOWN)


def test_a_long_file_is_not_asked_for_whole(ws, monkeypatch):
    assert "WRITE_FILE" not in _check(ws, monkeypatch).note()
    assert "[WRITE_FILE: s.py]" in _check(ws, monkeypatch, "s.py", "def area(w, h):\n    return w + h\n").note()


CSS = "body {\n  background: #fff;\n}\n\na {\n  color: blue;\n}\n"
DARK = "@media (prefers-color-scheme: dark) {\n  body {\n    background: #111;\n  }\n}"


def test_a_dark_theme_is_a_block_of_its_own(ws):
    (ws / "style.css").write_text(CSS, encoding="utf-8")
    ask = "Добави тъмна тема в style.css за хора, на които системата е на тъмен режим."
    assert "@media (prefers-color-scheme: dark)" in local_hint(ask, ws)
    assert "prefers" not in local_hint("Добави червен бутон в style.css.", ws)
    (ws / "style.css").write_text(CSS + DARK, encoding="utf-8")
    assert "prefers" not in local_hint(ask, ws)


def test_a_new_media_block_alone_goes_to_the_end(ws):
    (ws / "style.css").write_text(CSS, encoding="utf-8")
    gs.parse_and_execute_tools("[READ_FILE: style.css]")
    gs.parse_and_execute_tools(f"[EDIT_FILE: style.css]\n{DARK}\n[END_EDIT]")
    assert (ws / "style.css").read_text(encoding="utf-8") == CSS + "\n" + DARK + "\n"


@pytest.mark.parametrize("body", [DARK[:-1], DARK + "\n}", DARK + "\n\np {\n  color: red;\n}", DARK.replace("#111", "…")])
def test_an_unclear_media_block_is_refused(body):
    assert css_rules(body, CSS) is None
    assert css_rules(DARK, CSS + DARK) is None


PW = "HOST = 'localhost'\nPASSWORD = 'tajna123'\n\n\ndef dsn():\n    return f'postgres://app:{PASSWORD}@{HOST}/shop'\n"
ASK_PW = "Паролата в db.py е записана в кода. Нека се чете от променливата на средата DB_PASSWORD."


def test_a_password_left_as_a_default_is_not_moved(ws):
    (ws / "db.py").write_text(PW, encoding="utf-8")
    c = SecretCheck(ASK_PW, ws)
    assert "по подразбиране" in c.hint() and c.due()
    (ws / "db.py").write_text("import os\n\n" + PW.replace("'tajna123'", "os.getenv('DB_PASSWORD', 'tajna123')"), encoding="utf-8")
    assert c.due()
    for said in (c.hint(), c.note(), c.warning(), c.after(["[READ_FILE: db.py]\n"])):
        assert "tajna123" not in said
    assert c.warning().startswith("⚠ Тайната още е в кода: db.py")
    (ws / "db.py").write_text("import os\n\n" + PW.replace("'tajna123'", "os.environ['DB_PASSWORD']"), encoding="utf-8")
    assert not c.wrong() and not c.warning()


@pytest.mark.parametrize("request_text", [
    "Смени паролата в db.py.", "Какво е PASSWORD в db.py от средата?", "Премести HOST от db.py в променлива на средата.",
    "Паролата в db.py да се чете от средата, а по подразбиране да остане сегашната.", "Паролата в none.py да е от средата."])
def test_no_secret_to_move(ws, request_text):
    (ws / "db.py").write_text(PW, encoding="utf-8")
    c = SecretCheck(request_text, ws)
    assert not c.hint() and not c.warning()


def test_an_english_request_and_js(ws):
    (ws / "api.js").write_text('const apiKey = "abcd-1234";\nmodule.exports = { apiKey };\n', encoding="utf-8")
    c = SecretCheck("Read the API key in api.js from the environment variable API_KEY", ws)
    assert c.due()
    (ws / "api.js").write_text("const apiKey = process.env.API_KEY;\nmodule.exports = { apiKey };\n", encoding="utf-8")
    assert not c.wrong()


@pytest.mark.parametrize("source, want", [
    (PW, "import os\n\n" + PW.replace("'tajna123'", 'os.environ.get("DB_PASSWORD")')),
    ('"""База."""\nimport re\n' + PW, '"""База."""\nimport os\nimport re\n' + PW.replace("'tajna123'", 'os.environ.get("DB_PASSWORD")')),
    ("import os\n" + PW, "import os\n" + PW.replace("'tajna123'", 'os.environ.get("DB_PASSWORD")'))])
def test_the_ready_file_reads_the_variable(ws, source, want):
    (ws / "db.py").write_text(source, encoding="utf-8")
    c = SecretCheck(ASK_PW, ws)
    gs.parse_and_execute_tools("[READ_FILE: db.py]")
    gs.parse_and_execute_tools(c.after(["[READ_FILE: db.py]\n"]))
    assert (ws / "db.py").read_text(encoding="utf-8").strip() == want.strip() and not c.wrong()


@pytest.mark.parametrize("source, ask", [
    (PW, ASK_PW.replace(" DB_PASSWORD", "")), (PW + "OLD = 'tajna123'\n", ASK_PW), (PW + "API_KEY = 'drug-kluch'\n", ASK_PW)])
def test_without_a_clear_answer_there_is_no_ready_file(ws, source, ask):
    (ws / "db.py").write_text(source, encoding="utf-8")
    c = SecretCheck(ask, ws)
    assert c.due() and not c.after(["[READ_FILE: db.py]\n"])


def test_another_secret_in_the_file_is_not_shown(ws):
    (ws / "db.py").write_text(PW + "URL = 'postgres://app:hunter22@db1/x'\n", encoding="utf-8")
    assert "hunter22" not in SecretCheck(ASK_PW, ws).note()


def test_done_without_writing_gets_the_ready_file_written(ws):
    (ws / "db.py").write_text(PW, encoding="utf-8")
    c = SecretCheck(ASK_PW, ws)
    gs.parse_and_execute_tools("[READ_FILE: db.py]")
    assert not c.shown("Да махна ли старата стойност?")
    gs.parse_and_execute_tools(c.shown("Паролата вече се чете от средата."))
    assert not c.wrong() and not c.shown("Готово.")


@pytest.mark.parametrize("params, call", [("", "db.dsn()"), ("port=5432", "db.dsn()"), ("name", "db.dsn(<вход>)"), ("*names", "db.dsn(<вход>)")])
def test_the_command_to_try_fits_the_function(ws, params, call):
    (ws / "db.py").write_text(f"def dsn({params}):\n    return 'x'\n", encoding="utf-8")
    c = RunCheck("Поправи dsn в db.py", ws, brief=True)
    c.observe(f"[WRITE_FILE: {ws / 'db.py'}] ✓ записани 9 символа")
    assert call in c.note()


PEOPLE = "name,city\nАна,София\nБоян,Варна\nВера,София\n"


@pytest.mark.parametrize("ask, text, said", [
    ("Раздели people.csv на отделни файлове по град: София.csv и Варна.csv.", PEOPLE, True),
    ("Запиши в sofia.csv само хората от София от people.csv.", PEOPLE, True),
    ("Split people.csv into one file per city", PEOPLE, True),
    ("Раздели people.csv на отделни файлове по град, без заглавния ред.", PEOPLE, False),
    ("Раздели people.csv на отделни файлове по град.", "Ана,31\nБоян,40\n", False),
    ("Колко души има в people.csv?", PEOPLE, False), ("Сортирай people.csv по име.", PEOPLE, False)])
def test_every_part_of_a_table_keeps_the_header(ws, ask, text, said):
    (ws / "people.csv").write_text(text, encoding="utf-8")
    assert ("първият ред е „name,city“" in local_hint(ask, ws)) is said


COMPOSE = 'services:\n  web:\n    ports:\n      - "80:80"\n  db:\n    ports:\n      - "5432:5432"\n'


def test_a_whole_file_in_triple_quotes(ws):
    (ws / "docker-compose.yml").write_text(COMPOSE, encoding="utf-8")
    gs.parse_and_execute_tools("[READ_FILE: docker-compose.yml]")
    new = COMPOSE.replace("80:80", "8080:80")
    gs.parse_and_execute_tools(f'[EDIT_FILE: docker-compose.yml]\n"""{new}"""\n[END_EDIT]')
    assert (ws / "docker-compose.yml").read_text(encoding="utf-8") == new


@pytest.mark.parametrize("query, guide", [
    ("В docker-compose.yml уеб сайтът да е на порт 8080 отвън.", False), ("Смени порта на сайта в config.json", False),
    ("Направи сайт за пекарна", True), ("Направи сайт за пекарна и README.md", True), ("Смени цвета на сайта в index.html", True)])
def test_the_web_guide_is_for_making_sites(query, guide):
    from genesis_agent.skill_loader import domain_context
    assert ("web_site_2026" in domain_context(query)) is guide


COMMENTED = "#!/usr/bin/env python3\n# стар код\n# x = 1\n\ndef f():\n    # връща две\n    return '# две'  # тук\n"
CLEAN = "#!/usr/bin/env python3\n\ndef f():\n    return '# две'\n"


def test_comments_that_stayed_are_seen_and_removed(ws):
    (ws / "c.py").write_text(COMMENTED, encoding="utf-8")
    c = CommentCheck("Махни всички коментари от c.py.", ws)
    assert "останаха 4 коментара" in c.warning()
    gs.parse_and_execute_tools("[READ_FILE: c.py]")
    gs.parse_and_execute_tools(c.shown("Няма коментари в c.py."))
    assert (ws / "c.py").read_text(encoding="utf-8").strip() == CLEAN.strip() and not c.wrong()
    (ws / "c.py").write_text("def f():\n    return 3\n", encoding="utf-8")
    assert "сменен е и самият код" in c.warning()


@pytest.mark.parametrize("request_text", [
    "Махни всички коментари от c.py без TODO.", "Напиши скрипт c.py, който маха коментарите.", "Добави коментари в c.py.",
    "Махни коментарите от c.py и преименувай f на g.", "Махни коментара за стария код от c.py.", "Махни коментарите от none.py."])
def test_other_comment_requests_are_left_alone(ws, request_text):
    (ws / "c.py").write_text(COMMENTED, encoding="utf-8")
    assert not CommentCheck(request_text, ws).warning()


@pytest.mark.parametrize("ran, due", [
    ('[RUN_CMD: python3 -c "import names; print(names.f())"]  (rc=0)\n2', True), ("[RUN_CMD: python3 -m pytest -q]  (rc=0)\n1 passed", True),
    ("[RUN_CMD: python3 fix.py]  (rc=0)\nok", False), ('[RUN_CMD: python3 -c "import os; os.remove(1)"]  (rc=0)\n', False),
    ("[RUN_CMD: git mv a b]  (rc=0)\n", False)])
def test_trying_the_code_is_not_changing_it(ws, monkeypatch, ran, due):
    c = _check(ws, monkeypatch)
    c.observe(ran)
    assert c.due("Готово.") is due
