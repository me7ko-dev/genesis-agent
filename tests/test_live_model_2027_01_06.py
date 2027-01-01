"""Единадесета проба с жив qwen3:4b-instruct (2027-01-01): „Напиши ги в totals.txt“ не се
разпознаваше като поискан файл, а в него отиваха имената без сумите."""
import pytest

from genesis_agent.claim_check import local_hint, wanted_file

SUMS = "Колко са общо продажбите по градове в sales.csv? Напиши ги в totals.txt, по един град на ред."


@pytest.mark.parametrize("request_text, name", [
    (SUMS, "totals.txt"), ("Преброй ги и запиши резултата във файл out/count.txt", "out/count.txt"),
    ("find the errors and save them to errors.log", "errors.log"),
    ("Напиши ги в sales.csv", ""),                              # вече го има
    ("Напиши го в app.py по-кратко, в new.py не пипай", "app.py"),
    ("Колко реда има в data.txt?", "")])
def test_the_results_go_to_a_file(tmp_path, request_text, name):
    (tmp_path / "sales.csv").write_text("a,1\n", encoding="utf-8")
    assert wanted_file(request_text, "Готово.", tmp_path) == name


def test_the_numbers_come_before_the_file(tmp_path):
    (tmp_path / "sales.csv").write_text("a,1\n", encoding="utf-8")
    hint = local_hint(SUMS, tmp_path)
    assert "Първо прочети sales.csv." in hint and "името и числото" in hint
    assert "числото" not in local_hint("Преведи a.txt и запиши го в b.txt", tmp_path)
