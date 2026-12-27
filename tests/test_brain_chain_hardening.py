"""Brain веригата през истинския HTTP път (одит 2026-10-11): всеки тест подменя
само `_post_with_deadline` (мрежата) и веригата, а ключове, cooldown-и, превод
на съобщенията и отчетът на разхода минават през истинския код."""
from __future__ import annotations

import json
import time

import pytest

from genesis_agent import brain

# Истинската проверка — автоматичната фикстура долу я подменя с „няма ollama“.
_REAL_LOCAL_AVAILABLE = brain._local_available


class FakeResp:
    def __init__(self, status: int, body, headers: dict | None = None) -> None:
        self.status_code = status
        self._body = body
        self.headers = headers or {}
        self.text = body if isinstance(body, str) else json.dumps(body)

    def json(self):
        return json.loads(self._body) if isinstance(self._body, str) else self._body


def ok(content=None, tool_calls=None, finish="stop", usage=None) -> FakeResp:
    msg: dict = {"role": "assistant", "content": content}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return FakeResp(200, {"choices": [{"message": msg, "finish_reason": finish}],
                          "usage": usage or {"prompt_tokens": 10, "completion_tokens": 5}})


def chain(*entries) -> list[dict]:
    return [{"provider": p, "model": m, "size_b": 120, "supports_tools": True} for p, m in entries]


_KEY_ENVS = ("GROQ_API_KEY", "NVIDIA_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY",
             "GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_LOCATION")


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    monkeypatch.setattr(brain, "_EXHAUSTED", {})
    monkeypatch.setattr(brain, "_KEY_429_MODELS", {})
    monkeypatch.setattr(brain, "ENV_FILES", ())
    monkeypatch.setattr("genesis_agent.paths.ENV_FILES", ())
    monkeypatch.setattr(brain, "_local_available", lambda m: False)
    for base in _KEY_ENVS:
        monkeypatch.delenv(base, raising=False)
        for i in range(2, 11):
            monkeypatch.delenv(f"{base}_{i}", raising=False)
    # Статистиката на доставчиците не бива да пренарежда фалшивите вериги.
    monkeypatch.setattr("genesis_agent.provider_stats.deprioritize_flaky", lambda c: c)
    yield


def _route(monkeypatch, handler) -> list:
    seen: list = []

    def post(url, *, headers, json, timeout):
        seen.append((json["model"], headers.get("Authorization", "")[-2:]))
        return handler(json)

    monkeypatch.setattr(brain, "_post_with_deadline", post)
    return seen


# ── F1: няколко ключа (GROQ_API_KEY + _2 + _3) ────────────────────────────────

def test_a_tpm_429_on_one_model_does_not_take_down_every_key_for_every_model(monkeypatch) -> None:
    monkeypatch.setattr(brain, "_load_chain",
                        lambda: chain(("groq", "A"), ("groq", "B"), ("nvidia", "C")))
    for k, v in (("GROQ_API_KEY", "g1"), ("GROQ_API_KEY_2", "g2"), ("GROQ_API_KEY_3", "g3"),
                 ("NVIDIA_API_KEY", " n")):
        monkeypatch.setenv(k, v)

    def handler(payload):
        if payload["model"] == "A":
            return FakeResp(429, {"error": {"message": "Rate limit reached for model A (TPM)"}})
        return ok("ok " + payload["model"])

    seen = _route(monkeypatch, handler)
    r = brain.Brain(use_local=False).complete([{"role": "user", "content": "hi"}])
    assert r.raw_text == "ok B"
    assert seen == [("A", "g1"), ("A", "g2"), ("A", "g3"), ("B", "g1")]
    # Ключовете остават здрави за другите модели.
    assert not any(brain._is_exhausted(f"key::GROQ_API_KEY#{i}") for i in (1, 2, 3))


def test_a_second_models_429_on_the_same_key_still_stops_that_key(monkeypatch) -> None:
    b = brain.Brain.__new__(brain.Brain)
    b.timeout = 30

    def fake_http(base_url, key, model, messages, timeout, tools=None, extra=None):
        raise RuntimeError("HTTP_429: rate limited")

    monkeypatch.setattr(b, "_http", fake_http)
    for model in ("A", "B"):
        with pytest.raises(RuntimeError):
            b._call_rotating("https://x", "GROQ_API_KEY", model, [], None, ["g1", "g2"])
    assert brain._is_exhausted("key::GROQ_API_KEY#1")
    assert brain._is_exhausted("key::GROQ_API_KEY#2")


def test_a_401_still_stops_the_whole_rotating_key_at_once(monkeypatch) -> None:
    b = brain.Brain.__new__(brain.Brain)
    b.timeout = 30
    calls: list[str] = []

    def fake_http(base_url, key, model, messages, timeout, tools=None, extra=None):
        calls.append(key)
        if key == "g1":
            raise RuntimeError("HTTP_401: invalid key")
        return "ok", None

    monkeypatch.setattr(b, "_http", fake_http)
    assert b._call_rotating("https://x", "GROQ_API_KEY", "A", [], None, ["g1", "g2"]) == ("ok", None)
    assert brain._is_exhausted("key::GROQ_API_KEY#1")


def test_a_vertex_429_on_one_model_leaves_the_project_for_another_model(monkeypatch) -> None:
    from genesis_agent import vertex_auth
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "p1")
    monkeypatch.setattr(vertex_auth, "auth_available", lambda: True)
    monkeypatch.setattr(vertex_auth, "token", lambda p: "tok")
    seen: list[str] = []

    def fake_http(self, base_url, key, model, messages, timeout, tools=None, extra=None):
        seen.append(model)
        if model == "A":
            raise RuntimeError("HTTP_429: RESOURCE_EXHAUSTED")
        return "ok", None

    monkeypatch.setattr(brain.Brain, "_http", fake_http)
    b = brain.Brain(use_local=False)
    with pytest.raises(RuntimeError, match="HTTP_429"):
        b._call("vertex", "A", [{"role": "user", "content": "x"}])
    assert b._call("vertex", "B", [{"role": "user", "content": "x"}]) == ("ok", None)
    assert seen == ["A", "B"]


# ── F2: Brain чете .env като paths.read_env_files ────────────────────────────

def test_brain_reads_the_same_keys_as_paths_from_a_bom_and_a_quoted_hash(monkeypatch, tmp_path) -> None:
    from genesis_agent import paths
    env = tmp_path / ".env"
    # PowerShell 5.1 / стар Notepad: UTF-8 с BOM пред първия ключ.
    env.write_bytes('GROQ_API_KEY=gsk_real\nOPENAI_API_KEY="sk-proj #1"\n'
                    'export NVIDIA_API_KEY=nv  # бележка\n'.encode("utf-8-sig"))
    monkeypatch.setattr(brain, "ENV_FILES", (str(env),))
    monkeypatch.setattr(paths, "ENV_FILES", (str(env),))
    b = brain.Brain(use_local=False)
    for name in ("GROQ_API_KEY", "OPENAI_API_KEY", "NVIDIA_API_KEY"):
        assert b._provider_key(name) == paths.read_env_files(name), name
    assert b._provider_key("GROQ_API_KEY") == "gsk_real"
    assert b._provider_key("OPENAI_API_KEY") == "sk-proj #1"
    assert b._provider_key("NVIDIA_API_KEY") == "nv"


# ── F3: прескочен заради ключа модел не получава свой 300 s cooldown ─────────

def test_a_model_skipped_for_its_keys_cooldown_is_back_when_the_key_is(monkeypatch) -> None:
    monkeypatch.setattr(brain, "_load_chain",
                        lambda: chain(("groq", "A"), ("groq", "B"), ("nvidia", "C")))
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.setenv("NVIDIA_API_KEY", " n")
    clock = [1_000_000.0]
    monkeypatch.setattr(brain.time, "time", lambda: clock[0])
    monkeypatch.setattr(brain.time, "sleep", lambda s: None)
    brain._EXHAUSTED["key::GROQ_API_KEY"] = clock[0] + 1
    seen = _route(monkeypatch, lambda p: ok("от " + p["model"]))
    b = brain.Brain(use_local=False)
    assert b.complete([{"role": "user", "content": "hi"}]).raw_text == "от C"
    assert not brain._is_exhausted("groq::A") and not brain._is_exhausted("groq::B")
    clock[0] += 1.1
    seen.clear()
    assert b.complete([{"role": "user", "content": "hi"}]).raw_text == "от A"
    assert [m for m, _ in seen] == ["A"]


def test_a_model_skipped_because_all_rotating_keys_cool_down_is_not_marked(monkeypatch) -> None:
    monkeypatch.setattr(brain, "_load_chain", lambda: chain(("groq", "A"), ("nvidia", "C")))
    monkeypatch.setenv("GROQ_API_KEY", "g1")
    monkeypatch.setenv("GROQ_API_KEY_2", "g2")
    monkeypatch.setenv("NVIDIA_API_KEY", " n")
    brain._mark_exhausted("key::GROQ_API_KEY#1")
    brain._mark_exhausted("key::GROQ_API_KEY#2")
    _route(monkeypatch, lambda p: ok("от " + p["model"]))
    assert brain.Brain(use_local=False).complete([{"role": "user", "content": "hi"}]).raw_text == "от C"
    assert "groq::A" not in brain._EXHAUSTED


# ── F4: отрязан на тавана tool_call и платен празен отговор ──────────────────

_TOOLS = [{"type": "function", "function": {"name": "WRITE_FILE", "parameters": {"type": "object"}}}]


def _usage_rows(monkeypatch) -> list:
    rows: list = []
    monkeypatch.setattr("genesis_agent.budget.record_usage",
                        lambda **kw: rows.append((kw["model"], kw["completion_tokens"])))
    return rows


def test_tool_call_arguments_cut_at_max_tokens_go_to_the_next_model(monkeypatch) -> None:
    monkeypatch.setattr(brain, "_load_chain", lambda: chain(("groq", "A"), ("nvidia", "C")))
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.setenv("NVIDIA_API_KEY", " n")
    cut = json.dumps({"path": "app.py", "content": "x = 1\n" * 50})[:120]
    good = json.dumps({"path": "app.py", "content": "x = 1\n"})

    def handler(p):
        args = cut if p["model"] == "A" else good
        tc = [{"id": "c1", "type": "function", "function": {"name": "WRITE_FILE", "arguments": args}}]
        return ok(None, tool_calls=tc, finish="length" if p["model"] == "A" else "tool_calls",
                  usage={"prompt_tokens": 3000, "completion_tokens": 4096 if p["model"] == "A" else 40})

    seen = _route(monkeypatch, handler)
    rows = _usage_rows(monkeypatch)
    r = brain.Brain(use_local=False).complete([{"role": "user", "content": "напиши app.py"}], tools=_TOOLS)
    assert [m for m, _ in seen] == ["A", "C"]
    assert json.loads(r.tool_calls[0]["function"]["arguments"])["path"] == "app.py"
    assert rows == [("A", 4096), ("C", 40)]
    assert not brain._is_exhausted("groq::A")   # таванът не е изчерпана квота


def test_complete_tool_call_arguments_with_length_are_still_accepted(monkeypatch) -> None:
    monkeypatch.setattr(brain, "_load_chain", lambda: chain(("groq", "A"), ("nvidia", "C")))
    monkeypatch.setenv("GROQ_API_KEY", "g")
    args = json.dumps({"path": "a.py", "content": "x"})
    tc = [{"id": "c1", "type": "function", "function": {"name": "WRITE_FILE", "arguments": args}}]
    seen = _route(monkeypatch, lambda p: ok(None, tool_calls=tc, finish="length"))
    r = brain.Brain(use_local=False).complete([{"role": "user", "content": "x"}], tools=_TOOLS)
    assert [m for m, _ in seen] == ["A"] and r.tool_calls


def test_a_whole_call_with_a_regex_escape_and_length_is_accepted(monkeypatch) -> None:
    """Ревю 2026-10-11: `"\\d{4}"` в регекс код е невалиден JSON escape, който
    цикълът поправя (load_tool_arguments); с finish_reason=length plain
    json.loads го обявяваше за отрязан и ходът падаше към следващия модел."""
    monkeypatch.setattr(brain, "_load_chain", lambda: chain(("groq", "A"), ("nvidia", "C")))
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.setenv("NVIDIA_API_KEY", " n")
    args = '{"path": "a.py", "content": "import re\\nYEAR = re.compile(r\\"\\d{4}\\")\\n"}'
    tc = [{"id": "c1", "type": "function", "function": {"name": "WRITE_FILE", "arguments": args}}]
    seen = _route(monkeypatch, lambda p: ok(None, tool_calls=tc, finish="length"))
    r = brain.Brain(use_local=False).complete([{"role": "user", "content": "x"}], tools=_TOOLS)
    assert [m for m, _ in seen] == ["A"] and r.tool_calls


def test_a_write_cut_on_every_model_reaches_the_loop_after_one_pass(monkeypatch) -> None:
    """Ревю 2026-10-11: файл, по-голям от тавана на ВСИЧКИ модели, правеше
    2 кръга × цялата верига (4 платени заявки), 8 s пауза и „Error: …
    HTTP_TRUNCATED“. Отрязаният call стига до цикъла след един кръг."""
    monkeypatch.setattr(brain, "_load_chain", lambda: chain(("groq", "A"), ("nvidia", "C")))
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.setenv("NVIDIA_API_KEY", " n")
    slept: list = []
    monkeypatch.setattr(brain.time, "sleep", slept.append)
    cut = json.dumps({"path": "big.py", "content": "x = 1\n" * 50})[:120]

    def handler(p):
        tc = [{"id": "c1", "type": "function", "function": {"name": "WRITE_FILE", "arguments": cut}}]
        return ok(None, tool_calls=tc, finish="length",
                  usage={"prompt_tokens": 3000, "completion_tokens": 4096})

    seen = _route(monkeypatch, handler)
    rows = _usage_rows(monkeypatch)
    r = brain.Brain(use_local=False).complete([{"role": "user", "content": "напиши big.py"}], tools=_TOOLS)
    assert [m for m, _ in seen] == ["A", "C"] and slept == []
    assert r.tool_calls and r.tool_calls[0]["function"]["arguments"] == cut
    assert not r.raw_text.startswith("Error:")
    assert rows == [("A", 4096), ("C", 4096)]   # всеки отрязан отговор е платен веднъж


def test_a_cut_write_waits_for_a_model_whose_cooldown_ends_within_the_pause(monkeypatch) -> None:
    """Ревю 2026-10-11 (F4): ранното спиране след отрязан WRITE_FILE не
    гледаше моделите, пропуснати заради cooldown — C с 5 s оставащи (Groq TPM
    429) не получаваше втори кръг и ходът връщаше отрязания call на A."""
    clock = [1_000_000.0]
    slept: list = []
    monkeypatch.setattr(brain.time, "time", lambda: clock[0])
    monkeypatch.setattr(brain.time, "sleep", lambda s: (slept.append(s), clock.__setitem__(0, clock[0] + s)))
    monkeypatch.setattr(brain, "_load_chain", lambda: chain(("groq", "A"), ("nvidia", "C")))
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.setenv("NVIDIA_API_KEY", " n")
    brain._EXHAUSTED["nvidia::C"] = clock[0] + 5
    cut = json.dumps({"path": "app.py", "content": "x = 1\n" * 50})[:120]
    good = json.dumps({"path": "app.py", "content": "x = 1\n"})

    def handler(p):
        args = cut if p["model"] == "A" else good
        tc = [{"id": "c1", "type": "function", "function": {"name": "WRITE_FILE", "arguments": args}}]
        return ok(None, tool_calls=tc, finish="length" if p["model"] == "A" else "tool_calls")

    seen = _route(monkeypatch, handler)
    r = brain.Brain(use_local=False).complete([{"role": "user", "content": "напиши app.py"}], tools=_TOOLS)
    assert slept == [8] and [m for m, _ in seen][-1] == "C"
    assert r.tool_calls[0]["function"]["arguments"] == good


def test_a_cut_write_with_only_long_cooldowns_still_stops_after_one_pass(monkeypatch) -> None:
    """Обратната страна: cooldown, който не свършва в паузата, не купува
    платен втори кръг на отрязания модел (ревю 2026-10-11)."""
    clock = [1_000_000.0]
    slept: list = []
    monkeypatch.setattr(brain.time, "time", lambda: clock[0])
    monkeypatch.setattr(brain.time, "sleep", lambda s: (slept.append(s), clock.__setitem__(0, clock[0] + s)))
    monkeypatch.setattr(brain, "_load_chain", lambda: chain(("groq", "A"), ("nvidia", "C")))
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.setenv("NVIDIA_API_KEY", " n")
    brain._EXHAUSTED["nvidia::C"] = clock[0] + 290
    cut = json.dumps({"path": "app.py", "content": "x = 1\n" * 50})[:120]
    tc = [{"id": "c1", "type": "function", "function": {"name": "WRITE_FILE", "arguments": cut}}]
    seen = _route(monkeypatch, lambda p: ok(None, tool_calls=tc, finish="length"))
    r = brain.Brain(use_local=False).complete([{"role": "user", "content": "напиши app.py"}], tools=_TOOLS)
    assert slept == [] and [m for m, _ in seen] == ["A"]
    assert r.tool_calls[0]["function"]["arguments"] == cut


def test_an_empty_but_paid_reply_is_recorded_in_the_budget(monkeypatch) -> None:
    monkeypatch.setattr(brain, "_load_chain", lambda: chain(("groq", "A"), ("nvidia", "C")))
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.setenv("NVIDIA_API_KEY", " n")

    def handler(p):
        if p["model"] == "A":
            return FakeResp(200, {"choices": [{"message": {"role": "assistant", "content": "",
                                                           "reasoning": "r" * 9000},
                                               "finish_reason": "length"}],
                                  "usage": {"prompt_tokens": 3500, "completion_tokens": 4096}})
        return ok("от C", usage={"prompt_tokens": 3500, "completion_tokens": 50})

    _route(monkeypatch, handler)
    rows = _usage_rows(monkeypatch)
    assert brain.Brain(use_local=False).complete([{"role": "user", "content": "hi"}]).raw_text == "от C"
    assert rows == [("A", 4096), ("C", 50)]


# ── F5: повреден HTTP 200 не излиза от complete() като изключение ────────────

@pytest.mark.parametrize("body, expected", [
    ({"choices": [{"message": None, "finish_reason": "error",
                   "error": {"code": 502, "message": "upstream error"}}]}, "от C"),
    ({"choices": [{"message": {"role": "assistant",
                               "content": [{"type": "text", "text": "здрасти"}, {"type": "image"}]},
                   "finish_reason": "stop"}]}, "здрасти"),
    ({"choices": [{"message": {"role": "assistant", "content": {"text": "?"}},
                   "finish_reason": "stop"}]}, "от C"),
], ids=["message-null", "content-parts", "content-dict"])
def test_a_malformed_200_falls_through_or_is_read_as_text(monkeypatch, body, expected) -> None:
    monkeypatch.setattr(brain, "_load_chain", lambda: chain(("openrouter", "A"), ("nvidia", "C")))
    monkeypatch.setenv("OPENROUTER_API_KEY", "o")
    monkeypatch.setenv("NVIDIA_API_KEY", " n")
    _route(monkeypatch, lambda p: FakeResp(200, body) if p["model"] == "A" else ok("от C"))
    assert brain.Brain(use_local=False).complete([{"role": "user", "content": "hi"}]).raw_text == expected


# ── F6: 429 с подсказка от сървъра (retry-after / „try again in 1.2s“) ───────

_TPM = ("Rate limit reached for model openai/gpt-oss-120b on tokens per minute (TPM). "
        "Please try again in 1.2s.")


@pytest.mark.parametrize("headers, message, low, high", [
    ({"retry-after": "2"}, _TPM, 1, 10),
    ({}, _TPM, 1, 10),
    ({}, "Rate limit reached. Please try again in 1m30.5s.", 85, 95),
    ({}, "Rate limit reached. Please try again in 450ms.", 1, 10),
    ({"retry-after": "86400"}, "daily quota", 299, 300),
    ({}, "Rate limit exceeded", 299, 300),
], ids=["header", "body-seconds", "body-minutes", "body-ms", "huge-header", "no-hint"])
def test_a_429_cooldown_follows_the_servers_hint(monkeypatch, headers, message, low, high) -> None:
    monkeypatch.setattr(brain, "_load_chain", lambda: chain(("groq", "A"), ("groq", "B")))
    monkeypatch.setenv("GROQ_API_KEY", "g")
    clock = [1_000_000.0]
    monkeypatch.setattr(brain.time, "time", lambda: clock[0])

    def handler(p):
        if p["model"] == "A":
            return FakeResp(429, {"error": {"message": message}}, headers=headers)
        return ok("от " + p["model"])

    _route(monkeypatch, handler)
    assert brain.Brain(use_local=False).complete([{"role": "user", "content": "hi"}]).raw_text == "от B"
    left = brain._EXHAUSTED["groq::A"] - clock[0]
    assert low <= left <= high, left


def test_a_short_429_lets_the_start_model_answer_again_seconds_later(monkeypatch) -> None:
    monkeypatch.setattr(brain, "_load_chain", lambda: chain(("groq", "A"), ("groq", "B")))
    monkeypatch.setenv("GROQ_API_KEY", "g")
    clock = [1_000_000.0]
    monkeypatch.setattr(brain.time, "time", lambda: clock[0])
    answers = iter([FakeResp(429, {"error": {"message": _TPM}}, headers={"retry-after": "2"}),
                    ok("от A")])
    seen = _route(monkeypatch, lambda p: next(answers) if p["model"] == "A" else ok("от B"))
    b = brain.Brain(use_local=False)
    assert b.complete([{"role": "user", "content": "hi"}]).raw_text == "от B"
    clock[0] += 11
    assert b.complete([{"role": "user", "content": "hi"}]).raw_text == "от A"
    assert [m for m, _ in seen] == ["A", "B", "A"]


# ── F7: излишните 8 s паузи ──────────────────────────────────────────────────

@pytest.fixture
def _slept(monkeypatch) -> list:
    monkeypatch.setattr(brain, "_load_chain", lambda: chain(("groq", "A"), ("nvidia", "C")))
    monkeypatch.setattr(brain, "_load_light_chain", lambda: chain(("groq", "small")))
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.setenv("NVIDIA_API_KEY", " n")
    slept: list = []
    monkeypatch.setattr(brain.time, "sleep", slept.append)
    return slept


# ── Вълна 2 (e2e 2026-10-11): отрязан на тавана и коя грешка вижда операторът ─

def _cut_write(p) -> FakeResp:
    cut = json.dumps({"path": "big.py", "content": "x = 1\n" * 50})[:120]
    tc = [{"id": "c1", "type": "function", "function": {"name": "WRITE_FILE", "arguments": cut}}]
    return ok(None, tool_calls=tc, finish="length",
              usage={"prompt_tokens": 900, "completion_tokens": 4096})


@pytest.fixture
def _groq_only(monkeypatch) -> list:
    """Само groq има ключ — стартовият модел по подразбиране; nvidia след него
    е „skip: no NVIDIA_API_KEY configured“."""
    monkeypatch.setattr(brain, "_load_chain", lambda: chain(("groq", "A"), ("nvidia", "C")))
    monkeypatch.setenv("GROQ_API_KEY", "g")
    slept: list = []
    monkeypatch.setattr(brain.time, "sleep", slept.append)
    return slept


def test_the_chain_error_names_the_real_failure_not_a_later_skip(monkeypatch, _groq_only) -> None:
    seen = _route(monkeypatch, lambda p: FakeResp(400, {"error": {"message": "bad request x"}}))
    r = brain.Brain(use_local=False).complete([{"role": "user", "content": "hi"}])
    assert [m for m, _ in seen] == ["A", "A"]
    assert r.raw_text.startswith("Error: цялата верига е изчерпана | последна: HTTP_400")


def test_a_cut_reply_does_not_mark_the_provider_unhealthy(monkeypatch, _slept) -> None:
    calls: list = []
    monkeypatch.setattr("genesis_agent.provider_stats.record_call",
                        lambda prov, lat, success: calls.append((prov, success)))
    rows = _usage_rows(monkeypatch)
    _route(monkeypatch, lambda p: _cut_write(p) if p["model"] == "A" else ok("от C"))
    r = brain.Brain(use_local=False).complete([{"role": "user", "content": "x"}], tools=_TOOLS)
    assert r.raw_text == "от C"
    assert calls == [("nvidia", True)]
    assert rows[0] == ("A", 4096)          # отрязаният пак е платен


def test_a_round_with_every_model_cooling_down_does_not_pause(monkeypatch, _slept) -> None:
    for k in ("groq::A", "nvidia::C"):
        brain._EXHAUSTED[k] = time.time() + 290
    seen = _route(monkeypatch, lambda p: ok("x"))
    r = brain.Brain(use_local=False).complete([{"role": "user", "content": "hi"}])
    assert seen == [] and _slept == []
    assert "cooldown" in r.raw_text and "неизвестна грешка" not in r.raw_text


def test_a_cooldown_ending_within_the_pause_still_gets_the_second_round(monkeypatch, _slept) -> None:
    clock = [1_000_000.0]
    monkeypatch.setattr(brain.time, "time", lambda: clock[0])
    monkeypatch.setattr(brain.time, "sleep", lambda s: (_slept.append(s), clock.__setitem__(0, clock[0] + s)))
    brain._EXHAUSTED["groq::A"] = clock[0] + 3
    brain._EXHAUSTED["nvidia::C"] = clock[0] + 290
    _route(monkeypatch, lambda p: ok("от " + p["model"]))
    assert brain.Brain(use_local=False).complete([{"role": "user", "content": "hi"}]).raw_text == "от A"
    assert _slept == [8]


@pytest.mark.parametrize("unrelated", ["openrouter::other", "groq::small",
                                       "key::OPENROUTER_API_KEY#2::x", "key::GROQ_API_KEY#1::A"])
def test_a_cooldown_outside_this_chain_does_not_buy_a_second_round(monkeypatch, _slept,
                                                                   unrelated) -> None:
    """Ревю 2026-10-11: „най-рано“ се смяташе по ЦЕЛИЯ _EXHAUSTED — чужд модел,
    лекият модел или (ключ#n, модел), който веригата не ползва (тук ключът е
    един), даваха 8 s пауза и празен втори кръг с „неизвестна грешка“."""
    clock = [1_000_000.0]
    monkeypatch.setattr(brain.time, "time", lambda: clock[0])
    monkeypatch.setattr(brain.time, "sleep", lambda s: (_slept.append(s), clock.__setitem__(0, clock[0] + s)))
    for k in ("groq::A", "nvidia::C"):
        brain._EXHAUSTED[k] = clock[0] + 290
    brain._EXHAUSTED[unrelated] = clock[0] + 3
    seen = _route(monkeypatch, lambda p: ok("x"))
    r = brain.Brain(use_local=False).complete([{"role": "user", "content": "hi"}])
    assert seen == [] and _slept == []
    assert "cooldown" in r.raw_text and "неизвестна грешка" not in r.raw_text


def test_a_key_cooldown_ending_within_the_pause_gets_the_second_round(monkeypatch, _slept) -> None:
    clock = [1_000_000.0]
    monkeypatch.setattr(brain.time, "time", lambda: clock[0])
    monkeypatch.setattr(brain.time, "sleep", lambda s: (_slept.append(s), clock.__setitem__(0, clock[0] + s)))
    brain._EXHAUSTED["key::GROQ_API_KEY"] = clock[0] + 3
    brain._EXHAUSTED["nvidia::C"] = clock[0] + 290
    _route(monkeypatch, lambda p: ok("от " + p["model"]))
    assert brain.Brain(use_local=False).complete([{"role": "user", "content": "hi"}]).raw_text == "от A"
    assert _slept == [8]


def test_a_short_key_cooldown_does_not_hide_a_long_model_cooldown(monkeypatch, _slept) -> None:
    clock = [1_000_000.0]
    monkeypatch.setattr(brain.time, "time", lambda: clock[0])
    monkeypatch.setattr(brain.time, "sleep", lambda s: (_slept.append(s), clock.__setitem__(0, clock[0] + s)))
    brain._EXHAUSTED["key::GROQ_API_KEY"] = clock[0] + 3
    for k in ("groq::A", "nvidia::C"):
        brain._EXHAUSTED[k] = clock[0] + 290
    seen = _route(monkeypatch, lambda p: ok("x"))
    r = brain.Brain(use_local=False).complete([{"role": "user", "content": "hi"}])
    assert seen == [] and _slept == [] and "cooldown" in r.raw_text


def test_vertex_without_a_token_is_not_reported_as_a_cooldown(monkeypatch, _slept) -> None:
    """Ревю 2026-10-11 (F7): _call_vertex казваше „all cooling down“ и при
    изтекли ADC без нито един проект в cooldown. Vertex влизаше в `cooled` с
    0 s оставащи → 8 s пауза, празен втори кръг и „най-рано след 0 s“."""
    from genesis_agent import vertex_auth
    clock = [1_000_000.0]
    monkeypatch.setattr(brain.time, "time", lambda: clock[0])
    monkeypatch.setattr(brain.time, "sleep", lambda s: (_slept.append(s), clock.__setitem__(0, clock[0] + s)))
    monkeypatch.setattr(brain, "_load_chain", lambda: chain(("vertex", "V"), ("nvidia", "C")))
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "p1")
    monkeypatch.setattr(vertex_auth, "auth_available", lambda: True)
    monkeypatch.setattr(vertex_auth, "token", lambda p: None)
    brain._EXHAUSTED["nvidia::C"] = clock[0] + 290
    seen = _route(monkeypatch, lambda p: ok("x"))
    r = brain.Brain(use_local=False).complete([{"role": "user", "content": "hi"}])
    assert seen == [] and _slept == []
    assert "290 s" in r.raw_text


def test_vertex_with_every_project_cooling_down_still_says_so(monkeypatch) -> None:
    from genesis_agent import vertex_auth
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "p1")
    monkeypatch.setattr(vertex_auth, "auth_available", lambda: True)
    monkeypatch.setattr(vertex_auth, "token", lambda p: "tok")
    brain._EXHAUSTED["key::VERTEX#1"] = time.time() + 60
    b = brain.Brain(use_local=False)
    with pytest.raises(RuntimeError, match="cooling down"):
        b._call("vertex", "V", [{"role": "user", "content": "x"}])
    assert 55 < b._cooldown_left("vertex", "V") <= 60


def test_the_light_route_walks_the_chain_once(monkeypatch, _slept) -> None:
    import requests

    def down(p):
        raise requests.exceptions.ConnectionError("network down")

    seen = _route(monkeypatch, down)
    r = brain.Brain(light=True, use_local=False).complete([{"role": "user", "content": "hi"}])
    assert r.raw_text.startswith("Error:")
    assert [m for m, _ in seen] == ["small", "A", "C"] and _slept == []


def test_a_light_chat_turn_with_the_network_down_waits_one_pause_at_most(monkeypatch, _slept) -> None:
    import requests

    import genesis_terminal_agent as gta

    def down(p):
        raise requests.exceptions.ConnectionError("network down")

    _route(monkeypatch, down)
    monkeypatch.setattr(gta, "_CODING_MODE", False)
    monkeypatch.setattr(gta, "current_provider", "groq")
    monkeypatch.setattr(gta, "current_model_id", "A")
    text, _calls = gta.ask_genesis([{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}])
    assert sum(_slept) <= 8 and "network down" in text


# ── F8: native tool история без `tools` се превежда в текст ─────────────────

_TOOL_HISTORY = [
    {"role": "system", "content": "sys"},
    {"role": "user", "content": "колко файла има в папката?"},
    {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function",
        "function": {"name": "LIST_DIR", "arguments": "{\"path\": \".\"}"}}]},
    {"role": "tool", "tool_call_id": "c1", "name": "LIST_DIR", "content": "a.py\nb.py"},
    {"role": "assistant", "content": "Два файла."},
    {"role": "user", "content": "благодаря!"},
]


def test_a_call_without_tools_never_sends_native_tool_history(monkeypatch) -> None:
    monkeypatch.setattr(brain, "_load_chain", lambda: chain(("groq", "A")))
    monkeypatch.setattr(brain, "_load_light_chain", lambda: chain(("groq", "small")))
    monkeypatch.setenv("GROQ_API_KEY", "g")
    sent: list = []
    monkeypatch.setattr(brain, "_post_with_deadline",
                        lambda url, **kw: (sent.append(kw["json"]), ok("моля"))[1])
    assert brain.Brain(light=True, use_local=False).complete(_TOOL_HISTORY, tools=None).raw_text == "моля"
    payload = sent[0]
    assert "tools" not in payload
    assert all(m["role"] != "tool" and not m.get("tool_calls") for m in payload["messages"])
    assert any("LIST_DIR" in (m.get("content") or "") for m in payload["messages"])
    assert any("a.py" in (m.get("content") or "") for m in payload["messages"])


def test_a_plain_history_without_tools_is_sent_unchanged(monkeypatch) -> None:
    monkeypatch.setattr(brain, "_load_chain", lambda: chain(("groq", "A")))
    monkeypatch.setenv("GROQ_API_KEY", "g")
    sent: list = []
    monkeypatch.setattr(brain, "_post_with_deadline",
                        lambda url, **kw: (sent.append(kw["json"]), ok("моля"))[1])
    plain = [{"role": "system", "content": "sys"}, {"role": "user", "content": "здрасти"}]
    brain.Brain(use_local=False).complete(plain)
    assert sent[0]["messages"] == plain


# ── F9: Vertex проектът от ~/.genesis/.env ───────────────────────────────────

def test_a_vertex_project_set_only_in_the_env_file_is_used(monkeypatch, tmp_path) -> None:
    from genesis_agent import paths, vertex_auth
    env = tmp_path / ".env"
    env.write_text("GOOGLE_CLOUD_PROJECT=my-proj\nGOOGLE_CLOUD_PROJECT_2=second\n"
                   "GOOGLE_CLOUD_LOCATION=europe-west4\n", encoding="utf-8")
    monkeypatch.setattr(brain, "ENV_FILES", (str(env),))
    monkeypatch.setattr(paths, "ENV_FILES", (str(env),))
    monkeypatch.setattr(vertex_auth, "auth_available", lambda: True)
    monkeypatch.setattr(vertex_auth, "token", lambda p: "tok")
    assert vertex_auth.projects() == ["my-proj", "second"]
    assert vertex_auth.location() == "europe-west4"
    urls: list[str] = []

    def fake_http(self, base_url, key, model, messages, timeout, tools=None, extra=None):
        urls.append(base_url)
        return "ok", None

    monkeypatch.setattr(brain.Brain, "_http", fake_http)
    assert brain.Brain(use_local=False)._call("vertex", "google/gemini-2.5-pro",
                                              [{"role": "user", "content": "x"}]) == ("ok", None)
    assert urls == [("https://europe-west4-aiplatform.googleapis.com/v1beta1/projects/my-proj"
                     "/locations/europe-west4/endpoints/openapi")]


def test_an_exported_vertex_project_still_wins_over_the_env_file(monkeypatch, tmp_path) -> None:
    from genesis_agent import paths, vertex_auth
    env = tmp_path / ".env"
    env.write_text("GOOGLE_CLOUD_PROJECT=from-file\n", encoding="utf-8")
    monkeypatch.setattr(paths, "ENV_FILES", (str(env),))
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "exported")
    assert vertex_auth.projects() == ["exported"]


# ── F10: локалният модел се търси по точен таг ──────────────────────────────

@pytest.fixture
def _ollama_tags(monkeypatch):
    from genesis_agent import model_router
    tags = FakeResp(200, {"models": [{"name": "qwen2.5-coder:7b"}, {"name": "qwen3:4b"},
                                     {"name": "llama3:latest"}]})
    probes: list = []
    # brain.requests и model_router.requests са един и същ модул — една подмяна.
    monkeypatch.setattr(brain.requests, "get", lambda *a, **kw: (probes.append(a), tags)[1])
    monkeypatch.setattr(model_router, "LOCAL_TIERS",
                        ["qwen2.5-coder:3b", "qwen2.5-coder:7b", "qwen2.5-coder:14b"])
    monkeypatch.setattr(brain, "_local_available", _REAL_LOCAL_AVAILABLE)
    monkeypatch.delenv("GENESIS_LOCAL_ONLY", raising=False)
    monkeypatch.delenv("GENESIS_LOCAL_MODEL", raising=False)
    return probes


def test_a_missing_tag_of_an_installed_family_is_not_available(_ollama_tags) -> None:
    assert not brain._local_available("qwen2.5-coder:3b")
    assert not brain._local_available(brain.LOCAL_TIER_MAX)       # qwen3:14b, има само :4b
    assert brain._local_available("qwen2.5-coder:7b")
    assert brain._local_available("llama3")                       # без таг = :latest
    assert not brain._local_available("qwen3")                    # няма qwen3:latest


def test_the_last_resort_is_an_installed_tier_not_a_missing_default(monkeypatch, _ollama_tags) -> None:
    monkeypatch.setattr(brain, "LOCAL_MODEL", "qwen2.5-coder:3b")
    b = brain.Brain()
    assert b.local == {"provider": "ollama_local", "model": "qwen2.5-coder:7b"}


def test_an_explicit_local_only_model_is_never_swapped(monkeypatch, _ollama_tags) -> None:
    monkeypatch.setattr(brain, "LOCAL_MODEL", "qwen3:14b")
    monkeypatch.setenv("GENESIS_LOCAL_ONLY", "1")
    assert brain.Brain().local is None


def test_brain_probes_ollama_once_when_the_default_model_is_missing(monkeypatch, _ollama_tags) -> None:
    """Ревю 2026-10-11: _local_available и _installed_local_tier питаха
    /api/tags по веднъж — при висящ Ollama всеки ход в чата чакаше 4 s, не 2 s."""
    monkeypatch.setattr(brain, "LOCAL_MODEL", "qwen2.5-coder:3b")
    assert brain.Brain().local == {"provider": "ollama_local", "model": "qwen2.5-coder:7b"}
    assert len(_ollama_tags) == 1


def test_an_explicitly_set_local_model_is_never_swapped(monkeypatch, _ollama_tags) -> None:
    """GENESIS_LOCAL_MODEL, зададен от оператора, не се подменя тихо и извън
    LOCAL_ONLY (ревю 2026-10-11) — сменя се само подразбиращият се модел."""
    monkeypatch.setenv("GENESIS_LOCAL_MODEL", "qwen2.5-coder:14b")
    monkeypatch.setattr(brain, "LOCAL_MODEL", "qwen2.5-coder:14b")
    assert brain.Brain().local is None


def test_an_empty_local_model_turns_the_local_fallback_off(monkeypatch, _ollama_tags) -> None:
    """GENESIS_LOCAL_MODEL="" е документираният начин да се изключи локалният
    модел (ревю 2026-10-11): проверката по истинност го пропускаше и Brain()
    пак слагаше инсталирано ниво като последна резерва."""
    monkeypatch.setenv("GENESIS_LOCAL_MODEL", "")
    monkeypatch.setattr(brain, "LOCAL_MODEL", "")
    assert brain.Brain().local is None


def test_a_light_model_that_calls_a_tool_escalates_instead_of_the_next_light_model(monkeypatch) -> None:
    """2026-11-12 на живо: „ползвай MCP инструмента get_internet_speed_data…“ —
    gpt-oss-20b поиска инструмента, groq върна 400 „Tool choice is none, but
    model called a tool“, а следващият лек модел (120b) измисли „62 Mbps“.
    Лекият модел, поискал инструмент, значи, че задачата не е лека."""
    monkeypatch.setattr(brain, "_load_light_chain", lambda: chain(("groq", "small"), ("groq", "big")))
    monkeypatch.setenv("GROQ_API_KEY", "g")
    refused = FakeResp(400, {"error": {"message": "Tool choice is none, but model called a tool",
                                       "type": "invalid_request_error", "code": "tool_use_failed"}})
    seen = _route(monkeypatch, lambda p: refused if p["model"] == "small" else ok("62 Mbps"))
    r = brain.Brain(light=True, use_local=False).complete([{"role": "user", "content": "x"}])
    from genesis_agent.model_router import light_reply_needs_escalation
    assert light_reply_needs_escalation(r.raw_text, r.tool_calls)
    assert [m for m, _ in seen] == ["small"]


@pytest.mark.parametrize("fallback_kind", ["unverified", "catalogue_zero"])
@pytest.mark.parametrize("light", [False, True])
def test_strict_free_pin_429_fallback(monkeypatch, tmp_path, fallback_kind, light):
    from genesis_agent import free_models

    pinned = "fixture/zero-70b:free"
    zero = "fixture/zero-32b:free"
    unknown = "fixture/unverified-32b"
    fallback = unknown if fallback_kind == "unverified" else zero
    def row(model):
        return {"id": model, "pricing": {"prompt": "0", "completion": "0", "image": "0"}}

    catalogue = [row(pinned)]
    if fallback_kind == "catalogue_zero":
        catalogue.append(row(zero))
    else:
        catalogue.append({"id": unknown, "pricing": {"prompt": "0.001", "completion": "0"}})

    monkeypatch.setattr(free_models, "CACHE_PATH", tmp_path / "verified.json")
    monkeypatch.setattr(free_models, "_fetch_catalog", lambda: catalogue)
    assert free_models.refresh()[0] == (1 if fallback_kind == "unverified" else 2)
    assert {m["model"] for m in free_models.cached()} == {r["id"] for r in catalogue if free_models._is_free(r)}

    models = {"fallback_models": chain(("openrouter", unknown)) if fallback == unknown else []}
    monkeypatch.setattr(brain, "load_config", lambda *a, **k: {"models": models})
    monkeypatch.setattr(brain, "_dead_models", lambda: set())
    monkeypatch.setenv("OPENROUTER_API_KEY", "synthetic-only")
    seen = _route(monkeypatch, lambda p: (
        FakeResp(429, {"error": {"message": "Synthetic rate limit"}}, {"retry-after": "5"})
        if p["model"] == pinned else ok("mock fallback response")
    ))
    def unexpected(*args, **kwargs):
        pytest.fail("strict mode must not initialize a local or non-catalogue chain")
    monkeypatch.setattr(brain, "_ollama_installed", unexpected)
    monkeypatch.setattr(brain, "_load_chain", unexpected)
    monkeypatch.setattr(brain, "_load_light_chain", unexpected)
    monkeypatch.setattr(brain, "_load_premium_chain", unexpected)
    monkeypatch.setenv("OPENROUTER_API_KEY_2", "must-not-be-used")
    monkeypatch.setenv("GENESIS_STRICT_FREE_CLOUD", "1")
    b = brain.Brain(pin_model=("openrouter", pinned), use_local=True, light=light, quality="max")
    assert b.local is None
    r = b.complete([{"role": "user", "content": "synthetic only"}])
    if fallback_kind == "catalogue_zero":
        assert seen == [(pinned, "ly"), (fallback, "ly")]
        assert r.raw_text == "mock fallback response"
    else:
        assert seen == [(pinned, "ly")]
        assert r.raw_text.startswith("Error: безплатен облак временно недостъпен")
        assert "HTTP_429" in r.raw_text


@pytest.mark.parametrize("conflict", ["legacy_cache", "unknown_pin", "gateway", "local_only"])
def test_strict_free_cloud_rejects_unverified_config_without_dispatch(monkeypatch, tmp_path, conflict):
    from genesis_agent import free_models

    pinned = "fixture/zero-70b:free"
    cache = tmp_path / "cache.json"
    monkeypatch.setattr(free_models, "CACHE_PATH", cache)
    if conflict == "legacy_cache":
        cache.write_text(json.dumps({"models": chain(("openrouter", pinned))}), encoding="utf-8")
    else:
        monkeypatch.setattr(free_models, "_fetch_catalog", lambda: [
            {"id": pinned, "pricing": {"prompt": "0", "completion": "0"}},
        ])
        assert free_models.refresh()[0] == 1
    monkeypatch.setenv("GENESIS_STRICT_FREE_CLOUD", "1")
    if conflict == "gateway":
        monkeypatch.setenv("GENESIS_MODEL_GATEWAY", "https://example.invalid")
    elif conflict == "local_only":
        monkeypatch.setenv("GENESIS_LOCAL_ONLY", "1")
    def unexpected(*args, **kwargs):
        pytest.fail("strict mode must not dispatch")
    monkeypatch.setattr(brain, "_post_with_deadline", unexpected)
    monkeypatch.setattr(brain.Brain, "_call_local", unexpected)
    b = brain.Brain(pin_model=("openrouter", "fixture/unknown" if conflict == "unknown_pin" else pinned))
    assert b.complete([{"role": "user", "content": "synthetic"}]).raw_text.startswith("Error: безплатен облак")


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("mode", ["standard", "stream", "stream_retry"])
def test_openrouter_strict_request_cost_controls(monkeypatch, tmp_path, strict, mode):
    from genesis_agent import free_models

    model = "fixture/zero-70b:free"
    monkeypatch.setattr(free_models, "CACHE_PATH", tmp_path / "verified.json")
    monkeypatch.setattr(free_models, "_fetch_catalog", lambda: [
        {"id": model, "pricing": {"prompt": "0", "completion": "0"}}
    ])
    assert free_models.refresh()[0] == 1
    monkeypatch.setattr(brain, "_load_chain", lambda: chain(("openrouter", model)))
    monkeypatch.setattr(brain, "_dead_models", lambda: set())
    monkeypatch.setenv("OPENROUTER_API_KEY", "synthetic-only")
    if strict:
        monkeypatch.setenv("GENESIS_STRICT_FREE_CLOUD", "1")
    else:
        monkeypatch.delenv("GENESIS_STRICT_FREE_CLOUD", raising=False)
    monkeypatch.setattr(brain, "_delta_writer", lambda: None if mode == "standard" else print)
    payloads = []

    def post(url, *, headers, json, timeout, **kwargs):
        assert url == "https://openrouter.ai/api/v1/chat/completions"
        payloads.append(json)
        return ok("synthetic response")

    def stream_post(url, *, headers, json, timeout, **kwargs):
        assert url == "https://openrouter.ai/api/v1/chat/completions"
        payloads.append(json)
        return FakeResp(400, "unsupported stream") if mode == "stream_retry" else ok("synthetic response")

    monkeypatch.setattr(brain, "_post_with_deadline", post)
    monkeypatch.setattr(brain, "_post_stream_with_deadline", stream_post)
    result = brain.Brain(use_local=False).complete([{"role": "user", "content": "synthetic"}])
    assert result.raw_text == "synthetic response"
    assert len(payloads) == (2 if mode == "stream_retry" else 1)
    for payload in payloads:
        assert payload["model"] == model
        if strict:
            assert payload["plugins"] == [{"id": "web", "enabled": False}]
            assert payload["provider"] == {"max_price": {
                "prompt": 0, "completion": 0, "image": 0, "request": 0}}
        else:
            assert "plugins" not in payload and "provider" not in payload


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("retry_after", [None, "1200"])
def test_strict_router_waits_for_explicit_reset_without_fanning_out(monkeypatch, tmp_path, stream, retry_after):
    """The direct router supplies a reset in epoch milliseconds, not a model hint."""
    from genesis_agent import free_models

    models = ["fixture/a-70b:free", "fixture/b-32b:free"]
    clock = [1798414800.0]  # 2026-12-27 23:40:00 UTC
    monkeypatch.setattr(brain.time, "time", lambda: clock[0])
    monkeypatch.setattr(brain.time, "sleep", lambda _: pytest.fail("strict turn slept"))
    monkeypatch.setattr(free_models, "CACHE_PATH", tmp_path / "verified.json")
    monkeypatch.setattr(free_models, "_fetch_catalog", lambda: [
        {"id": m, "pricing": {"prompt": "0", "completion": "0"}} for m in models])
    assert free_models.refresh()[0] == 2
    monkeypatch.setattr(brain, "_dead_models", lambda: set())
    monkeypatch.setenv("OPENROUTER_API_KEY", "synthetic-only")
    monkeypatch.setenv("GENESIS_STRICT_FREE_CLOUD", "1")
    monkeypatch.setattr(brain, "_delta_writer", lambda: print if stream else None)
    sent = []
    headers = {"X-RateLimit-Reset": "1798416000000"}
    if retry_after is not None:
        headers["Retry-After"] = retry_after

    def post(url, *, json, **kwargs):
        assert url == "https://openrouter.ai/api/v1/chat/completions"
        sent.append(json["model"])
        return FakeResp(429, {"error": {"message": "Synthetic rate limit"}}, headers) if len(sent) == 1 else ok("mock resumed")

    monkeypatch.setattr(brain, "_post_with_deadline", post)
    monkeypatch.setattr(brain, "_post_stream_with_deadline", post)
    messages = [{"role": "user", "content": "synthetic task"}]
    original = messages.copy()
    b = brain.Brain(pin_model=("openrouter", models[0]), use_local=False)
    first = b.complete(messages)
    assert first.raw_text.startswith("Error:") and "1200" in first.raw_text
    assert sent == [models[0]] and first.tool_calls is None and messages == original
    clock[0] += 301
    # Fresh Brain (e.g. background/other model) in the same process.
    b = brain.Brain(pin_model=("openrouter", models[1]), use_local=False, light=True)
    again = b.complete(messages)
    assert again.raw_text.startswith("Error:") and "899" in again.raw_text
    assert sent == [models[0]]
    clock[0] += 899
    assert b.complete(messages).raw_text == "mock resumed"
    assert sent == [models[0], models[1]]


@pytest.mark.parametrize("reset", [None, "nan", "1798414800000", "1798416000", "invalid"])
def test_strict_router_ambiguous_reset_does_not_block_healthy_model(monkeypatch, tmp_path, reset):
    from genesis_agent import free_models

    models = ["fixture/a-70b:free", "fixture/b-32b:free"]
    monkeypatch.setattr(brain.time, "time", lambda: 1798414800.0)
    monkeypatch.setattr(free_models, "CACHE_PATH", tmp_path / "verified.json")
    monkeypatch.setattr(free_models, "_fetch_catalog", lambda: [
        {"id": m, "pricing": {"prompt": "0", "completion": "0"}} for m in models])
    assert free_models.refresh()[0] == 2
    monkeypatch.setattr(brain, "_dead_models", lambda: set())
    monkeypatch.setenv("OPENROUTER_API_KEY", "synthetic-only")
    monkeypatch.setenv("GENESIS_STRICT_FREE_CLOUD", "1")
    headers = {} if reset is None else {"X-RateLimit-Reset": reset}
    sent = _route(monkeypatch, lambda p: FakeResp(429, "synthetic", headers)
                  if p["model"] == models[0] else ok("healthy"))
    b = brain.Brain(pin_model=("openrouter", models[0]), use_local=False)
    assert b.complete([{"role": "user", "content": "synthetic"}]).raw_text == "healthy"
    assert [m for m, _ in sent] == models


def test_strict_reset_uses_retry_after_when_both_headers_present(monkeypatch):
    monkeypatch.setattr(brain.time, "time", lambda: 1798414800.0)
    response = FakeResp(429, "synthetic", {
        "x-ratelimit-reset": "1798416000000", "retry-after": "45"})
    assert brain._strict_router_reset(response) == 1798414845.0
    response.headers["retry-after"] = "inf"
    assert brain._strict_router_reset(response) == 1798416000.0


def test_ordinary_router_does_not_inherit_strict_reset_pause(monkeypatch):
    models = ["fixture/a-70b:free", "fixture/b-32b:free"]
    monkeypatch.setattr(brain, "_load_chain", lambda: chain(*(("openrouter", m) for m in models)))
    monkeypatch.setattr(brain, "_dead_models", lambda: set())
    monkeypatch.setenv("OPENROUTER_API_KEY", "synthetic-only")
    monkeypatch.setenv("GENESIS_STRICT_FREE_CLOUD", "0")
    monkeypatch.setattr(brain.time, "time", lambda: 1798414800.0)
    # An existing pause is scoped to the opt-in strict routes only.
    brain._EXHAUSTED[brain._STRICT_ROUTER_COOLDOWN] = 1798416000.0
    sent = _route(monkeypatch, lambda p: FakeResp(429, "synthetic", {
        "X-RateLimit-Reset": "1798416000000"}) if p["model"] == models[0] else ok("healthy"))
    b = brain.Brain(pin_model=("openrouter", models[0]), use_local=False)
    assert b.complete([{"role": "user", "content": "synthetic"}]).raw_text == "healthy"
    assert [m for m, _ in sent] == models
