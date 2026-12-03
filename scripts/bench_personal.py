"""Шест еднакви задачи за стандартната верига и режима /maxcoding. По подразбиране само план."""
from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
CASES = ("egn-check", "euro-convert", "workdays", "inventory-pkg", "todo-cli", "customers-sqlite")
# Само личните доставчици, които бенчът може да ползва. Няма преписване на
# конфигурация, история, MCP, hooks или ключове във файловете с резултати.
_MODEL_KEYS = ("HF_TOKEN", "OPENROUTER_API_KEY", "OLLAMA_API_KEY", "GROQ_API_KEY",
               "NVIDIA_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "GITHUB_TOKEN",
               "CEREBRAS_API_KEY", "SAMBANOVA_API_KEY", "MISTRAL_API_KEY")


def _arm(base: dict[str, str], root: Path, label: str) -> dict[str, str]:
    env = base.copy()
    for name in ("GENESIS_START_PROVIDER", "GENESIS_START_MODEL", "GENESIS_QUALITY",
                 "GENESIS_CLAUDE_CLI_ACTIVE", "GENESIS_MODEL_GATEWAY", "GENESIS_LOCAL_ONLY",
                 "GENESIS_CHAIN", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY"):
        env.pop(name, None)
    for var, name in (("GENESIS_HOME", "home"), ("GENESIS_DATA_DIR", "data"),
                      ("GENESIS_SANDBOX_DIR", "sandbox"), ("GENESIS_HISTORY_DIR", "history"),
                      ("GENESIS_MEMORY_DIR", "memory")):
        path = root / label / name
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        env[var] = str(path)
    env.update(GENESIS_NO_PROJECT_ENV="1", GENESIS_ACCEPTANCE="0",
               PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    return env


def compare(left: dict[str, Any], right: dict[str, Any], runs: int) -> dict[str, Any]:
    """Съпоставя само еднакви задачи и повторения; показва и липсващите."""
    def rows(data: dict[str, Any]) -> dict[tuple[str, int], dict[str, Any]]:
        return {(r["project"], r["run"]): r for r in data["runs"] if r["project"] in CASES}

    a, b = rows(left), rows(right)
    paired: list[dict[str, Any]] = []
    missing = []
    for case in CASES:
        for i in range(1, runs + 1):
            tag = (case, i)
            l, r = a.get(tag), b.get(tag)
            if (not l or not r or l.get("infra") or r.get("infra")
                    or not l.get("models") or not r.get("models")):
                missing.append({"case": case, "run": i})
                continue
            # Дори зелени скрити тестове не правят прекъснатия ход цял.
            def summarize(x: dict[str, Any]) -> dict[str, Any]:
                return {"ok": bool(x["total"] and x["passed"] == x["total"] and not x.get("stopped")),
                        "seconds": x["seconds"], "tokens": x["tokens"], "models": x["models"],
                        "reported_cost_usd": x.get("reported_cost_usd"),
                        "priced_calls": x.get("priced_calls", 0), "usage_calls": x.get("usage_calls", 0)}
            paired.append({"case": case, "run": i, "coding": summarize(l), "chain": summarize(r)})

    def totals(arm: str) -> dict[str, Any]:
        recs = [x[arm] for x in paired]
        priced = [r["reported_cost_usd"] for r in recs if r["reported_cost_usd"] is not None]
        return {"ok": sum(r["ok"] for r in recs),
                "median_seconds": statistics.median(r["seconds"] for r in recs) if recs else None,
                "tokens": sum(r["tokens"] for r in recs),
                "reported_cost_usd": round(sum(priced), 8) if priced else None,
                "priced_calls": sum(r["priced_calls"] for r in recs),
                "usage_calls": sum(r["usage_calls"] for r in recs)}

    return {"expected_pairs": len(CASES) * runs, "paired_count": len(paired), "missing": missing,
            "coding": totals("coding"), "chain": totals("chain"), "pairs": paired}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run", action="store_true", help="пусни реални заявки (ползва квота)")
    ap.add_argument("--out", type=Path, help="нова папка за резултатите при --run")
    ap.add_argument("--runs", type=int, choices=(1, 2, 3), default=1)
    ap.add_argument("--timeout", type=int, default=180, help="секунди за една заявена задача")
    args = ap.parse_args(argv)
    if args.timeout < 1:
        ap.error("--timeout трябва да е положително число")
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure:
        reconfigure(encoding="utf-8", errors="replace")
    print(f"Режим /maxcoding срещу стандартната верига, {args.runs} повторения:")
    print(", ".join(CASES))
    if not args.run:
        print("Само план: не са правени заявки. За измерване: --run --out <нова-папка>.")
        return 0
    if not args.out:
        ap.error("--run изисква --out с нова папка")
    out = args.out.resolve()
    try:
        out.mkdir(mode=0o700, parents=True, exist_ok=False)
    except OSError as err:
        ap.error(str(err))

    from genesis_agent.paths import get_secret

    base = dict(os.environ)
    for name in _MODEL_KEYS:
        value = get_secret(name)
        if value:
            base[name] = value
    common = [sys.executable, str(REPO / "scripts" / "bench_projects.py"),
              "--only", ",".join(CASES), "--runs", str(args.runs), "--timeout", str(args.timeout)]
    data: dict[str, dict[str, Any]] = {}
    with tempfile.TemporaryDirectory(prefix="genesis-personal-bench-") as tmp:
        for label in ("chain", "coding"):
            target = out / label
            flags = ["--coding-mode"] if label == "coding" else []
            completed = subprocess.run([*common, *flags, "--out", str(target)], cwd=REPO,
                                       env=_arm(base, Path(tmp), label), check=False)
            try:
                payload = json.loads((target / "results.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                print(f"{label}: няма четим отчет (код {completed.returncode}).")
                payload = {}
            data[label] = {"runs": payload.get("runs", []), "complete": payload.get("complete", False)}
    result = compare(data["coding"], data["chain"], args.runs)
    result["arms_finished"] = {label: arm["complete"] for label, arm in data.items()}
    path = out / "comparison.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Съпоставени пускания: {result['paired_count']}/{result['expected_pairs']}.")
    for label in ("chain", "coding"):
        x = result[label]
        print(f"{label}: {x['ok']} решени; медиана {x['median_seconds']} s; {x['tokens']} токена; "
              f"отчетена цена {x['reported_cost_usd']} USD ({x['priced_calls']}/{x['usage_calls']} заявки с цена).")
    print(f"Отчет: {path}")
    return 0 if all(result["arms_finished"].values()) and result["paired_count"] == result["expected_pairs"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
