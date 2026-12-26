"""The installed-binary smoke must not access the operator's key or project."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

spec = importlib.util.spec_from_file_location(
    "quota_check", Path(__file__).resolve().parents[1] / "packaging" / "quota_check.py")
assert spec and spec.loader
quota_check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(quota_check)


def test_quota_check_isolated(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("OPENROUTER_API_KEY", "synthetic-key")
    monkeypatch.setenv("GENESIS_HOME", str(tmp_path / "not-used"))
    monkeypatch.setenv("GENESIS_NO_PROJECT_ENV", "0")
    calls = []

    def run(args, *, cwd, env, **kwargs):
        calls.append(args[1:])
        assert "OPENROUTER_API_KEY" not in env
        assert env["GENESIS_NO_PROJECT_ENV"] == "1"
        assert env["GENESIS_HOME"] != str(tmp_path / "not-used")
        assert Path(env["GENESIS_HOME"]).is_dir() and not list(Path(env["GENESIS_HOME"]).iterdir())
        assert cwd.is_dir() and not list(cwd.iterdir()) and cwd != Path(env["GENESIS_HOME"])
        assert kwargs["encoding"] == "utf-8" and kwargs["timeout"] == 60
        if len(calls) == 1:
            return SimpleNamespace(returncode=1, stdout="OpenRouter: неизвестна квота — няма OPENROUTER_API_KEY.\n")
        return SimpleNamespace(returncode=2, stdout="--free-quota се пуска самостоятелно, без --refresh или --check.\n")

    monkeypatch.setattr(quota_check.subprocess, "run", run)
    quota_check.check(tmp_path / "genesis.exe")
    assert calls == [["models", "--free-quota"], ["models", "--free-quota", "--check"]]
    assert "free-quota-ok" in capsys.readouterr().out


@pytest.mark.parametrize("rc, stdout", [(0, "OpenRouter: неизвестна квота — няма OPENROUTER_API_KEY."),
                                         (1, "PRIVATE_UNEXPECTED_OUTPUT")])
def test_quota_check_fails_on_wrong_exit_or_message(monkeypatch, tmp_path, rc, stdout):
    monkeypatch.setattr(quota_check.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=rc, stdout=stdout))
    with pytest.raises(RuntimeError, match="quota smoke failed") as exc:
        quota_check.check(tmp_path / "genesis.exe")
    assert "PRIVATE_UNEXPECTED_OUTPUT" not in str(exc.value)
