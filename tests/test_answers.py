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
    ("Колко клиента има във всеки град в c.csv?", "80 записа в c.csv по city:\n- Варна: 27\n- Пловдив: 27\n- Русе: 26"), ("Кой е най-евтиният продукт в items.json?", "Най-евтиният в items.json е Стока 1 (price: 1)."),
    ("Каква е общата сума на sum в c.csv?", "Сумата на sum в c.csv е 4033 (80 реда)."), ("Каква е средната цена в items.json?", "Средното на price в items.json е 20 (39 реда)."),
    ("Кой клиент има най-голяма sum в c.csv?", "Най-голямото sum в c.csv е 100 — Клиент30."), ("Средната sum по градове в c.csv?", "- Варна: сума 1479, средно 54.7778 от 27 реда\n"),
    ("Кой ползва b в util.py?", "b в util.py се ползва от: a (ред 2)."), ("Какво има в c.csv?", "В c.csv има 80 записа с 4 полета:\n- name — 80 различни")])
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
    "How many clients are there in c.csv?", "Колко клиента има в c.csv? Напиши го в a.txt.", "Колко клиента има в c.csv и кои са от Русе?", "Напиши скрипт, който брои колко клиента има в c.csv", "Кои са трите най-скъпи стоки в items.json?", "Обясни сумата на sum в c.csv"])
def test_other_questions_go_to_the_model(ws, ask):
    assert not whole_answer(local_hint(ask, ws), ask)


def test_the_number_is_still_checked_when_the_model_answers(ws):
    hint = local_hint("What is the total of sum in c.csv?", ws)
    assert missing_numbers(hint, "The total is 4000.") and not missing_numbers(hint, "The total is 4033.")
