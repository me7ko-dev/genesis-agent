"""Browser smoke test of installed phone web files using a dummy turn runner.

Run with host Python + Playwright, after the package has been built and installed.
The actual packaged interpreter's HTTP/asset test remains web_check.py.
"""
from __future__ import annotations

import os
import secrets
import sys
import tempfile
from pathlib import Path
from threading import Event, Lock, Thread
from urllib.parse import urlsplit

# Only synthetic messages in this disposable fixture can trigger the fault.
_LOST = "Проверка при изгубен отговор"
_LATE = "Проверка с късно потвърждение"
_EDIT = "Проверка с редакция"
_SUCCESS_EDIT = "Проверка на успешен отговор с редакция"
_RELOAD = "Проверка при прекъсване и презареждане"


def loss_server_type():
    from genesis_agent import remote_server as rs

    class LossServer(rs.RemoteServer):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.accepted = Event()
            self.release_send = Event()
            self.release_events = Event()
            self.events_waiting = Event()
            self.release_events.set()
            self.dropped: set[str] = set()
            self.fault_lock = Lock()

        def arm(self, *, gate_events: bool = False) -> None:
            self.accepted.clear()
            self.events_waiting.clear()
            self.release_send.clear()
            if gate_events:
                self.release_events.clear()
            else:
                self.release_events.set()

        def _dispatch(self, payload):
            reply = super()._dispatch(payload)
            op, text = payload.get("op"), payload.get("text")
            if op == "events" and not self.release_events.is_set():
                self.events_waiting.set()
                if not self.release_events.wait(15):
                    raise TimeoutError("fixture event gate timed out")
            if op == "send" and text == _SUCCESS_EDIT and reply.get("ok"):
                self.accepted.set()
                if not self.release_send.wait(15):
                    raise TimeoutError("fixture successful send gate timed out")
            if op == "send" and text in (_LOST, _LATE, _EDIT, _RELOAD) and reply.get("ok"):
                with self.fault_lock:
                    drop = text not in self.dropped
                    if drop:
                        self.dropped.add(text)
                if drop:
                    # The normal dispatch has already accepted the turn and
                    # recorded its mid; interrupt ONLY this HTTP response.
                    self.accepted.set()
                    if not self.release_send.wait(15):
                        raise TimeoutError("fixture send gate timed out")
                    raise ConnectionResetError("synthetic accepted response lost")
            return reply

    return LossServer


def check_chat(root: Path) -> None:
    from playwright.sync_api import expect, sync_playwright

    from genesis_agent import remote_server as rs

    if not (root / "index.html").is_file():
        raise RuntimeError("installed web entry is missing")
    messages: list[str] = []
    responded = Event()

    def respond(text, ui):
        messages.append(text)
        ui.assistant(f"Тестов отговор: {text}")
        responded.set()

    key = secrets.token_bytes(32)
    session = rs.RemoteSession(respond)
    server = loss_server_type()(key, session, name="Browser smoke", web_root=root)
    httpd = server.make_http("127.0.0.1", 0)
    thread = Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    port = httpd.server_address[1]
    origin = f"http://127.0.0.1:{port}"
    pairing = rs.pairing_url("127.0.0.1", port, key, "Browser smoke", web=True)
    try:
        with sync_playwright() as pw:
            # Standard hosted Windows runner already has Chrome. No download of
            # browser binaries, no persistent profile, no account or model.
            browser = pw.chromium.launch(channel="chrome", headless=True, timeout=30_000)
            try:
                context = browser.new_context(viewport={"width": 390, "height": 844},
                                              is_mobile=True, has_touch=True,
                                              service_workers="block")
                # Browser requests for this isolated fixture stay on its own
                # loopback origin. No real API key is ever supplied.
                def route_request(route):
                    url = urlsplit(route.request.url)
                    if f"{url.scheme}://{url.netloc}" == origin:
                        route.continue_()
                    else:
                        route.abort()

                context.route("**/*", route_request)
                page = context.new_page()
                page.set_default_timeout(15_000)
                errors: list[str] = []
                page.on("pageerror", lambda _: errors.append("uncaught page error"))
                page.goto(pairing, wait_until="domcontentloaded")
                composer = page.get_by_label("Съобщение", exact=True)
                send = page.get_by_role("button", name="Изпрати", exact=True)

                def roundtrip(text: str) -> None:
                    expect(composer).to_be_visible(timeout=20_000)
                    composer.fill(text)
                    expect(send).to_be_enabled(timeout=20_000)
                    send.click()
                    expect(page.get_by_text(f"Тестов отговор: {text}", exact=True)).to_be_visible(timeout=20_000)

                first, second = "Първа проверка", "След презареждане"
                roundtrip(first)
                if urlsplit(page.url).fragment:
                    raise RuntimeError("pairing fragment remained after pairing")
                # Keep the same temporary context: persisted pairing should
                # reopen the chat without inserting another key.
                page.reload(wait_until="domcontentloaded")
                roundtrip(second)
                if messages != [first, second]:
                    raise RuntimeError("browser did not deliver exactly two healthy turns")

                # Case A: let the event poll observe the accepted turn and
                # answer before the send HTTP response is dropped.
                server.arm()
                composer.fill(_LOST)
                expect(send).to_be_enabled(timeout=10_000)
                send.click()
                try:
                    if not server.accepted.wait(5):
                        raise RuntimeError("fixture did not accept first lost send")
                    expect(page.get_by_text(f"Тестов отговор: {_LOST}", exact=True)).to_be_visible(timeout=10_000)
                    expect(composer).to_have_value("")
                finally:
                    server.release_send.set()
                expect(page.get_by_text("на линия", exact=True)).to_be_visible(timeout=30_000)
                expect(composer).to_have_value("")
                expect(send).to_be_disabled()
                connection_error = page.get_by_text(
                    "Няма връзка с компютъра. В една Wi-Fi мрежа ли сте? Опитай пак.", exact=True)
                expect(connection_error).not_to_be_visible()
                if messages != [first, second, _LOST]:
                    raise RuntimeError("lost response replayed the accepted turn automatically")

                # Case A2: see transport failure first, then the exact receipt.
                server.arm(gate_events=True)
                composer.fill(_LATE)
                expect(send).to_be_enabled(timeout=10_000)
                send.click()
                try:
                    if not server.accepted.wait(5):
                        raise RuntimeError("fixture did not accept late send")
                    server.release_send.set()
                    expect(connection_error).to_be_visible(timeout=10_000)
                    expect(composer).to_have_value(_LATE)
                finally:
                    server.release_send.set()
                    server.release_events.set()
                expect(page.get_by_text(f"Тестов отговор: {_LATE}", exact=True)).to_be_visible(timeout=20_000)
                expect(composer).to_have_value("")
                expect(connection_error).not_to_be_visible()
                expect(page.get_by_text("на линия", exact=True)).to_be_visible(timeout=30_000)

                # Case A3: edited-and-restored text is a new revision, even if
                # its final contents equal the accepted message.
                server.arm(gate_events=True)
                composer.fill(_EDIT)
                expect(send).to_be_enabled(timeout=10_000)
                send.click()
                try:
                    if not server.accepted.wait(5):
                        raise RuntimeError("fixture did not accept edited send")
                    composer.fill("Нова чернова")
                    composer.fill(_EDIT)
                    server.release_send.set()
                    expect(connection_error).to_be_visible(timeout=10_000)
                finally:
                    server.release_send.set()
                    server.release_events.set()
                expect(page.get_by_text(f"Тестов отговор: {_EDIT}", exact=True)).to_be_visible(timeout=20_000)
                expect(connection_error).not_to_be_visible()
                expect(composer).to_have_value(_EDIT)
                expect(page.get_by_text("на линия", exact=True)).to_be_visible(timeout=30_000)
                if messages != [first, second, _LOST, _LATE, _EDIT]:
                    raise RuntimeError("receipt unexpectedly replayed a turn")
                print("weak-link-draft-receipts-ok (early, late, edited)", flush=True)

                # Case A4: a normal successful send reply must not erase a
                # newer draft either. Hold events so the direct reply settles first.
                server.arm(gate_events=True)
                composer.fill(_SUCCESS_EDIT)
                expect(send).to_be_enabled(timeout=10_000)
                send.click()
                try:
                    if not server.accepted.wait(5):
                        raise RuntimeError("fixture did not accept successful edited send")
                    composer.fill("Следваща задача")
                    server.release_send.set()
                    # With polling held, a direct successful reply may
                    # switch the composer to Stop until the next event poll.
                    stop = page.get_by_role("button", name="Спри", exact=True)
                    expect(send.or_(stop)).to_be_enabled(timeout=10_000)
                    expect(composer).to_have_value("Следваща задача")
                finally:
                    server.release_send.set()
                    server.release_events.set()
                expect(page.get_by_text(f"Тестов отговор: {_SUCCESS_EDIT}", exact=True)).to_be_visible(timeout=20_000)
                expect(composer).to_have_value("Следваща задача")
                print("direct-reply-edited-draft-ok", flush=True)

                # Case B: hold event responses, send, then reload before the
                # accepted turn can be seen. Reopen with saved pairing.
                server.arm(gate_events=True)
                composer.fill(_RELOAD)
                expect(send).to_be_enabled(timeout=10_000)
                send.click()
                try:
                    if not server.accepted.wait(5):
                        raise RuntimeError("fixture did not accept reload send")
                    if page.get_by_text(f"Тестов отговор: {_RELOAD}", exact=True).count():
                        raise RuntimeError("fixture leaked a receipt before reload")
                    page.reload(wait_until="domcontentloaded")
                finally:
                    server.release_send.set()
                    server.release_events.set()
                expect(page.get_by_text(f"Тестов отговор: {_RELOAD}", exact=True)).to_be_visible(timeout=20_000)
                expect(composer).to_have_value("")
                if messages != [first, second, _LOST, _LATE, _EDIT, _SUCCESS_EDIT, _RELOAD]:
                    raise RuntimeError("reload replayed the accepted turn automatically")
                # A deliberate identical new message after visible receipt
                # must still start a new turn, not be suppressed as a retry.
                responded.clear()
                composer.fill(_RELOAD)
                expect(send).to_be_enabled(timeout=10_000)
                send.click()
                expect(composer).to_have_value("", timeout=20_000)
                if not responded.wait(5):
                    raise RuntimeError("deliberate repeated text did not reach the dummy runner")
                if messages != [first, second, _LOST, _LATE, _EDIT, _SUCCESS_EDIT, _RELOAD, _RELOAD]:
                    raise RuntimeError("deliberate repeated text did not execute exactly once")
                if server.dropped != {_LOST, _LATE, _EDIT, _RELOAD}:
                    raise RuntimeError("fixture did not drop exactly the intended responses")
                print("weak-link-recovery-ok (no automatic replay, deliberate repeat accepted)", flush=True)
                if errors:
                    raise RuntimeError("browser raised an uncaught page error")
                context.close()
            finally:
                browser.close()
    finally:
        server.release_send.set()
        server.release_events.set()
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("usage: web_chat_check.py INSTALLED_WEB_ROOT")
    with tempfile.TemporaryDirectory() as home:
        os.environ["GENESIS_HOME"] = home
        check_chat(Path(sys.argv[1]).resolve())
    print("phone-web-chat-ok (dummy runner, healthy and lost-response checks)")


if __name__ == "__main__":
    main()
