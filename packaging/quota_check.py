"""Check the installed CLI's free-quota diagnostic without credentials or inference."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

_RUNTIME_ENV = {"PATH", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "TEMP", "TMP"}


def check(exe: Path) -> None:
    exe = exe.resolve()
    with tempfile.TemporaryDirectory() as root:
        home = Path(root) / "home"
        cwd = Path(root) / "project"
        home.mkdir()
        cwd.mkdir()
        # Allow only OS launch variables, not inherited keys, config paths or
        # project .env files. Even an ordinary installed build sees no key.
        env = {k: v for k, v in os.environ.items() if k.upper() in _RUNTIME_ENV}
        env.update(HOME=str(home), USERPROFILE=str(home), GENESIS_HOME=str(home),
                   GENESIS_NO_PROJECT_ENV="1", PYTHONIOENCODING="utf-8")
        cases = (
            (["models", "--free-quota"], 1, "OpenRouter: неизвестна квота — няма OPENROUTER_API_KEY."),
            (["models", "--free-quota", "--check"], 2,
             "--free-quota се пуска самостоятелно, без --refresh или --check."),
        )
        for args, rc, message in cases:
            result = subprocess.run([str(exe), *args], cwd=cwd, env=env,
                                    capture_output=True, encoding="utf-8", errors="replace",
                                    timeout=60, check=False)
            if result.returncode != rc or message not in result.stdout.splitlines():
                # No raw process output: a future regression must not leak
                # environment/configuration details in hosted CI logs.
                raise RuntimeError(f"quota smoke failed: {' '.join(args)} (rc={result.returncode})")
        print("free-quota-ok (credential-free)")


if __name__ == "__main__":
    check(Path(sys.argv[1]))
