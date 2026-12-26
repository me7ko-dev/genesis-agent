"""Strict free speech recognition guard, without provider calls or a real microphone."""
from __future__ import annotations

import base64
import threading
from types import SimpleNamespace

import pytest
from test_remote_server import KEY, _session
from test_remote_voice import _call, _wav

from genesis_agent import paths, voice
from genesis_agent import remote_server as rs


@pytest.mark.parametrize("entry", ["voice", "remote"])
@pytest.mark.parametrize("setting", ["process", "file", "override"])
@pytest.mark.parametrize("backends", [("groq", "openai", "local"), ("openai", "local"), ("local",)])
def test_transcription_respects_strict_free(entry, setting, backends, tmp_path, monkeypatch):
    file = tmp_path / "strict.env"
    monkeypatch.setattr(paths, "ENV_FILES", (str(file),))
    monkeypatch.delenv("GENESIS_STRICT_FREE_CLOUD", raising=False)
    if setting == "process":
        monkeypatch.setenv("GENESIS_STRICT_FREE_CLOUD", "1")
    else:
        file.write_text("GENESIS_STRICT_FREE_CLOUD=1\n", encoding="utf-8")
        if setting == "override":
            monkeypatch.setenv("GENESIS_STRICT_FREE_CLOUD", "0")

    cfg = voice.Settings(stt_backends=backends, openai_base_url="https://stt.example.invalid/v1")
    monkeypatch.setattr(voice, "settings", lambda: cfg)
    keys = []
    calls = []
    def fixture_keys():
        keys.append(True)
        return {"GROQ_API_KEY": "fixture-groq", "OPENAI_API_KEY": "fixture-openai"}
    def post(url, key, **kwargs):
        calls.append(url)
        return SimpleNamespace(status_code=200, json=lambda: {"text": "готово", "duration": 1})
    def local(*args):
        calls.append("synthetic-local")
        return voice.Transcript("готово", "local", "fake", 1)
    monkeypatch.setattr(voice, "_keys", fixture_keys)
    monkeypatch.setattr(voice, "_post_audio", post)
    monkeypatch.setitem(voice.STT_BACKENDS, "local", local)
    strict = setting != "override"
    audio = _wav(1)
    if entry == "voice":
        if strict:
            with pytest.raises(voice.VoiceError, match="строгия безплатен режим"):
                voice.transcribe(audio)
        else:
            assert voice.transcribe(audio) == "готово"
    else:
        session, _ = _session()
        server = rs.RemoteServer(KEY, session, name="fixture", voice=True)
        httpd = server.make_http("127.0.0.1", 0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            status, reply = _call(f"http://127.0.0.1:{httpd.server_address[1]}", "transcribe",
                                  mime="audio/wav", language="bg", data=base64.b64encode(audio).decode())
            assert status == 200
            if strict:
                assert reply["ok"] is False and reply["error"] == "stt_failed"
                assert "строгия безплатен режим" in reply["detail"]
            else:
                assert reply == {"ok": True, "text": "готово"}
            assert not session.busy and session.events_after(0)["events"] == []
        finally:
            httpd.shutdown()
            httpd.server_close()
    if strict:
        assert calls == keys == []
    else:
        assert len(calls) == 1
        if backends[0] == "local":
            assert calls[0] == "synthetic-local"
        else:
            assert calls[0].endswith("/audio/transcriptions")
            assert keys == [True]

@pytest.mark.parametrize("strict", [True, False])
def test_dictation_capability_does_not_remove_playback(strict, monkeypatch):
    monkeypatch.setenv("GENESIS_STRICT_FREE_CLOUD", "1" if strict else "0")
    session, _ = _session()
    server = rs.RemoteServer(KEY, session, name="fixture", voice=True)
    assert "voice" in server.hello()["features"]
    assert ("dictation_disabled" in server.hello()["features"]) is strict


def test_strict_listen_does_not_start_capture(monkeypatch):
    monkeypatch.setenv("GENESIS_STRICT_FREE_CLOUD", "1")
    lines = []
    captures = []
    def capture(*args, **kwargs):
        captures.append(True)
        return b""
    assert voice.listen_flow(out=lines.append, cfg=voice.Settings(), capture=capture) is None
    assert captures == []
    assert any("строгия безплатен режим" in line for line in lines)
