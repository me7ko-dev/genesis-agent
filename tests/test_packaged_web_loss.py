"""Verify loss injection happens after receipt and only for its synthetic marker."""
import runpy
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

from genesis_agent import remote_server as rs

smoke = runpy.run_path(str(Path(__file__).resolve().parents[1] / "packaging" / "web_chat_check.py"))


def test_loss_is_after_one_acceptance_and_retry_is_deduplicated():
    calls = []
    ran = Event()

    def respond(text, ui):
        calls.append(text)
        ui.assistant("fixture reply")
        ran.set()

    server = smoke["loss_server_type"]()(bytes(32), rs.RemoteSession(respond), name="fixture")
    text = smoke["_LOST"]
    payload = {"op": "send", "text": text, "mid": "fixture-mid-01"}
    server.arm()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(server._dispatch, payload)
        try:
            assert server.accepted.wait(3)
            assert server._dispatch({"op": "events", "after": 0})["mids"] == [payload["mid"]]
        finally:
            server.release_send.set()
        with pytest.raises(ConnectionResetError):
            future.result(timeout=3)
    assert server._dispatch(payload) == {"ok": True}
    assert ran.wait(3)
    assert calls == [text]


def test_gate_holds_events_before_receipt_and_drops_only_selected_send():
    server = smoke["loss_server_type"]()(bytes(32), rs.RemoteSession(lambda *_: None), name="fixture")
    server.arm(gate_events=True)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(server._dispatch, {"op": "events", "after": 0})
        try:
            assert server.events_waiting.wait(3)
            assert not future.done()
            assert server._dispatch({"op": "status"})["ok"]
        finally:
            server.release_events.set()
        assert future.result(timeout=3)["ok"]
    assert not server.dropped
    assert server._dispatch({"op": "send", "text": "ordinary", "mid": "fixture-mid-02"})["ok"]


def test_http_reply_is_lost_after_dispatch_but_events_recover_turn(tmp_path):
    import json
    import secrets
    import time
    from threading import Thread
    from urllib.request import ProxyHandler, Request, build_opener

    def respond(text, ui):
        ui.assistant("fixture reply")

    server = smoke["loss_server_type"]()(bytes(32), rs.RemoteSession(respond), name="fixture", web_root=tmp_path)
    httpd = server.make_http("127.0.0.1", 0)
    thread = Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}/api/v1"
    cipher = rs.Cipher(bytes(32))

    def request(op, **args):
        rid = secrets.token_hex(8)
        payload = {"op": op, "rid": rid, "ts": int(time.time() * 1000), **args}
        envelope = cipher.seal(payload, rs._REQ_AAD)
        req = Request(base, data=json.dumps(envelope, separators=(",", ":")).encode(),
                      headers={"Content-Type": "application/json"})
        with build_opener(ProxyHandler({})).open(req, timeout=5) as response:
            return cipher.open(json.load(response), rs._RES_AAD + rid.encode())

    server.arm()
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(request, "send", text=smoke["_LOST"], mid="fixture-mid-03")
            try:
                assert server.accepted.wait(3)
                assert "fixture-mid-03" in request("events", after=0)["mids"]
            finally:
                server.release_send.set()
            with pytest.raises(OSError):
                future.result(timeout=3)
        assert request("send", text=smoke["_LOST"], mid="fixture-mid-03") == {"ok": True}
        events = request("events", after=0)["events"]
        assert sum(e["type"] == "user" for e in events) == 1
    finally:
        server.release_send.set()
        server.release_events.set()
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=3)
