"""Въпроси за таблица, на които Genesis отговаря сам (жив qwen3:4b, 2027-01-02: 12–21 s само за повторение)."""
from __future__ import annotations

import json

import pytest

import genesis_skills as gs
import genesis_terminal_agent as gta
from genesis_agent.answers import whole_answer
from genesis_agent.claim_check import local_hint
from genesis_agent.file_facts import missing_numbers

CITIES = ["Русе", "Варна", "Пловдив"]
ROWS = [f"Клиент{i},{CITIES[i % 3]},{i * 37 % 101},2026-{i % 12 + 1:02d}-10" for i in range(1, 81)]


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "c.csv").write_text("name,city,sum,date\n" + "\n".join(ROWS) + "\n", encoding="utf-8")
    (tmp_path / "items.json").write_text(json.dumps([{"name": f"Стока {i}", "price": i, "stock": i % 7} for i in range(1, 40)], ensure_ascii=False), encoding="utf-8")
    (tmp_path / "util.py").write_text("def a():\n    return b()\n\n\ndef b():\n    return 1\n", encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("ask, said", [
    ("Колко клиента има в c.csv?", "80 записа в c.csv (без заглавния ред)."), ("Колко клиента имаме общо в c.csv?", "80 записа в c.csv"), ("Колко стоки има в items.json?", "39 записа в items.json."),
    ("Колко клиента има във всеки град в c.csv?", "80 записа в c.csv по city:\n- Варна: 27\n- Пловдив: 27\n- Русе: 26"), ("Кой е най-евтиният продукт в items.json?", "Най-евтиният в items.json е Стока 1 — price: 1."),
    ("Каква е общата сума на sum в c.csv?", "sum в c.csv (80 реда) — сума: 4033."), ("Каква е средната цена в items.json?", "price в items.json (39 реда) — средно: 20."),
    ("Кой клиент има най-голяма sum в c.csv?", "С най-голямо sum в c.csv е Клиент30 — sum: 100."), ("Средната sum по градове в c.csv?", "- Варна: сума 1479, средно 54.7778 от 27 реда\n"),
    ("Кой ползва b в util.py?", "b в util.py се ползва от: a (ред 2)."), ("Какво има в c.csv?", "В c.csv има 80 записа с 4 полета:\n- name — 80 различни"),
    # Две части или условие: до 47 s през модела, а прякото казваше само половината (същият ден).
    ("Кой е най-евтиният продукт в items.json и колко струва?", "Стока 1 — price: 1."), ("Кой клиент има най-голяма sum и от кой град е в c.csv?", "Клиент30 (city: Русе) — sum: 100."),
    ("Каква е общата и средната sum в c.csv?", "сума: 4033, средно: 50.4125."), ("От кой град е Клиент7 в c.csv?", "Клиент7 в c.csv — city: Варна."), ("Колко струва Стока 12 в items.json?", "Стока 12 в items.json — price: 12."),
    ("Каква е средната sum на клиентите от Русе в c.csv?", "sum в c.csv за city Русе (26 реда) — средно: 49.5385."), ("Кой клиент от Варна има най-голяма sum в c.csv?", "за city Варна в c.csv е Клиент19 — sum: 97."),
    ("Кои са трите най-скъпи стоки в items.json?", "(price) са:\n- Стока 39: 39\n- Стока 38: 38\n- Стока 37: 37"), ("Кои градове има в c.csv?", "3 различни city в c.csv: Варна, Пловдив, Русе."),
    ("Кой град има най-много клиенти в c.csv?", "Най-много записа в c.csv — Варна, Пловдив (по 27)."), ("Кой град има най-голяма обща sum в c.csv?", "Най-голям сбор на sum в c.csv — Варна (1479)."),
    ("Колко процента от клиентите в c.csv са от Русе?", "32.5% — 26 от 80 записа в c.csv са с city Русе."), ("Колко клиента са от Варна и имат sum под 20 в c.csv?", "4 от 80 реда в c.csv"),
    ("Каква е сумата на sum в c.csv с ДДС 20%?", "сума: 4033, с 20% отгоре: 4839.6."), ("Каква е разликата между най-голямата и най-малката sum в c.csv?", "най-голямо: 100, най-малко: 1, разлика: 99."),
    ("Колко клиента са от Варна и каква е сумата им в c.csv?", "27 записа в c.csv за city Варна; sum — сума: 1479."), ("Има ли клиент Клиент99 в c.csv?", "Не — в c.csv няма Клиент99 (0 от 80 записа)."),
    ("Има ли клиент Клиент7 в c.csv?", "Да — Клиент7 е в 1 от 80 записа в c.csv. name: Клиент7, city: Варна, sum: 57"), ("Покажи първите 2 реда от c.csv", f"```\nname,city,sum,date\n{ROWS[0]}\n{ROWS[1]}\n```"),
    ("Кой ползва b в util.py и безопасно ли е да го махна?", "Не е безопасно: b (util.py ред 5) се ползва на 1 място — util.py ред 2: return b()."),
    ("Мога ли да изтрия функцията a в util.py?", "По кода е безопасно: a (util.py ред 1) не се ползва никъде другаде")])
def test_the_answer_is_known(ws, monkeypatch, capsys, ask, said):
    from genesis_agent import headless
    monkeypatch.setenv("GENESIS_LOCAL_ONLY", "1")
    monkeypatch.delenv("GENESIS_DIRECT", raising=False)
    monkeypatch.setattr(gta, "ask_genesis", lambda *a, **k: pytest.fail("питан е моделът"))
    assert headless.run([ask, "--output-format", "json"]) == 0
    out = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert out["ok"] and not out["warnings"] and said in out["result"], out


@pytest.mark.parametrize("ask", [
    "Кой е най-скъпият в items.json и защо?", "Колко е общо sum на Ана в c.csv?", "Каква е медианата на sum в c.csv?", "Колко неплатени поръчки има в c.csv?", "Колко клиента има без Русе в c.csv?", "Колко различни клиента има в c.csv?",
    "How many clients are there in c.csv?", "Колко клиента има в c.csv? Напиши го в a.txt.", "Колко клиента има в c.csv и кои са от Русе?", "Напиши скрипт, който брои колко клиента има в c.csv", "Обясни сумата на sum в c.csv",
    "Каква е сумата по месеци и по градове в c.csv?", "Коя е най-голямата sum в c.csv за всеки град?", "Какво има в c.csv за Русе?", "Какво ще стане със сумата на sum в c.csv, ако махна Клиент3?",
    "Кой е най-евтиният продукт с наличност в items.json?", "Кой град има най-голяма sum в c.csv?", "Каква е sum на Клиент7 спрямо средната в c.csv?", "Каква беше sum на Клиент7 в c.csv миналата година?", "Колко е общата sum за Русе и Варна в c.csv?",
    "Каква е разликата между най-голямата и средната sum в c.csv?", "Кой е вторият най-скъп продукт в items.json?", "Колко клиента от Русе са платили в c.csv?", "Каква е сумата на sum в c.csv с ДДС?", "Каква е сумата на sum в c.csv без ДДС 20%?", "Каква е сумата на sum в c.csv с 10% отстъпка?", "How many clients are from Варна in c.csv and what is their total sum?",
    "Има ли Клиент7 от Варна в c.csv?", "Има ли Клиент в c.csv?", "Има ли грешка в c.csv?", "Има ли ДДС в c.csv?", "Мога ли да изтриеш b?", "Покажи първите 2 реда от c.csv и ги сортирай", "Кой клиент извън Русе има най-голяма sum в c.csv?"])
def test_other_questions_go_to_the_model(ws, ask):
    assert not whole_answer(local_hint(ask, ws), ask, ws)


def test_a_client_with_many_rows_is_not_guessed(ws):
    """Най-големият ред не е „най-много“, щом клиентът има няколко; празна клетка не е нула."""
    (ws / "d.csv").write_text("name,sum\nАна,10\nАна,20\nБоби,25\nВеси,\n", encoding="utf-8")
    for ask in ("Кой клиент има най-голяма sum в d.csv?", "Каква е средната sum в d.csv?", "Каква е sum на Ана в d.csv?"):
        assert not whole_answer(local_hint(ask, ws), ask, ws), ask


def test_half_an_answer_is_not_called_whole(ws):
    hint = local_hint("Кой ползва b в util.py и защо?", ws)
    assert "се ползва от: a (ред 2)" in hint and "целият отговор" not in hint and "останалото" in hint


def test_english_gets_the_numbers_too(ws):
    """На английски каза 32 и 1647 вместо 27 и 1479 (жив qwen3:4b, 2027-01-02)."""
    hint = local_hint("How many clients are from Варна in c.csv and what is their total sum?", ws)
    assert "27 записа" in hint and "сума: 1479" in hint


@pytest.mark.parametrize("extra, safe", [
    ("from util import b\n", False), ("import util\nutil.b()\n", False), ("x = 1\n", True), ("getattr(m, 'b')\n", None), ("class K:\n    def b(self): ...\n", None), ("def broken(:\n", None), ("def g(b):\n    return b\n", None), ("b = 3\nprint(b)\n", None)])
def test_removal_looks_in_the_whole_project(ws, extra, safe):
    (ws / "util.py").write_text("def a():\n    return 1\n\n\ndef b(n):\n    return n and b(n - 1)\n", encoding="utf-8")
    (ws / "other.py").write_text(extra, encoding="utf-8")
    hint = local_hint("Безопасно ли е да махна b от util.py?", ws)
    assert ("не е безопасно" in hint, "по кода е безопасно" in hint) == (safe is False, safe is True), hint


LOG = "".join(f"2027-01-02 10:{i // 60:02d}:{i % 60:02d} {['INFO', 'INFO', 'WARN', 'ERROR'][i % 4]} db: {['ok', 'start', 'retry', 'lost'][i % 4]} {i}\n" for i in range(120))


@pytest.mark.parametrize("ask, said", [
    ("Коя е последната грешка в app.log?", "Последният ред с ERROR в app.log е ред 120 (общо 30 такива):\n```\n2027-01-02 10:01:59 ERROR db: lost 119\n```"),
    ("Коя е първата грешка в app.log?", "Първият ред с ERROR в app.log е ред 4 (общо 30 такива)"), ("Покажи последните 2 грешки в app.log", "ERROR db: lost 115\n2027-01-02 10:01:59 ERROR db: lost 119\n```"),
    ("Колко грешки има в app.log?", "30 реда в app.log са с ERROR (от общо 120)."), ("Колко предупреждения има в app.log?", "30 реда в app.log са с WARN (от общо 120)."),
    ("Колко грешки има в app.log след 10:01?", ""), ("Коя е последната грешка в app.log и защо?", ""), ("Кои са последните грешки в app.log?", ""), ("What is the last error in app.log?", "")])
def test_errors_in_a_log(ws, ask, said):
    (ws / "app.log").write_text(LOG, encoding="utf-8")
    got = whole_answer(local_hint(ask, ws), ask, ws)
    assert said in got and bool(got) == bool(said), got


def test_the_model_gets_the_last_error_too(ws):
    (ws / "app.log").write_text(LOG, encoding="utf-8")
    assert "ERROR db: lost 119" in local_hint("What is the last error in app.log?", ws)


@pytest.mark.parametrize("extra, said", [
    ("Traceback (most recent call last):\n  File 'a.py', line 1\nValueError: x\n2027-01-02 INFO ok\n", "ValueError: x\n```"),      # продължението на грешката
    ("2027-01-02 FATAL dead\n", ""), ("2027-01-02 INFO ok\nTraceback (most recent call last):\nValueError: y\n", "")])
def test_what_counts_as_an_error(ws, extra, said):
    (ws / "app.log").write_text(LOG + extra, encoding="utf-8")
    got = whole_answer("", "Коя е последната грешка в app.log?", ws)
    assert said in got and bool(got) == bool(said), got


def test_rows_with_secrets_are_not_shown(ws):
    (ws / ".env").write_text("A=1\nB=2\n", encoding="utf-8")
    (ws / "a.log").write_text("token sk-ant-api03-" + "a1B2" * 12 + "\n", encoding="utf-8")
    assert not whole_answer("", "Покажи първите 2 реда от .env", ws) and not whole_answer("", "Покажи първите 2 реда от a.log", ws) and not whole_answer("", "Покажи първите 2 реда от ../a.log", ws)


def test_the_number_is_still_checked_when_the_model_answers(ws):
    hint = local_hint("What is the total of sum in c.csv?", ws)
    assert missing_numbers(hint, "The total is 4000.") and not missing_numbers(hint, "The total is 4033.")
