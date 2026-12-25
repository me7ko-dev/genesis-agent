"""Genesis One reports are explicitly requested, output-safe and outbound only."""
from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
import requests

import genesis_terminal_agent as gta
from genesis_agent import headless, shtab


@pytest.mark.parametrize("base", [
    "http://example.org", "https://x@wrong.example", "https://x/api",
    "https://x?redirect=1", "http://127.0.0.1.example.org", "file:///tmp", "https://x\\@y",
])
def test_invalid_destination(base):
    with pytest.raises(ValueError):
        shtab._endpoint(base)


def test_radar_config(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    cfg = tmp_path / ".shtab-2" / "config.json"
    cfg.parent.mkdir()
    assert shtab.connect(tmp_path, True) is None
    for data in [{"off": True, "url": "https://x", "token": "fake"}, {}, None, {"url": "http://x", "token": "fake"}]:
        cfg.write_text(json.dumps(data))
        assert shtab.connect(tmp_path, True) is None
    cfg.write_text(json.dumps({"url": "https://x/", "token": "fake"}), encoding="utf-8-sig")
    radar = shtab.connect(tmp_path / "demo", True)
    assert radar.url == "https://x/api/agent/event" and radar.project == "demo"


@pytest.mark.parametrize("code,rc,expected", [
    (0, 0, "done"), (0, 1, "waiting"), (0, 5, "waiting"), (0, None, "waiting"),
    (3, 0, "waiting"), (130, 0, "waiting"), (1, 0, "waiting"),
])
def test_result_is_not_a_test_verdict(code, rc, expected, monkeypatch):
    r = shtab.Radar("https://x", "fake", "demo", False)
    sent = []
    monkeypatch.setattr(r, "_send", lambda *args: sent.append(args) or True)
    r.start()
    r.finish(code, {"exit_code": rc}, {"created": ["secret"], "edited": [], "deleted": []},
             0.0, {"with_cost": 1, "recorded_entries": 2}, 1.2)
    status, summary, reason = sent[-1]
    assert status == expected and bool(reason) == (expected == "waiting")
    assert "secret" not in summary and "$0 (1/2)" in summary and "Файлове 1/0/0" in summary
    assert not r._thread.is_alive()


@pytest.mark.parametrize("fmt", ["json", "text", "stream-json"])
@pytest.mark.parametrize("network", ["ok", "timeout", "redirect"])
def test_radar_turn(tmp_path, monkeypatch, capsys, fmt, network):
    calls = []

    def post(session, url, **kw):
        assert not session.trust_env and kw["allow_redirects"] is False
        assert kw["headers"]["Authorization"] == "Bearer private-token"
        assert kw["headers"]["Content-Type"] == "application/json"
        calls.append(json.loads(kw["data"]))
        if network == "timeout":
            raise requests.Timeout("private-token")
        res = requests.Response()
        res.status_code = 200 if network == "ok" else 302
        res._content = b'{"ok":true}'
        res._content_consumed = True
        return res

    monkeypatch.setattr(requests.Session, "post", post)
    monkeypatch.setattr(shtab, "connect", lambda cwd, plan: shtab.Radar("https://x", "private-token", "demo", plan))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    monkeypatch.setattr(gta, "ask_genesis", lambda *a, **k: ("private-answer", None))
    args = ["private-task", "--plan", "--cwd", str(tmp_path), "--output-format", fmt]
    assert headless.run(args) == 0
    assert not calls
    capsys.readouterr()
    assert headless.run([*args, "--shtab"]) == 0
    out, err = capsys.readouterr()
    assert "private-token" not in err + out
    assert ("не потвърди" in err) == (network != "ok")
    assert [c["status"] for c in calls] == ["working", "done"]
    assert calls[0]["sid"] == calls[1]["sid"] and "private-" not in str(calls)
    assert "pytest няма данни" in str(calls) and "неизвестно" in str(calls)
    if fmt == "text":
        assert out.strip() == "private-answer"
    else:
        assert json.loads(out.splitlines()[-1])["result"] == "private-answer"


@pytest.mark.parametrize("event", ["answer", "ask", "red", "crash", "stop", "empty", "limit"])
def test_phone_report_keeps_messages_local(tmp_path, monkeypatch, event):
    from genesis_agent import remote_server as rs
    assert not rs.parse_serve_args([]).shtab
    assert rs.parse_serve_args(["--shtab"]).shtab
    calls = []
    radar = shtab.Radar("https://x", "private-token", "demo", False)
    monkeypatch.setattr(shtab, "connect", lambda *_: radar)
    monkeypatch.setattr(radar, "_send", lambda *args: calls.append(args) or True)
    session = rs.RemoteSession(lambda *_: None)
    ui = rs.RemoteTurnUI(session)
    try:
        with shtab.remote_turn(ui, tmp_path):
            ui.tool("READ_FILE", "private-data")
            if event == "crash":
                raise RuntimeError("private-error")
            if event == "ask":
                ui.asked("private-question")
            elif event != "empty":
                if event == "stop":
                    session.request_stop()
                if event == "red":
                    ui.tool("RUN_CMD", "[RUN_CMD: pytest -q]  (rc=1)")
                if event == "limit":
                    ui.warn("таван")
                ui.assistant("private-answer")
    except RuntimeError as exc:
        assert event == "crash" and str(exc) == "private-error"
    assert ui.report is None
    assert [c[0] for c in calls] == ["working", "done" if event == "answer" else "waiting"]
    assert "private" not in str(calls) and not radar._thread.is_alive()
    if event == "red":
        assert "pytest код 1" in calls[-1][1]
