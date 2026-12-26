"""Loopback smoke check for the packaged phone web UI (no model or pairing)."""
from __future__ import annotations

import os
import tempfile
from html.parser import HTMLParser
from pathlib import Path
from threading import Thread
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener


class _Scripts(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.sources: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        src = dict(attrs).get("src")
        if tag == "script" and src:
            self.sources.append(src)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def check_web(root: Path) -> None:
    from genesis_agent import remote_server as rs

    session = rs.RemoteSession(lambda *_: None)
    server = rs.RemoteServer(bytes(32), session, name="packaging-smoke", web_root=root)
    httpd = server.make_http("127.0.0.1", 0)
    thread = Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}/"
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(base, timeout=5) as response:
            if response.status != 200 or response.headers.get_content_type() != "text/html":
                raise RuntimeError("phone web entry is not HTML")
            parser = _Scripts()
            parser.feed(response.read().decode("utf-8"))
        urls = [urljoin(base, src) for src in parser.sources]
        urls = [url for url in urls if urlsplit(url).scheme == "http"
                and urlsplit(url).netloc == urlsplit(base).netloc]
        if not urls:
            raise RuntimeError("phone web entry has no local script")
        for url in urls:
            with opener.open(url, timeout=5) as response:
                mime = response.headers.get_content_type()
                if response.status != 200 or mime not in ("text/javascript", "application/javascript"):
                    raise RuntimeError(f"phone web script {urlsplit(url).path}: unexpected {mime}")
                if not response.read().strip():
                    raise RuntimeError(f"phone web script {urlsplit(url).path}: empty")
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def main() -> None:
    # Must be set before importing the agent in the packaged interpreter.
    with tempfile.TemporaryDirectory() as home:
        os.environ["GENESIS_HOME"] = home
        from genesis_agent.remote_server import _web_root

        root = _web_root()
        if root is None:
            raise RuntimeError("expected packaged phone web UI is missing")
        check_web(root)
        print("phone-web-ok")


if __name__ == "__main__":
    main()
