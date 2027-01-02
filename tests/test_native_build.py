"""The native Windows build (genesis.exe): the parts that can be checked
without building it. packaging/build.py smoke-tests the built binary itself,
and .github/workflows/native.yml runs the installer against it on Windows."""
from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import struct
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from genesis_agent import paths, self_update, version_info

ROOT = Path(__file__).resolve().parent.parent


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


entry = _load("genesis_entry", ROOT / "packaging" / "genesis_entry.py")
build = _load("genesis_build", ROOT / "packaging" / "build.py")


# ── genesis.exe as a Python interpreter ─────────────────────────────────────

@pytest.mark.parametrize("argv, expected", [
    (["run_ab12.py"], ("path", "run_ab12.py", [])),
    (["C:\\sandbox\\run.py", "a", "b"], ("path", "C:\\sandbox\\run.py", ["a", "b"])),
    (["-c", "print(1)", "x"], ("c", "print(1)", ["x"])),
    (["-m", "pytest", "-q"], ("m", "pytest", ["-q"])),
    (["-u", "-X", "utf8", "script.py"], ("path", "script.py", [])),
    (["-I", "-m", "json.tool"], ("m", "json.tool", [])),
])
def test_python_style_argv_runs_python(argv, expected) -> None:
    assert entry.python_invocation(argv) == expected


@pytest.mark.parametrize("argv", [
    [], ["setup"], ["fix", "proj/app.py", "bug"], ["mission", "write x.py"],
    ["--version"], ["-c"], ["-m"], ["-u"], ["models", "--check"],
])
def test_genesis_commands_are_not_python(argv) -> None:
    """A subcommand that merely mentions a .py file later is still the CLI."""
    assert entry.python_invocation(argv) is None


def test_python_mode_runs_a_script_with_its_argv(tmp_path, capsys, monkeypatch) -> None:
    script = tmp_path / "s.py"
    (tmp_path / "native_entry_helper.py").write_text("VALUE = 42\n")
    script.write_text("import sys, native_entry_helper as h\nprint(h.VALUE, sys.argv[1:], __name__)\n")
    monkeypatch.setattr(sys, "argv", list(sys.argv))
    monkeypatch.setattr(sys, "path", list(sys.path))
    assert entry.run_python("path", str(script), ["a"]) == 0
    assert "42 ['a'] __main__" in capsys.readouterr().out


def test_python_mode_reports_an_exception_like_python(capsys, monkeypatch) -> None:
    monkeypatch.setattr(sys, "argv", list(sys.argv))
    monkeypatch.setattr(sys, "path", list(sys.path))
    assert entry.run_python("c", "raise ValueError('boom')", []) == 1
    assert "ValueError: boom" in capsys.readouterr().err


def test_python_mode_keeps_the_exit_code(monkeypatch) -> None:
    monkeypatch.setattr(sys, "argv", list(sys.argv))
    monkeypatch.setattr(sys, "path", list(sys.path))
    with pytest.raises(SystemExit) as exc:
        entry.run_python("c", "import sys; sys.exit(3)", [])
    assert exc.value.code == 3


# ── where the frozen app works and which Python tests a project ────────────

def test_frozen_workspace_is_where_it_was_started(tmp_path, monkeypatch) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    monkeypatch.setattr(paths, "GENESIS_HOME", tmp_path / "gh")
    assert paths._frozen_workspace(project) == project.resolve()


def test_frozen_workspace_is_not_the_home_directory(tmp_path, monkeypatch) -> None:
    """Started from the Start menu or a fresh terminal = home. The agent does
    not get the whole home directory as its playground."""
    monkeypatch.setattr(paths, "GENESIS_HOME", tmp_path / "gh")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    assert paths._frozen_workspace(tmp_path) == tmp_path / "gh" / "workspace"
    assert (tmp_path / "gh" / "workspace").is_dir()


def test_frozen_workspace_is_never_the_install_directory(tmp_path, monkeypatch) -> None:
    """Every update replaces the install directory wholesale."""
    install = tmp_path / "Programs" / "Genesis"
    (install / "_internal").mkdir(parents=True)
    monkeypatch.setattr(paths, "GENESIS_HOME", tmp_path / "gh")
    monkeypatch.setattr(paths, "install_dir", lambda: install)
    assert paths._frozen_workspace(install / "_internal") == tmp_path / "gh" / "workspace"


def test_pipx_genesis_works_where_it_was_started(tmp_path, monkeypatch) -> None:
    """pipx: PROJECT_ROOT is site-packages. `genesis` started in a project
    asked before every write there (2026-09-25) — the project is the workspace."""
    project = tmp_path / "proj"
    project.mkdir()
    monkeypatch.delenv("GENESIS_WORKSPACE", raising=False)
    monkeypatch.setattr(paths, "FROZEN", False)
    monkeypatch.setattr(paths, "INSTALLED", True)
    monkeypatch.setattr(paths, "GENESIS_HOME", tmp_path / "gh")
    monkeypatch.chdir(project)
    assert paths.workspace_dir() == project.resolve()


def test_pipx_genesis_never_works_inside_its_own_venv(tmp_path, monkeypatch) -> None:
    venv = tmp_path / "pipx" / "venvs" / "genesis-agent"
    (venv / "Lib").mkdir(parents=True)
    monkeypatch.setattr(paths, "FROZEN", False)
    monkeypatch.setattr(paths, "INSTALLED", True)
    monkeypatch.setattr(paths.sys, "prefix", str(venv))
    monkeypatch.setattr(paths, "GENESIS_HOME", tmp_path / "gh")
    assert paths._frozen_workspace(venv / "Lib") == tmp_path / "gh" / "workspace"


def test_a_checkout_keeps_the_repo_as_workspace(monkeypatch) -> None:
    monkeypatch.delenv("GENESIS_WORKSPACE", raising=False)
    monkeypatch.setattr(paths, "FROZEN", False)
    monkeypatch.setattr(paths, "INSTALLED", False)
    assert paths.workspace_dir() == paths.PROJECT_ROOT


def test_project_python_outside_the_build_is_this_interpreter(monkeypatch) -> None:
    monkeypatch.setattr(paths, "FROZEN", False)
    monkeypatch.setattr(paths, "_genesis_is_isolated", lambda: False)
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    assert paths.project_python() == sys.executable


def test_project_python_in_the_build_asks_the_real_python(monkeypatch, tmp_path) -> None:
    real = tmp_path / "python.exe"
    real.write_text("")
    monkeypatch.setattr(paths, "FROZEN", True)
    monkeypatch.setattr(paths, "_project_python_cache", None)
    monkeypatch.setattr(paths, "_find_system_python", lambda: str(real))
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    assert paths.project_python() == str(real)


def test_project_python_from_pipx_asks_the_real_python(monkeypatch, tmp_path) -> None:
    """pipx: Genesis has a venv of its own, without the project's packages
    (2026-09-25: every test died on `No module named 'reportlab'`)."""
    real = tmp_path / "python.exe"
    real.write_text("")
    monkeypatch.setattr(paths, "FROZEN", False)
    monkeypatch.setattr(paths, "_genesis_is_isolated", lambda: True)
    monkeypatch.setattr(paths, "_project_python_cache", None)
    monkeypatch.setattr(paths, "_find_system_python", lambda: str(real))
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    assert paths.project_python(tmp_path) == str(real)


def test_project_python_from_pipx_without_a_system_python_keeps_its_own(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(paths, "FROZEN", False)
    monkeypatch.setattr(paths, "_genesis_is_isolated", lambda: True)
    monkeypatch.setattr(paths, "_project_python_cache", None)
    monkeypatch.setattr(paths, "_find_system_python", lambda: None)
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    assert paths.project_python(tmp_path) == sys.executable


@pytest.mark.parametrize("layout", [("Scripts", "python.exe"), ("bin", "python")])
def test_the_projects_own_venv_comes_first(monkeypatch, tmp_path, layout) -> None:
    own = tmp_path / ".venv" / layout[0] / layout[1]
    own.parent.mkdir(parents=True)
    own.write_text("")
    monkeypatch.setattr(paths, "FROZEN", True)
    monkeypatch.setattr(paths, "_find_system_python", lambda: "C:/other/python.exe")
    assert paths.project_python(tmp_path) == str(own)


def test_an_activated_venv_comes_before_the_system_python(monkeypatch, tmp_path) -> None:
    active = tmp_path / "work-env"
    (active / "Scripts").mkdir(parents=True)
    (active / "Scripts" / "python.exe").write_text("")
    monkeypatch.setenv("VIRTUAL_ENV", str(active))
    monkeypatch.setattr(paths, "FROZEN", True)
    monkeypatch.setattr(paths, "_find_system_python", lambda: "C:/other/python.exe")
    assert paths.project_python(tmp_path / "project") == str(active / "Scripts" / "python.exe")


def test_the_store_stub_is_never_probed(monkeypatch) -> None:
    """With no Python installed, WindowsApps\\python.exe hangs until the
    timeout instead of failing — it must not even be started."""
    import shutil
    import subprocess
    monkeypatch.setattr(shutil, "which",
                        lambda n: rf"C:\Users\x\AppData\Local\Microsoft\WindowsApps\{n}.exe")
    started: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **_k: started.append(argv))
    monkeypatch.setattr(paths, "_installed_windows_python", lambda: None)
    assert paths._find_system_python() is None
    assert started == []


def test_with_only_aliases_the_installed_python_is_found(monkeypatch, tmp_path) -> None:
    """Python install manager: every py/python/python3 is a WindowsApps alias
    (the operator's laptop, 2026-09-25). The newest pythoncore wins, by version
    number, not by string (3.14 > 3.9)."""
    import shutil
    monkeypatch.setattr(shutil, "which",
                        lambda n: rf"C:\Users\x\AppData\Local\Microsoft\WindowsApps\{n}.exe")
    monkeypatch.setattr(paths, "_IS_WINDOWS", True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    for ver in ("pythoncore-3.9-64", "pythoncore-3.14-64"):
        (tmp_path / "Python" / ver).mkdir(parents=True)
        (tmp_path / "Python" / ver / "python.exe").write_text("")
    assert paths._find_system_python() == str(tmp_path / "Python" / "pythoncore-3.14-64" / "python.exe")


def test_repo_map_tests_a_project_with_the_project_python(tmp_path, monkeypatch) -> None:
    from genesis_agent import repo_map
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n")
    monkeypatch.setattr("genesis_agent.paths.project_python", lambda root=None: r"C:\Py312\python.exe")
    assert repo_map.detect_project(tmp_path).test_command == "C:/Py312/python.exe -m pytest -q"


# ── which version is installed and how it updates ──────────────────────────

def test_frozen_version_comes_from_build_info(tmp_path, monkeypatch) -> None:
    (tmp_path / "_build_info.json").write_text(json.dumps(
        {"url": "https://github.com/me7ko-dev/genesis-agent", "commit": "abc1234def", "ref": "latest"}))
    monkeypatch.setattr(paths, "FROZEN", True)
    monkeypatch.setattr(paths, "PACKAGE_DIR", tmp_path)
    src = version_info.installed_source()
    assert src is not None and src.commit == "abc1234def" and src.ref == "latest"
    assert version_info.describe("0.2.0") == "genesis-agent 0.2.0 (abc1234, latest)"
    assert "install.ps1 | iex" in version_info.install_command(src)


def test_frozen_without_build_info_is_not_an_error(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(paths, "FROZEN", True)
    monkeypatch.setattr(paths, "PACKAGE_DIR", tmp_path)
    assert version_info.installed_source() is None


def test_latest_release_is_compared_by_its_commit(monkeypatch) -> None:
    src = version_info.Source(url="https://github.com/o/r", commit="old", ref="latest")
    monkeypatch.setattr(version_info, "installed_source", lambda: src)
    monkeypatch.setattr(version_info, "latest_release_commit", lambda repo, timeout: "new")
    monkeypatch.setattr(version_info, "latest_commit",
                        lambda *a, **k: pytest.fail("a release is not a branch"))
    check = version_info.check_update()
    assert check.latest == "new" and check.up_to_date is False


def test_native_update_runs_the_installer_after_exit(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(self_update, "GENESIS_HOME", tmp_path)
    argv = self_update.native_update_argv(pid=4242, ref="latest", owner_repo="o/r",
                                          script=tmp_path / "u.ps1",
                                          install_dir=tmp_path / "Genesis")
    joined = " ".join(argv)
    assert argv[0] == "powershell.exe" and "-File" in argv
    assert "-WaitPid 4242" in joined and "-Tag latest" in joined and "-Repo o/r" in joined
    assert str(tmp_path / "update_state.json") in argv
    # Never a prompt in the hidden window: -WaitPid implies no questions,
    # and the user's Start menu entry is left alone.
    assert "-NoShortcut" in argv
    # The chat can go on for hours after /update; the updater keeps waiting.
    assert int(argv[argv.index("-WaitTimeout") + 1]) >= 3600


def test_request_update_in_the_build_takes_the_native_path(monkeypatch) -> None:
    calls: list[dict] = []
    monkeypatch.setattr(paths, "FROZEN", True)
    monkeypatch.setattr(self_update, "request_native_update", lambda **k: calls.append(k))
    monkeypatch.setattr(self_update.subprocess, "Popen",
                        lambda *a, **k: pytest.fail("pipx path taken in the native build"))
    self_update.request_update(pid=1, url="https://github.com/o/r", ref="latest")
    assert calls == [{"pid": 1, "url": "https://github.com/o/r", "ref": "latest"}]


# ── the build itself ───────────────────────────────────────────────────────

def test_icon_is_a_valid_ico_with_png_images(tmp_path) -> None:
    ico = tmp_path / "g.ico"
    build.write_icon(ico)
    data = ico.read_bytes()
    reserved, kind, count = struct.unpack("<HHH", data[:6])
    assert (reserved, kind, count) == (0, 1, 4)
    for i in range(count):
        _w, _h, _c, _r, _p, _b, size, offset = struct.unpack("<BBBBHHII", data[6 + 16 * i: 22 + 16 * i])
        assert data[offset:offset + 8] == b"\x89PNG\r\n\x1a\n"
        assert offset + size <= len(data)


def test_the_spec_ships_what_pip_ships() -> None:
    """[tool.setuptools.package-data] and genesis.spec must not drift: a file
    only one of them ships works from one install and not the other."""
    spec = (ROOT / "packaging" / "genesis.spec").read_text(encoding="utf-8")
    for needed in ('"config.yaml"', '"skills"', '"skills.json"', '"install.ps1"',
                   "genesis_terminal_agent", "genesis_skills"):
        assert needed in spec


def test_installer_and_app_agree_on_the_asset_name() -> None:
    ps1 = (ROOT / "scripts" / "install.ps1").read_text(encoding="utf-8")
    workflow = (ROOT / ".github" / "workflows" / "native.yml").read_text(encoding="utf-8")
    assert '$GenesisAsset = "genesis-windows-x64.zip"' in ps1
    assert "genesis-windows-x64.zip" in workflow
    assert build.DEFAULT_TAG == version_info.LATEST_RELEASE
    assert '[string]$Tag = "latest"' in ps1


def test_installer_is_ascii() -> None:
    """PowerShell 5.1 reads a BOM-less .ps1 in the system codepage."""
    (ROOT / "scripts" / "install.ps1").read_bytes().decode("ascii")


# ── глас и картинки в genesis.exe (2026-10-15) ─────────────────────────────
# Операторът ползва genesis.exe на Windows, а native.yml инсталираше само
# [google,premium,signing,mobile]: /listen, /voice on и смаляването на
# картинки не работеха там. CI на Linux не може да билдне exe-то — тези
# проверки пазят конфигурацията; build.py проверява самото exe на Windows.

def _spec_literal(name: str):
    tree = ast.parse((ROOT / "packaging" / "genesis.spec").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{name} липсва в genesis.spec")


def _extra(name: str) -> list[str]:
    """Пакетите в [project.optional-dependencies] — без tomllib (няма го на 3.10)."""
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(rf"^{re.escape(name)} = \[(.*?)\]", text, re.MULTILINE | re.DOTALL)
    assert m, name
    return [re.split(r"[<>=!~\[ ]", p.strip().strip('"'))[0].lower()
            for p in m.group(1).split(",") if p.strip()]


_MODULE_OF = {"sounddevice": "sounddevice", "edge-tts": "edge_tts", "pillow": "PIL"}


def test_the_windows_build_installs_voice_and_vision() -> None:
    workflow = (ROOT / ".github" / "workflows" / "native.yml").read_text(encoding="utf-8")
    line = next(ln for ln in workflow.splitlines() if 'pip install ".[' in ln)
    extras = line.split('".[', 1)[1].split("]", 1)[0].split(",")
    assert {"voice", "vision"} <= set(extras), line
    # faster-whisper тегли ctranslate2 и модел от гигабайти — не в exe-то.
    assert "voice-local" not in extras and "all" not in extras


def test_the_spec_carries_every_package_of_voice_and_vision() -> None:
    media = _spec_literal("MEDIA_IMPORTS")
    for dist in _extra("voice") + _extra("vision"):
        assert _MODULE_OF[dist] in media, dist
    # Мързеливите импорти и данните, които анализът не вижда сам.
    assert {"_sounddevice", "_sounddevice_data", "_cffi_backend"} <= set(media["sounddevice"])
    assert {"aiohttp", "certifi"} <= set(media["edge_tts"])
    assert {"PIL.Image", "PIL.ImageOps"} <= set(media["PIL"])
    spec = (ROOT / "packaging" / "genesis.spec").read_text(encoding="utf-8")
    assert 'collect_data_files("certifi")' in spec
    assert "libportaudio" in spec and "raise SystemExit" in spec


def test_the_spec_keeps_faster_whisper_out() -> None:
    tree = ast.parse((ROOT / "packaging" / "genesis.spec").read_text(encoding="utf-8"))
    call = next(n for n in ast.walk(tree) if isinstance(n, ast.Call)
                and getattr(n.func, "id", "") == "Analysis")
    excludes = ast.literal_eval(next(k.value for k in call.keywords if k.arg == "excludes"))
    assert {"faster_whisper", "ctranslate2"} <= set(excludes)
    assert not any("whisper" in m for names in _spec_literal("MEDIA_IMPORTS").values() for m in names)


def test_the_smoke_test_checks_media_in_the_built_exe(monkeypatch) -> None:
    assert set(build.MEDIA_PACKAGES) == set(_spec_literal("MEDIA_IMPORTS"))
    source = (ROOT / "packaging" / "build.py").read_text(encoding="utf-8")
    assert 'run("-c", MEDIA_CHECK' in source
    # Минава като аргумент на командния ред на Windows.
    build.MEDIA_CHECK.encode("ascii")
    monkeypatch.setattr(sys, "platform", "win32")
    # На Windows не се гадае по средата на билда: и трите са задължителни.
    assert build.media_packages() == list(build.MEDIA_PACKAGES)


def test_the_media_check_passes_with_what_is_installed(monkeypatch, capsys) -> None:
    """Същият скрипт, който build.py пуска в exe-то — тук срещу изходния код.
    sounddevice не се внася в тестовете (истинско аудио устройство)."""
    need = [m for m in ("edge_tts", "PIL") if importlib.util.find_spec(m) is not None]
    if not need:
        pytest.skip("нито edge-tts, нито Pillow е инсталиран")
    monkeypatch.setattr(sys, "argv", ["-c", ",".join(need)])
    exec(compile(build.MEDIA_CHECK, "<media-check>", "exec"), {"__name__": "__main__"})  # noqa: S102
    assert "media-ok" in capsys.readouterr().out


@pytest.mark.parametrize("name", ["SSL_CTX", "_SSL_CTX"])
def test_media_check_accepts_both_edge_tts_context_names(name, tmp_path) -> None:
    """edge-tts 7.4 преименува `_SSL_CTX` на `SSL_CTX` и Windows билдът падаше на
    самата проверка, не на глас без CA (main от 2026-12-16, PR #138)."""
    pkg = tmp_path / "edge_tts"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "communicate.py").write_text(
        "class C:\n    def cert_store_stats(self):\n        return {'x509_ca': 140}\n"
        f"{name} = C()\n", encoding="utf-8")
    (tmp_path / "certifi.py").write_text("def where():\n    return __file__\n", encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(tmp_path)}
    out = subprocess.run([sys.executable, "-c", build.MEDIA_CHECK, "edge_tts"],
                         capture_output=True, text=True, env=env, timeout=60, check=False)
    assert out.returncode == 0 and "edge-tts ca 140" in out.stdout, out.stderr


# ── GitHub отказва за миг (2027-01-02) ─────────────────────────────────────
# Версия 494: всичко построено и зелено, а `gh release create` получи HTTP 500
# и никой не получи новата версия, докато стъпката не беше пусната наново.

def _publish_script() -> str:
    workflow = (ROOT / ".github" / "workflows" / "native.yml").read_text(encoding="utf-8")
    step = workflow.split("- name: Publish release\n", 1)[1].split("run: |\n", 1)[1].split("\n\n      # Older builds", 1)[0]
    return textwrap.dedent(step)


@pytest.mark.skipif(os.name == "nt", reason="стъпката върви на ubuntu-latest")
@pytest.mark.parametrize("fails, draft, rc, creates, deletes", [
    (0, "false", 0, 1, 0), (1, "", 0, 2, 0), (2, "true", 0, 3, 2), (9, "false", 1, 3, 0)])
def test_publishing_survives_a_short_github_failure(tmp_path, fails, draft, rc, creates, deletes) -> None:
    fake = tmp_path / "bin" / "gh"
    fake.parent.mkdir()
    fake.write_text(f"""#!/bin/bash
echo "$2" >> "{tmp_path}/calls"
case "$2" in
  view) echo "{draft}";;
  create) [ "$(grep -c create "{tmp_path}/calls")" -gt {fails} ];;
esac
""", encoding="utf-8")
    fake.chmod(0o755)
    (tmp_path / "dist").mkdir()
    env = {"PATH": f"{fake.parent}:{os.environ['PATH']}", "GITHUB_RUN_NUMBER": "1", "GITHUB_SHA": "a" * 40,
           "GITHUB_REPOSITORY": "o/r", "RETRY_SECONDS": "0"}
    run = subprocess.run(["bash", "-e", "-c", _publish_script()], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60, check=False)
    calls = (tmp_path / "calls").read_text(encoding="utf-8").split()
    assert (run.returncode, calls.count("create"), calls.count("delete")) == (rc, creates, deletes), run.stderr
