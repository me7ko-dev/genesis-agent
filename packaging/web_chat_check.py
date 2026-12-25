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
from threading import Thread
from urllib.parse import urlsplit


def check_chat(root: Path) -> None:
    from playwright.sync_api import expect, sync_playwright

    from genesis_agent import remote_server as rs

    if not (root / "index.html").is_file():
        raise RuntimeError("installed web entry is missing")
    messages: list[str] = []

    def respond(text, ui):
        messages.append(text)
        ui.assistant(f"Тестов отговор: {text}")

    key = secrets.token_bytes(32)
    session = rs.RemoteSession(respond)
    server = rs.RemoteServer(key, session, name="Browser smoke", web_root=root)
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
                    raise RuntimeError("browser did not deliver exactly two turns")
                if errors:
                    raise RuntimeError("browser raised an uncaught page error")
                context.close()
            finally:
                browser.close()
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("usage: web_chat_check.py INSTALLED_WEB_ROOT")
    with tempfile.TemporaryDirectory() as home:
        os.environ["GENESIS_HOME"] = home
        check_chat(Path(sys.argv[1]).resolve())
    print("phone-web-chat-ok (dummy runner, two turns)")


if __name__ == "__main__":
    main()
