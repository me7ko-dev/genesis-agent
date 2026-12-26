"""Local model precedence, without a live Ollama server."""

import pytest

from genesis_agent import brain, paths


@pytest.mark.parametrize(
    "process, project, home, expected, selected",
    [
        (None, "", "", "qwen2.5-coder:3b", "other:7b"),
        (None, "", "home:9b", "home:9b", "home:9b"),
        (None, "project:7b", "home:9b", "project:7b", "project:7b"),
        ("user:4b", "project:7b", "home:9b", "user:4b", "user:4b"),
        ("", "project:7b", "home:9b", "", None),
        (None, "missing:9b", "", "missing:9b", None),
        (None, "qwen2.5-coder:3b", "", "qwen2.5-coder:3b", None),
    ],
)
def test_restore_and_fallback(monkeypatch, tmp_path, process, project, home, expected, selected):
    key = "GENESIS_LOCAL_MODEL"
    files = [tmp_path / "project.env", tmp_path / "home.env"]
    for path, model in zip(files, (project, home)):
        path.write_text(f'{key}="{model}"\n', encoding="utf-8-sig")
    monkeypatch.setattr(paths, "ENV_FILES", tuple(map(str, files)))
    monkeypatch.delenv(key, raising=False)
    if process is not None:
        monkeypatch.setenv(key, process)
    monkeypatch.delenv("GENESIS_LOCAL_ONLY", raising=False)
    monkeypatch.setattr(brain, "LOCAL_MODEL", "before")
    monkeypatch.setattr(brain, "_load_keys", dict)
    monkeypatch.setattr(brain, "_load_chain", list)
    models = ["other:7b", "home:9b", "project:7b", "user:4b"]
    monkeypatch.setattr(brain, "_ollama_installed", lambda: models)
    monkeypatch.setattr(brain, "_installed_local_tier", lambda names: names[0])

    brain.set_local_only("other:7b")
    assert brain.Brain().local["model"] == "other:7b"
    brain.set_local_only(None)
    assert brain.LOCAL_MODEL == expected
    assert (brain.Brain().local or {}).get("model") == selected
