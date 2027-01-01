"""Осемнадесета проба с жив qwen3:4b-instruct (2027-01-01): 13 вместо 14 ERROR реда, изчистен
списък, слепен в един ред, и преместен файл, който остана и на старото място."""
import os

import pytest

import genesis_skills as gs
from genesis_agent.claim_check import local_hint
from genesis_agent.list_check import FileMoveCheck, TidyCheck

LOG = "10:00 ERROR db\n10:01 INFO ok\n10:02 ERROR ERROR x\n10:03 error y\n10:04 ERRORS z\n"
MAILS = "  ana@x.bg \nBOYAN@x.bg\n\n vera@X.bg\n"


@pytest.fixture
def ws(monkeypatch, tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    monkeypatch.setattr(gs, "_WORKSPACE", root)
    monkeypatch.chdir(root)
    return root


@pytest.mark.parametrize("ask", [
    "Колко ERROR реда има в app.log?", "Колко реда с ERROR има в app.log?", "Колко реда съдържат „ERROR“ в app.log?",
    "How many ERROR lines are in app.log?", "How many lines contain ERROR in app.log?"])
def test_lines_with_a_word_are_counted(ws, ask):
    (ws / "app.log").write_text(LOG, encoding="utf-8")
    hint = local_hint(ask, ws)
    assert "2 реда" in hint and "ERROR" in hint


def test_other_counts_stay(ws):
    (ws / "app.log").write_text(LOG, encoding="utf-8")
    assert "има 5 реда" in local_hint("Колко реда има в app.log?", ws)
    assert "Преброено" not in local_hint("Колко ERROR реда без db има в app.log?", ws)


@pytest.mark.parametrize("ask, before, after", [
    ("Изчисти emails.txt: без интервали, без празни редове и всичко с малки букви.", MAILS, "ana@x.bg\nboyan@x.bg\nvera@x.bg\n"),
    ("Махни празните редове от emails.txt.", MAILS, "  ana@x.bg \nBOYAN@x.bg\n vera@X.bg\n"),
    ("Направи всичко в emails.txt с главни букви", "а б\n\nв\n", "А Б\n\nВ\n"),
    ("Remove the empty lines from emails.txt", "a\n\n\nb\n", "a\nb\n")])
def test_a_list_is_tidied(ws, ask, before, after):
    (ws / "emails.txt").write_text(before, encoding="utf-8")
    c = TidyCheck(ask, ws)
    assert c.due()
    gs.parse_and_execute_tools("[READ_FILE: emails.txt]")
    gs.parse_and_execute_tools(c.shown("Готово."))
    assert (ws / "emails.txt").read_text(encoding="utf-8").strip("\n") == after.strip("\n") and not c.warning()


@pytest.mark.parametrize("ask, text", [
    ("Изчисти emails.txt: без интервали.", "ana maria\n"), ("Махни празните редове от emails.txt и добави Иван.", MAILS),
    ("Напиши скрипт, който маха празните редове от emails.txt", MAILS), ("Махни празните редове от emails.txt", "а\nб\n"),
    ("Изчисти emails.txt.", MAILS)])
def test_unclear_tidying_is_left_to_the_model(ws, ask, text):
    (ws / "emails.txt").write_text(text, encoding="utf-8")
    assert not TidyCheck(ask, ws).warning()


@pytest.mark.parametrize("ask", [
    "Премести report.txt в папка data и оправи main.py да го чете оттам.", "Move report.txt to data/", "Премести файла report.txt в data/report.txt"])
def test_a_moved_file_leaves_its_old_place(ws, ask):
    (ws / "report.txt").write_text("данни\n", encoding="utf-8")
    (ws / "main.py").write_text("print(open('report.txt').read())\n", encoding="utf-8")
    c = FileMoveCheck(ask, ws)
    assert ("mv report.txt data/report.txt" if os.name != "nt" else "move") in c.hint() and "main.py" in c.hint()
    assert not c.wrong()                        # още нищо не е започнато — това го гледа друга проверка
    (ws / "data").mkdir()
    (ws / "data" / "report.txt").write_text("данни\n", encoding="utf-8")
    assert "report.txt още е и на старото място" in c.warning()
    (ws / "report.txt").unlink()
    assert not c.warning()
    (ws / "data" / "report.txt").unlink()
    assert "го няма" in c.warning()


@pytest.mark.parametrize("ask", [
    "Премести функцията slug от app.py в utils.py", "Премести none.txt в папка data", "Премести report.txt по-нагоре в списъка",
    "Копирай report.txt в папка data"])
def test_other_moves(ws, ask):
    (ws / "report.txt").write_text("x\n", encoding="utf-8")
    assert not FileMoveCheck(ask, ws).hint()


def test_an_unread_file_is_named_in_the_refusal(ws):
    (ws / "main.py").write_text("print(open('report.txt').read())\n", encoding="utf-8")
    said = gs.parse_and_execute_tools("[EDIT_FILE: main.py]\nimport os\nprint(os.getcwd())\n[END_EDIT]")
    assert "не е прочетен" in str(said) and "[READ_FILE: main.py]" in str(said)
