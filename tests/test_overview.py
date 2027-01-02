"""Какво има във файла, сметнато от Genesis (жив qwen3:4b, 2027-01-02)."""
from __future__ import annotations

import json

import pytest

from genesis_agent.claim_check import local_hint
from genesis_agent.overview import brief_overview, overview_hint
from genesis_agent.table_check import NewRowCheck

JS = "".join(f"function f{i}(x) {{\n  return x + {i};\n}}\n\n" for i in range(50)) + "function total(items) {\n  let s = 0;\n  return s;\n}\n\nmodule.exports = { total, f1 };\n"


@pytest.fixture
def ws(tmp_path):
    (tmp_path / "items.json").write_text(json.dumps([{"id": i, "name": f"Стока {i}", "price": i * 7 % 50 + 0.5, "kind": "ab"[i % 2]} for i in range(1, 61)], ensure_ascii=False), encoding="utf-8")
    (tmp_path / "c.csv").write_text("name,city,sum\n" + "".join(f"К{i},{'Русе' if i % 2 else 'Варна'},{'' if i == 3 else i}\n" for i in range(1, 31)), encoding="utf-8")
    (tmp_path / "shop.js").write_text(JS, encoding="utf-8")
    (tmp_path / "shop.py").write_text("import os\n\n\n" + "".join(f"def f{i}(x):\n    return x + {i}\n\n\n" for i in range(40)) + "@staticmethod\ndef total(items):\n    return sum(items)\n", encoding="utf-8")
    (tmp_path / "small.py").write_text("def a():\n    return 1\n", encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("ask, said", [
    ("Какво има в items.json? Опиши го накратко.", ["60 записа с 4 полета", "id — числа от 1 до 60", "60 различни, напр. Стока 1, Стока 2", "a (30)"]), ("Какво съдържа c.csv?", ["30 записа", "Русе (15), Варна (15)", "числа от 1 до 30, празни 1"]),
    ("Обясни накратко какво прави shop.js.", ["51 функции", "return x + 0;", "още 49 такива, само числото е друго: f1 … f49", "function total", "module.exports"]), ("What does shop.py do?", ["41 функции", "import os", "f1 … f39", "@staticmethod\ndef total"])])
def test_the_file_is_summed_up(ws, ask, said):
    hint = local_hint(ask, ws)
    assert all(s in hint for s in said) and len(hint) < 1500, hint


@pytest.mark.parametrize("ask", ["Какво прави small.py?", "Какво прави total в shop.js?", "Опиши items.json в README.md", "Добави описание в shop.js", "Какво има в няма.json?", "Какво е средното на price в items.json?", "Обясни грешката в shop.js"])
def test_other_questions_are_left(ws, ask):
    assert not overview_hint(ask, ws)


def test_a_file_read_anyway_comes_short(ws):
    """Прочете го въпреки „няма нужда“: 103 s вместо 30 (същия ден)."""
    full = f"[READ_FILE: {ws / 'shop.js'}]\n{JS}"
    short = brief_overview("Обясни накратко какво прави shop.js.", full, ws)
    assert "function total" in short and "f48" not in short and len(short) < len(full) / 3
    assert brief_overview("Обясни накратко какво прави shop.js.", full.replace("shop.js", "a.js"), ws) == full.replace("shop.js", "a.js")
    assert brief_overview("Обясни какво прави total в shop.js.", full, ws) == full


def test_a_secret_is_not_shown(ws):
    (ws / "u.csv").write_text("name,token\n" + "".join(f"К{i},ghp_{'a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8'}\n" for i in range(20)), encoding="utf-8")
    assert "ghp_" not in local_hint("Какво има в u.csv?", ws)


def test_an_unsaid_value_is_not_made_up(ws):
    (ws / "c.csv").write_text("name,city,sum\n" + "".join(f"К{i},Русе,{i}\n" for i in range(1, 31)), encoding="utf-8")
    check = NewRowCheck("Добави в c.csv клиент К81 от София.", ws)
    assert check._want[-1] == "К81,София," and "За sum не е казано нищо и остава празно — кажи го" in check.hint()


PAGE = """<html><body><input id="new"><button id="add">Добави</button><ul id="list"></ul>
<script>
document.getElementById('add').onclick = () => {
  const li = document.createElement('li');
  li.textContent = document.getElementById('new').value;
  document.getElementById('list').appendChild(li);
};
</script></body></html>
"""
DEL = "  li.innerHTML += '<button class=\"delete\">Изтрий</button>';\n"
BTN = "  const b = document.createElement('button');\n  b.textContent = 'Изтрий';\n  li.appendChild(b);\n"


def test_a_button_wired_before_it_exists_is_dead(ws):
    from genesis_agent.list_check import ButtonCheck
    early = "document.querySelectorAll('.delete').forEach(b => {\n  b.addEventListener('click', () => b.parentElement.remove());\n});\n"
    (ws / "todo.html").write_text(PAGE, encoding="utf-8")
    check = ButtonCheck("Добави до всяка задача в todo.html бутон „Изтрий“, който я маха.", ws)
    made = PAGE.replace("  document.getElementById('list').app", DEL + "  document.getElementById('list').app")
    (ws / "todo.html").write_text(made.replace("</script>", early + "</script>"), encoding="utf-8")
    assert "не прави нищо" in check.wrong()
    (ws / "todo.html").write_text(made.replace("};\n</script>", "  " + early + "};\n</script>"), encoding="utf-8")     # вътре, след добавянето
    assert not check.wrong()
    shown = made.replace("document.getElementById('add').onclick = () =>", "function show()").replace("</script>", "show();\n" + early + "</script>")
    (ws / "todo.html").write_text(shown, encoding="utf-8")
    assert not check.wrong()


@pytest.mark.parametrize("more, dead", [
    (DEL, True), (BTN, True), (DEL.replace("class", "onclick=\"this.parentNode.remove()\" class"), False), (DEL + "  li.querySelector('.delete').onclick = () => li.remove();\n", False), (DEL + "  li.lastChild.onclick = () => li.remove();\n", False),
    (DEL + "  li.onclick = e => { if (e.target.className == 'x') li.remove(); };\n", False), (BTN + "  b.onclick = () => li.remove();\n", False), (BTN + "  b.addEventListener('click', () => li.remove());\n", False), (BTN + "  wire(b, li);\n", False),
    (DEL + "  li.querySelector('button').onclick = () => li.remove();\n", False)])
def test_a_button_made_by_the_script_has_to_work(ws, more, dead):
    """`<button class="delete">` в innerHTML без нито един ред, който маха — и „бутон, който я маха“ (2027-01-02)."""
    from genesis_agent.list_check import ButtonCheck
    (ws / "todo.html").write_text(PAGE, encoding="utf-8")
    check = ButtonCheck("Добави до всяка задача в todo.html бутон „Изтрий“, който я маха.", ws)
    assert not check.wrong() and "del.onclick = () => li.remove(); li.appendChild(del);" in check.hint()
    (ws / "todo.html").write_text(PAGE.replace("  document.getElementById('list').app", more + "  document.getElementById('list').app"), encoding="utf-8")
    assert bool(check.wrong()) == dead
    assert not dead or "„Изтрий“ не прави нищо" in check.wrong() and "li.remove()" in check.wrong()
