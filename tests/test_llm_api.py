"""`genesis api` — локалният текстов вход. Без мрежа: Brain е фалшив."""
from __future__ import annotations

import http.client
import json
import threading
import time

import pytest

from genesis_agent import llm_api


class FakeBrain:
    def __init__(self, replies: list[str], delay: float = 0.0) -> None:
        self.replies = list(replies)
        self.delay = delay
        self.calls: list[dict] = []
        self.chain = [{"provider": "groq", "model": "fake-fast"},
                      {"provider": "nvidia", "model": "fake-big"}]
        self.current: dict | None = self.chain[0]

    def complete(self, messages, tools=None, avoid=None):
        self.calls.append({"messages": messages, "tools": tools, "avoid": avoid})
        if self.delay:
            time.sleep(self.delay)
        text = self.replies.pop(0) if self.replies else "Добър ден."
        self.current = self.chain[1] if avoid else self.chain[0]
        return type("R", (), {"raw_text": text, "code": "", "tool_calls": None,
                              "usage": {"prompt_tokens": 10, "completion_tokens": 5}})


@pytest.fixture
def api(monkeypatch):
    brain = FakeBrain([])
    monkeypatch.setattr(llm_api, "_make_brain", lambda: brain)
    httpd = llm_api.ApiServer(0, request_timeout=2.0)
    threading.Thread(target=httpd.serve_forever, args=(0.05,), daemon=True).start()
    port = httpd.server_address[1]

    def call(method, path, body=None, headers=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
        conn.request(method, path, body=data, headers=headers or {})
        r = conn.getresponse()
        text = r.read().decode("utf-8")
        conn.close()
        return r.status, (json.loads(text) if text else None), dict(r.getheaders())

    call.brain = brain  # type: ignore[attr-defined]
    call.port = port  # type: ignore[attr-defined]
    call.httpd = httpd  # type: ignore[attr-defined]
    yield call
    httpd.shutdown()
    httpd.server_close()


CHAT = {"messages": [{"role": "system", "content": "Ти си баба Мара."},
                     {"role": "user", "content": "Здравей!"}]}


def test_health(api) -> None:
    status, body, _ = api("GET", "/v1/health")
    assert status == 200
    assert body["app"] == "genesis" and body["api"] == 1 and body["ok"] is True
    assert body["ready"] is True
    assert body["models"] == ["groq/fake-fast", "nvidia/fake-big"]
    assert body["providers"] == ["groq", "nvidia"]


def test_chat_returns_openai_shape_and_never_passes_tools(api) -> None:
    api.brain.replies = ["Добре дошъл, чедо."]
    status, body, _ = api("POST", "/v1/chat/completions", CHAT)
    assert status == 200
    assert body["object"] == "chat.completion"
    assert body["model"] == "groq/fake-fast"
    choice = body["choices"][0]
    assert choice["message"] == {"role": "assistant", "content": "Добре дошъл, чедо."}
    assert choice["finish_reason"] == "stop"
    assert body["usage"]["total_tokens"] == 15
    (call,) = api.brain.calls
    assert call["tools"] is None
    assert call["messages"] == CHAT["messages"]


def test_text_parts_content_is_joined(api) -> None:
    msg = {"messages": [{"role": "user", "content": [{"type": "text", "text": "Здра"},
                                                     {"type": "text", "text": "вей"}]}]}
    status, _, _ = api("POST", "/v1/chat/completions", msg)
    assert status == 200
    assert api.brain.calls[0]["messages"] == [{"role": "user", "content": "Здравей"}]


def test_wrong_host_is_rejected(api) -> None:
    status, body, _ = api("GET", "/v1/health", headers={"Host": f"evil.example:{api.port}"})
    assert status == 403 and "Host" in body["error"]["message"]
    status, _, _ = api("GET", "/v1/health", headers={"Host": f"localhost:{api.port}"})
    assert status == 200


def test_foreign_origin_is_rejected_local_origin_reflected(api) -> None:
    status, _, headers = api("POST", "/v1/chat/completions", CHAT,
                             headers={"Origin": "https://evil.example"})
    assert status == 403
    assert "Access-Control-Allow-Origin" not in headers
    assert api.brain.calls == []
    status, _, _ = api("GET", "/v1/health", headers={"Origin": "http://127.0.0.1.evil.example"})
    assert status == 403
    status, _, headers = api("POST", "/v1/chat/completions", CHAT,
                             headers={"Origin": "http://localhost:5173"})
    assert status == 200
    assert headers["Access-Control-Allow-Origin"] == "http://localhost:5173"


def test_preflight(api) -> None:
    hdrs = {"Origin": "http://127.0.0.1:4173", "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type"}
    status, _, headers = api("OPTIONS", "/v1/chat/completions", headers=hdrs)
    assert status == 204
    assert headers["Access-Control-Allow-Origin"] == "http://127.0.0.1:4173"
    assert "Content-Type" in headers["Access-Control-Allow-Headers"]
    status, _, headers = api("OPTIONS", "/v1/chat/completions",
                             headers={**hdrs, "Origin": "null"})
    assert status == 403


def test_body_and_message_limits(api) -> None:
    conn = http.client.HTTPConnection("127.0.0.1", api.port, timeout=10)
    conn.putrequest("POST", "/v1/chat/completions")
    conn.putheader("Content-Length", str(llm_api.MAX_BODY + 1))
    conn.endheaders()
    r = conn.getresponse()
    assert r.status == 413
    conn.close()
    many = {"messages": [{"role": "user", "content": "x"}] * (llm_api.MAX_MESSAGES + 1)}
    status, _, _ = api("POST", "/v1/chat/completions", many)
    assert status == 400
    assert api.brain.calls == []


@pytest.mark.parametrize("payload", [
    None, [], {"messages": []}, {"messages": [{"role": "tool", "content": "x"}]},
    {"messages": [{"role": "user", "content": 5}]}, {**CHAT, "stream": True}])
def test_bad_requests_are_400(api, payload) -> None:
    raw = b"not json" if payload is None else json.dumps(payload).encode()
    status, body, _ = api("POST", "/v1/chat/completions", raw=raw)
    assert status == 400 and body["error"]["message"]


def test_unknown_path_and_method(api) -> None:
    assert api("GET", "/v1/models")[0] == 404
    assert api("GET", "/v1/chat/completions")[0] == 405


def test_brain_error_is_502(api) -> None:
    api.brain.replies = ["Error: цялата верига е изчерпана | последна: HTTP_429"]
    status, body, _ = api("POST", "/v1/chat/completions", CHAT)
    assert status == 502
    assert "изчерпана" in body["error"]["message"]


def test_slow_model_is_504(api) -> None:
    api.brain.delay = 3.0  # над request_timeout=2.0
    status, body, _ = api("POST", "/v1/chat/completions", CHAT)
    assert status == 504 and body["error"]["message"]


def test_no_configured_model_is_503(api) -> None:
    api.brain.chain = []
    status, _, _ = api("POST", "/v1/chat/completions", CHAT)
    assert status == 503


def test_json_mode_extracts_object_and_adds_instruction(api) -> None:
    api.brain.replies = ['Ето:\n```json\n{"реплика": "Здрасти", "настроение": 3}\n```']
    status, body, _ = api("POST", "/v1/chat/completions",
                          {**CHAT, "response_format": {"type": "json_object"}})
    assert status == 200
    assert json.loads(body["choices"][0]["message"]["content"]) == {
        "реплика": "Здрасти", "настроение": 3}
    sent = api.brain.calls[0]["messages"]
    assert sent[0]["role"] == "system"
    assert sent[0]["content"].startswith("Ти си баба Мара.")
    assert llm_api.JSON_INSTRUCTION in sent[0]["content"]
    assert len(sent) == 2


def test_json_mode_retries_once_on_another_model(api) -> None:
    api.brain.replies = ["Не знам какво е JSON.", '{"ok": true}']
    status, body, _ = api("POST", "/v1/chat/completions",
                          {**CHAT, "response_format": {"type": "json_object"}})
    assert status == 200
    assert body["model"] == "nvidia/fake-big"
    assert api.brain.calls[1]["avoid"] == ("groq", "fake-fast")
    api.brain.replies = ["нищо", "пак нищо"]
    status, _, _ = api("POST", "/v1/chat/completions",
                       {**CHAT, "response_format": {"type": "json_object"}})
    assert status == 502


@pytest.mark.parametrize("text,expected", [
    ('{"a": 1}', {"a": 1}),
    ('Ето отговора: {"a": {"b": [1, 2]}} — това е.', {"a": {"b": [1, 2]}}),
    ('```json\n{"a": "}"}\n```', {"a": "}"}),
    ('{счупен} и после {"a": 2}', {"a": 2}),
    # Дълбочината на най-горно ниво (2026-10-31): скоби в прозата, несдвоена
    # кавичка отвън и `}` в низ на счупения обект не крият истинския обект.
    ('[бележка] Ето: {"a": [1, {"b": 2}]}', {"a": [1, {"b": 2}]}),
    ('Той каза "здрасти: {"a": 1}', {"a": 1}),
    ('{счупен "}" } и после {"a": 2}', {"a": 2}),
    # Ревю 2026-11-05: несдвоена `[` в прозата не е масив и не крие обекта…
    ('Отговор (виж [1): {"a": 1}', {"a": 1}),
    ('<think>[мисля</think>{"a": 1}', {"a": 1}),
    # …но цял масив, масив от обекти (и отрязан) и несдвоена `{` пак го
    # крият: не се различават от `[{…}`, `{reply: "Hi", mood: {…}}` — None е
    # повторен опит, вложеният фрагмент би бил грешен отговор с 200.
    ('[1, {"a": 1}]', None),
    ('Ето :[ {"a": 1}', None),
    ('Ползвай {име и ето: {"a": 1}', None),
])
def test_extract_json_object(text, expected) -> None:
    assert json.loads(llm_api.extract_json_object(text) or "null") == expected


def test_extract_json_object_none() -> None:
    assert llm_api.extract_json_object("само текст [1, 2]") is None


def test_json_instruction_without_system_message() -> None:
    out = llm_api.with_json_instruction([{"role": "user", "content": "x"}])
    assert out[0] == {"role": "system", "content": llm_api.JSON_INSTRUCTION}


def test_make_brain_is_text_only_fast_and_free(monkeypatch) -> None:
    from genesis_agent import brain as brain_mod
    monkeypatch.setenv("GENESIS_QUALITY", "max")
    monkeypatch.setattr(brain_mod, "_load_keys", lambda: {
        "GROQ_API_KEY": "k", "NVIDIA_API_KEY": "k", "ANTHROPIC_API_KEY": "k"})
    monkeypatch.setattr(brain_mod, "_load_chain", lambda: [
        {"provider": p, "model": f"m{i}", "size_b": 70, "supports_tools": True}
        for i, p in enumerate(["groq", "openrouter", "nvidia"] * 4)])
    monkeypatch.setattr(brain_mod, "_load_light_chain", lambda: [
        {"provider": "groq", "model": "light", "size_b": 20, "supports_tools": False}])
    b = llm_api._make_brain()
    assert b.local is None
    assert b.timeout == llm_api.MODEL_TIMEOUT_S
    assert b.premium == []
    assert [c["model"] for c in b.chain[:2]] == ["m0", "light"]  # стартовият, после леките
    assert len(b.chain) == llm_api.MAX_MODELS
    assert {c["provider"] for c in b.chain} == {"groq", "nvidia"}  # без ключ → вън


def test_make_brain_never_uses_the_claude_subscription(monkeypatch) -> None:
    """Абонаментът (claude_cli) е за личната работа на оператора в терминала
    (правилата в genesis_agent/claude_cli.py), не вход за друга програма — и
    когато е избран, и когато някой го сложи във веригата на config.yaml."""
    from genesis_agent import brain as brain_mod
    from genesis_agent import claude_cli
    monkeypatch.setenv("GENESIS_START_PROVIDER", "claude_cli")
    monkeypatch.setattr(claude_cli, "available", lambda: True)
    monkeypatch.setattr(brain_mod, "_load_keys", lambda: {"GROQ_API_KEY": "k"})
    monkeypatch.setattr(brain_mod, "_load_chain", lambda: [
        {"provider": "claude_cli", "model": "sonnet", "size_b": 0},
        {"provider": "groq", "model": "m0", "size_b": 70}])
    monkeypatch.setattr(brain_mod, "_load_light_chain", list)
    b = llm_api._make_brain()
    assert _light_brain_offers_claude_cli(brain_mod)  # лекият Brain наистина я добавя
    assert [c["provider"] for c in b.chain] == ["groq"]
    assert b.current == {"provider": "groq", "model": "m0", "size_b": 70}


def _light_brain_offers_claude_cli(brain_mod) -> bool:
    return any(c["provider"] == "claude_cli"
               for c in brain_mod.Brain(light=True, use_local=False).chain)


def test_generate_goes_through_the_real_chain_and_records_usage(monkeypatch) -> None:
    """Истинският Brain.complete (не фалшив): без tools към доставчика и с
    разхода в budget_log — `genesis budget` трябва да вижда и заявките на играта."""
    from genesis_agent import brain as brain_mod
    from genesis_agent import budget
    monkeypatch.setattr(brain_mod, "_load_keys", lambda: {"GROQ_API_KEY": "k"})
    monkeypatch.setattr(brain_mod, "_load_chain", lambda: [
        {"provider": "groq", "model": "m0", "size_b": 70, "supports_tools": True}])
    monkeypatch.setattr(brain_mod, "_load_light_chain", list)
    sent: list = []

    def fake_call(self, provider, model, messages, tools=None, extra=None):
        sent.append((provider, model, tools))
        self._last_usage = {"prompt_tokens": 12, "completion_tokens": 3}
        return "Добър ден, чедо.", None

    monkeypatch.setattr(brain_mod.Brain, "_call", fake_call)
    text, used, usage = llm_api.generate(CHAT["messages"], json_mode=False)
    assert (text, used) == ("Добър ден, чедо.", "groq/m0")
    assert usage == {"prompt_tokens": 12, "completion_tokens": 3}
    assert sent == [("groq", "m0", None)]
    day = budget.today_totals()
    assert day["calls"] == 1 and day["total_tokens"] == 15
    assert day["by_provider"]["groq"]["calls"] == 1


def test_serve_rejects_bad_port(capsys) -> None:
    assert llm_api.serve(["--port", "abc"]) == 2
    assert llm_api.serve(["--bogus"]) == 2
    assert llm_api.serve(["--help"]) == 0
    assert "genesis api" in capsys.readouterr().out


def test_cli_usage_lists_api() -> None:
    from genesis_agent.cli import USAGE
    assert "genesis api" in USAGE


def test_cli_routes_api_subcommand(capsys) -> None:
    """`genesis api --help` стига до llm_api, не до „Непозната команда“."""
    from genesis_agent import cli
    assert cli.main(["api", "--help"]) == 0
    out = capsys.readouterr().out
    assert "Употреба: genesis api" in out and "Непозната команда" not in out


def test_a_burst_of_connections_is_queued_not_dropped(monkeypatch) -> None:
    """Връзки, отворени преди сървърът да ги приеме, чакат в опашката.

    Измерено 2026-10-15: с опашката по подразбиране на socketserver (5) от 20
    връзки, отворени наведнъж, минаха 6, а 14 висяха до таймаута на connect —
    същото, което в CI на 3.13 даде ConnectionResetError на cloud/web."""
    import socket
    monkeypatch.setattr(llm_api, "health", lambda: {"ok": True})
    httpd = llm_api.ApiServer(0)
    port = httpd.server_address[1]
    socks: list[socket.socket] = []
    request = f"GET /v1/health HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode()
    try:
        for _ in range(16):  # над 5+1, далеч под 128
            s = socket.create_connection(("127.0.0.1", port), timeout=0.5)
            socks.append(s)
            s.sendall(request)
    except OSError:
        for s in socks:
            s.close()
        httpd.server_close()
        pytest.fail(f"опашката прие само {len(socks)} от 16 връзки")
    thread = threading.Thread(target=httpd.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    try:
        for s in socks:
            s.settimeout(5)
            assert s.recv(64).startswith(b"HTTP/1.0 200")
    finally:
        for s in socks:
            s.close()
        httpd.shutdown()
        httpd.server_close()


@pytest.mark.parametrize("setting", ["process", "file"])
@pytest.mark.parametrize("condition", ["verified", "no_catalogue", "no_key", "gateway"])
def test_strict_api_health_and_completion_match_the_verified_chain(
    tmp_path, monkeypatch, setting, condition
):
    """The actual HTTP API must not advertise unusable ordinary start models."""
    from genesis_agent import brain as brain_mod
    from genesis_agent import free_models, paths

    env = tmp_path / "settings.env"
    monkeypatch.setattr(paths, "ENV_FILES", (str(env),))
    for name in ("GENESIS_STRICT_FREE_CLOUD", "GENESIS_MODEL_GATEWAY", "GENESIS_LOCAL_ONLY"):
        monkeypatch.delenv(name, raising=False)
    if setting == "file":
        env.write_text("GENESIS_STRICT_FREE_CLOUD=1\n", encoding="utf-8")
    else:
        monkeypatch.setenv("GENESIS_STRICT_FREE_CLOUD", "1")
    if condition == "gateway":
        monkeypatch.setenv("GENESIS_MODEL_GATEWAY", "https://fixture.invalid")
    keys = {"GROQ_API_KEY": "synthetic-only"}
    if condition != "no_key":
        keys["OPENROUTER_API_KEY"] = "synthetic-only"
    monkeypatch.setattr(brain_mod, "_load_keys", lambda: keys)
    monkeypatch.setattr(brain_mod, "_load_chain", lambda: [
        {"provider": "groq", "model": "ordinary-start", "size_b": 70}])
    monkeypatch.setattr(brain_mod, "_dead_models", set)
    monkeypatch.setattr(free_models, "CACHE_PATH", tmp_path / "free.json")
    free_id = "fixture/zero-70b:free"
    if condition != "no_catalogue":
        monkeypatch.setattr(free_models, "_fetch_catalog", lambda: [
            {"id": free_id, "pricing": {"prompt": "0", "completion": "0"}}])
        assert free_models.refresh()[0] == 1
    sent = []

    def fake_http(self, base_url, key, model, messages, *args, **kwargs):
        sent.append((base_url, model))
        self._last_usage = None
        return "Готово.", None

    monkeypatch.setattr(brain_mod.Brain, "_http", fake_http)
    server = llm_api.ApiServer(0, request_timeout=2)
    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()

    def call(method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        try:
            conn.request(method, path, body=json.dumps(body).encode() if body else None)
            rep = conn.getresponse()
            return rep.status, json.loads(rep.read())
        finally:
            conn.close()

    try:
        status, health = call("GET", "/v1/health")
        chat_status, chat = call("POST", "/v1/chat/completions", CHAT)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert status == 200
    if condition == "verified":
        assert health["ready"] and health["providers"] == ["openrouter"]
        assert health["models"] == ["openrouter/" + free_id]
        assert chat_status == 200 and chat["model"] == "openrouter/" + free_id
        assert sent == [("https://openrouter.ai/api/v1", free_id)]
    else:
        assert health["ready"] is False
        assert health["providers"] == [] and health["models"] == []
        assert chat_status == 503 and "безплатен" in chat["error"]["message"]
        assert sent == []
