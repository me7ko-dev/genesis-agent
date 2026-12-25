from types import SimpleNamespace

import pytest

from genesis_agent import cli, free_quota


def payload(used=12, limit=50, remaining=38):
    return {"data": {"free_model_daily_requests": {
        "used": used, "limit": limit, "remaining": remaining},
        "label": "PRIVATE_LABEL"}}


@pytest.mark.parametrize("data, expected", [
    (payload(), free_quota.FreeQuota(12, 50, 38)),
    (payload(50, 50, 0), free_quota.FreeQuota(50, 50, 0)),
    (payload(62, 50, 0), free_quota.FreeQuota(62, 50, 0)),
    ({"data": {}}, None),
    ({"data": {"free_model_daily_requests": {"used": 12, "limit": 50}}}, None),
    (payload(1, 50, True), None),
    (payload(-1, 50, 49), None),
    (payload(1, 50, 51), None),
    (payload(1, 50, "49"), None),
    (payload(1, 50, 49.0), None),
])
def test_parse_provider_counter(data, expected):
    assert free_quota.parse_quota(data) == expected


@pytest.fixture
def fake_session(monkeypatch):
    calls = []

    class Session:
        trust_env = True

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def get(self, url, **kwargs):
            calls.append((url, kwargs, self.trust_env))
            if isinstance(self.response, Exception):
                raise self.response
            return self.response

    instance = Session()
    monkeypatch.setattr(free_quota.requests, "Session", lambda: instance)
    monkeypatch.setattr(free_quota, "get_secret", lambda name: "test-key")
    return instance, calls


def test_cli_quota_is_one_read_only_request(fake_session, capsys):
    session, calls = fake_session
    session.response = SimpleNamespace(status_code=200, json=lambda: payload())
    assert cli.main(["models", "--free-quota"]) == 0
    assert calls == [("https://openrouter.ai/api/v1/key", {
        "headers": {"Authorization": "Bearer test-key"},
        "timeout": (5, 10), "allow_redirects": False}, False)]
    out = capsys.readouterr().out
    assert "38 остават" in out and "UTC" in out and "не гаранция" in out
    assert "test-key" not in out and "PRIVATE_LABEL" not in out


@pytest.mark.parametrize("status", [302, 401, 403, 429, 500])
def test_http_errors_are_unknown_not_zero(fake_session, capsys, status):
    session, calls = fake_session
    session.response = SimpleNamespace(status_code=status, json=lambda: pytest.fail("read error body"))
    assert cli.main(["models", "--free-quota"]) == 1
    assert len(calls) == 1
    assert "неизвестна квота" in capsys.readouterr().out


@pytest.mark.parametrize("response", [
    free_quota.requests.Timeout("test-key"),
    SimpleNamespace(status_code=200, json=lambda: {"data": {}}),
    SimpleNamespace(status_code=200, json=lambda: (_ for _ in ()).throw(ValueError("test-key"))),
])
def test_failure_never_prints_sensitive_response(fake_session, capsys, response):
    session, calls = fake_session
    session.response = response
    assert cli.main(["models", "--free-quota"]) == 1
    out = capsys.readouterr().out
    assert "неизвестна квота" in out and "test-key" not in out
    assert len(calls) == 1


def test_no_key_and_mixed_options_do_not_call_network(fake_session, monkeypatch, capsys):
    _, calls = fake_session
    monkeypatch.setattr(free_quota, "get_secret", lambda name: None)
    assert cli.main(["models", "--free-quota"]) == 1
    assert cli.main(["models", "--free-quota", "--check"]) == 2
    assert cli.main(["models", "--refresh", "--free-quota"]) == 2
    assert cli.main(["models", "--help"]) == 0
    assert "--free-quota" in capsys.readouterr().out
    assert not calls
