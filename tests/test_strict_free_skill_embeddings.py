"""Cloud-only skill lookup/save must not contact a local inference service.

All transport is synthetic. No local server, model, key or real inference is used.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from genesis_agent import embeddings as emb
from genesis_agent import paths, skill_loader, skills_manager


@pytest.fixture(params=["process", "dotenv", "override-off"])
def mode(request, tmp_path, monkeypatch):
    strict = request.param != "override-off"
    env = tmp_path / "settings.env"
    monkeypatch.setattr(paths, "ENV_FILES", (str(env),))
    monkeypatch.delenv("GENESIS_STRICT_FREE_CLOUD", raising=False)
    if request.param == "process":
        monkeypatch.setenv("GENESIS_STRICT_FREE_CLOUD", "1")
    else:
        env.write_text("GENESIS_STRICT_FREE_CLOUD=1\n", encoding="utf-8")
        if not strict:
            monkeypatch.setenv("GENESIS_STRICT_FREE_CLOUD", "0")

    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    for module in (skill_loader, skills_manager):
        monkeypatch.setattr(module, "SKILLS_DIR", skills_dir)
        monkeypatch.setattr(module, "SKILLS_ROOT", tmp_path)
    monkeypatch.setattr(skill_loader, "_SKILLS_INDEX_CACHE", None)
    monkeypatch.setattr(emb, "SKILLS_INDEX", skills_dir / "skills.json")
    monkeypatch.setattr(emb, "DB_PATH", tmp_path / "vectors.db")
    calls = []

    def get(url, **kwargs):
        calls.append(("GET", url))
        return SimpleNamespace(status_code=200,
                               json=lambda: {"models": [{"name": emb.MODEL}]})

    def post(url, **kwargs):
        calls.append(("POST", url))
        return SimpleNamespace(status_code=200, json=lambda: {"embedding": [1.0, 0.0]})

    monkeypatch.setattr(emb.requests, "get", get)
    monkeypatch.setattr(emb.requests, "post", post)
    return strict, calls


def test_skill_save_and_search_work_without_local_requests(mode):
    strict, calls = mode
    saved = skills_manager.save_skill(slug="invoice_total", code="print(42)",
                                      goal="Calculate invoice total")
    assert saved.is_file()
    assert json.loads(emb.SKILLS_INDEX.read_text(encoding="utf-8"))["skills"][0]["name"] == "invoice_total"
    hits = skill_loader.search_skills("invoice total", top_n=5)
    assert hits[0]["name"] == "invoice_total"
    if strict:
        assert calls == []
        assert not emb.DB_PATH.exists()
        assert skill_loader.search_skills("unrelated query") == []
        assert calls == []
    else:
        assert len(calls) >= 2
        assert all(method == "POST" and url == emb._OLLAMA_URL for method, url in calls)


def test_public_embedding_routes_skip_transport_and_preserve_index(mode):
    strict, calls = mode
    # Seed a cache row without any service request.
    emb._store("retained", "existing vector", [1.0, 0.0])
    emb.SKILLS_INDEX.write_text(json.dumps({"skills": [{"name": "new", "description": "new skill"}]}),
                                encoding="utf-8")
    if strict:
        assert emb.available() is False
        assert emb.embed("text") is None
        assert emb.semantic_search("text") == []
        assert emb.semantic_duplicate("text") is None
        assert emb.index_skill("new", "text") is False
        assert emb.reindex_all() == 0
        assert calls == []
        assert emb._all_vectors() == [("retained", [1.0, 0.0])]
    else:
        assert emb.available() is True
        assert emb.embed("text") == [1.0, 0.0]
        assert emb.reindex_all() == 1
        assert emb._all_vectors() == [("new", [1.0, 0.0])]
        assert calls[0] == ("GET", "http://localhost:11434/api/tags")
        assert all(method == "POST" and url == emb._OLLAMA_URL for method, url in calls[1:])
