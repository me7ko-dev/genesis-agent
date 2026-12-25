"""The smoke test must reject the server's HTML fallback for a missing asset."""
import runpy
from pathlib import Path

import pytest

check_web = runpy.run_path(str(Path(__file__).resolve().parents[1]
                              / "packaging" / "web_check.py"))["check_web"]


@pytest.mark.parametrize(("script", "body", "error"), [
    ("/bundle.js", "console.log('ok');", None),
    ("/bundle.js", None, "unexpected text/html"),
    ("/bundle.js", "", "empty"),
    (None, None, "no local script"),
    ("https://example.invalid/bundle.js", None, "no local script"),
])
def test_web_bundle_check(tmp_path, script, body, error):
    tag = f'<script src="{script}"></script>' if script else ""
    (tmp_path / "index.html").write_text("<html>" + tag + "</html>", encoding="utf-8")
    if body is not None:
        (tmp_path / "bundle.js").write_text(body, encoding="utf-8")
    if error:
        with pytest.raises(RuntimeError, match=error):
            check_web(tmp_path)
    else:
        check_web(tmp_path)
