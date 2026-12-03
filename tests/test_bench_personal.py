import os
import subprocess
import sys
from pathlib import Path

from scripts import bench_personal, bench_projects


def test_paired_results_do_not_count_infra_or_hide_models():
    case = bench_personal.CASES[0]
    row = {"project": case, "run": 1, "seconds": 2.0, "tokens": 100,
           "passed": 1, "total": 1, "models": {"ollama_cloud/primary": 1, "groq/fallback": 1},
           "reported_cost_usd": 0.03, "priced_calls": 1, "usage_calls": 2}
    delayed = {**row, "models": {"groq/example": 1}, "stopped": "timeout",
               "reported_cost_usd": None, "priced_calls": 0, "usage_calls": 1}
    infra = {**row, "project": bench_personal.CASES[1], "infra": True}
    result = bench_personal.compare({"runs": [row, infra]}, {"runs": [delayed, infra]}, 1)
    assert result["paired_count"] == 1
    assert len(result["missing"]) == len(bench_personal.CASES) - 1
    assert result["pairs"][0]["coding"]["models"] == row["models"]
    assert result["coding"]["ok"] == 1 and result["chain"]["ok"] == 0
    assert result["coding"]["reported_cost_usd"] == 0.03
    assert result["chain"]["reported_cost_usd"] is None


def test_arm_isolates_settings_and_removes_paid_keys(tmp_path):
    base = {"OPENAI_API_KEY": "not-used", "ANTHROPIC_API_KEY": "not-used",
            "GENESIS_START_PROVIDER": "bad", "GROQ_API_KEY": "kept",
            "GENESIS_HOME": "original", "GENESIS_ACCEPTANCE": "1"}
    a = bench_personal._arm(base, tmp_path, "coding")
    b = bench_personal._arm(base, tmp_path, "chain")
    assert "GENESIS_START_PROVIDER" not in a and "GENESIS_START_PROVIDER" not in b
    assert "OPENAI_API_KEY" not in a and "ANTHROPIC_API_KEY" not in b
    assert a["GROQ_API_KEY"] == b["GROQ_API_KEY"] == "kept"
    assert a["GENESIS_HOME"] != b["GENESIS_HOME"] != base["GENESIS_HOME"]
    assert a["GENESIS_ACCEPTANCE"] == b["GENESIS_ACCEPTANCE"] == "0"


def test_dry_run_cli_needs_no_keys_or_output(tmp_path):
    before = set(tmp_path.iterdir())
    script = Path(bench_personal.__file__)
    run = subprocess.run([sys.executable, str(script)], cwd=tmp_path,
                         env={**os.environ, "GENESIS_HOME": str(tmp_path / "not-created")},
                         capture_output=True, encoding="utf-8", check=True, timeout=10)
    assert "Само план" in run.stdout and "inventory-pkg" in run.stdout
    assert set(tmp_path.iterdir()) == before


def test_cost_absence_is_not_zero():
    assert bench_projects.usage_cost(['{"provider":"x","model":"xx"}']) == (None, 0, 1)
    assert bench_projects.usage_cost(['{"provider":"x","model":"xx","cost_usd":0}',
                                      '{"provider":"x","model":"xy","cost_usd":0.015}',
                                      '{"provider":"x","model":"xz","cost_usd":"?"}']) == (0.015, 2, 3)


def test_generated_projects_do_not_inherit_the_model_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "never-in-hidden-tests")
    monkeypatch.setenv("PYTEST_ADDOPTS", "--some-operator-flag")
    env = bench_projects.hidden_env(tmp_path)
    assert "GROQ_API_KEY" not in env and "PYTEST_ADDOPTS" not in env
    assert env["PYTHONPATH"] == str(tmp_path)
    assert env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1"


def test_run_calls_both_arms_with_same_cases_and_writes_comparison(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace

    argv_seen = []

    def fake_run(argv, *, cwd, env, check):
        argv_seen.append((argv, env))
        target = Path(argv[-1])
        target.mkdir()
        provider = env.get("GENESIS_START_PROVIDER", "groq")
        rows = [{"project": case, "run": 1, "seconds": 1, "tokens": 10,
                 "passed": 1, "total": 1, "models": {f"{provider}/fake": 1}}
                for case in bench_personal.CASES]
        (target / "results.json").write_text(json.dumps({"complete": True, "runs": rows}), "utf-8")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(bench_personal.subprocess, "run", fake_run)
    out = tmp_path / "out"
    assert bench_personal.main(["--run", "--out", str(out)]) == 0
    assert len(argv_seen) == 2
    assert [a for a in argv_seen[1][0][:-1] if a != "--coding-mode"] == argv_seen[0][0][:-1]
    assert "--coding-mode" in argv_seen[1][0] and "--coding-mode" not in argv_seen[0][0]
    result = json.loads((out / "comparison.json").read_text(encoding="utf-8"))
    assert result["paired_count"] == 6
