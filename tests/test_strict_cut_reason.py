"""A cut cloud reply must expose its continuation failure, not hide it as a length warning."""
from __future__ import annotations

import io
import json
from collections import deque
from types import SimpleNamespace

import pytest

import genesis_skills as gs
import genesis_terminal_agent as gta
from genesis_agent import brain, headless


@pytest.mark.parametrize('strict', [True, False])
@pytest.mark.parametrize('reason', [
    'Error: безплатен облак временно недостъпен | последна: HTTP_429',
    'Error: безплатен облак — OpenRouter поиска пауза; опитай най-рано след 1200 s',
])
def test_headless_cut_preserves_partial_and_strict_error(monkeypatch, tmp_path, capsys, strict, reason):
    monkeypatch.setattr(gs, '_WORKSPACE', tmp_path)
    monkeypatch.setenv('GENESIS_STRICT_FREE_CLOUD', '1' if strict else '0')
    monkeypatch.setattr(gta, 'current_provider', 'openrouter')
    monkeypatch.setattr(gta, 'current_model_id', 'fixture/zero:free')
    monkeypatch.setattr(gta, '_CODING_MODE', False)
    monkeypatch.setattr('genesis_agent.model_router.is_light_turn', lambda _: False)
    monkeypatch.setattr(gta, 'count_usage', lambda *a, **k: None)
    partial = 'Полезна първа част на отговора.'
    replies = deque([(partial, True), (reason, False),
                     ('Втори отговор.', True), ('', False)])
    sent = []

    def complete(self, messages, tools=None, **kw):
        sent.append(messages)
        content, capped = replies.popleft()
        self.answer_capped = capped
        return SimpleNamespace(raw_text=content, tool_calls=None, usage=None)

    monkeypatch.setattr(brain.Brain, 'complete', complete)
    monkeypatch.setattr('sys.stdin', io.StringIO(''))
    args = ['обясни темата подробно', '--json', '--cwd', str(tmp_path)]
    assert headless.run(args) == 1
    report = json.loads(capsys.readouterr().out)
    assert not report['ok'] and report['result'] == partial
    assert len(sent) == 2
    assert 'таван' in report['error']
    if strict:
        assert reason[6:].strip() in report['error']
        assert '„продължи“' not in report['error']
    else:
        assert '„продължи“' in report['error']
        assert reason[6:].strip() not in report['error']
    # The next cut, with no error text at all, must not reuse a stale reason.
    assert headless.run(args) == 1
    again = json.loads(capsys.readouterr().out)
    assert again['result'] == 'Втори отговор.'
    assert '„продължи“' in again['error'] and reason[6:].strip() not in again['error']
    assert len(sent) == 4


@pytest.mark.parametrize('strict,capped,light_text,has_calls,strong_error,preserve', [
    (True, True, 'Полезна първа част на отговора.', False, True, True),
    (False, True, 'Полезна първа част на отговора.', False, True, False),
    (True, True, '[Read_File: notes.txt]', False, True, False),
    (True, True, '[READ_FILE:', False, True, False),
    (True, True, '', False, True, False),
    (True, True, 'Partial with structured call.', True, True, False),
    (True, True, 'Полезна първа част на отговора.', False, False, False),
    (True, False, 'Цял лек отговор.', False, False, False),
])
def test_light_escalation_failure_keeps_only_safe_strict_partial(monkeypatch, tmp_path, capsys,
                                                              strict, capped, light_text, has_calls,
                                                              strong_error, preserve):
    monkeypatch.setattr(gs, '_WORKSPACE', tmp_path)
    monkeypatch.setenv('GENESIS_STRICT_FREE_CLOUD', '1' if strict else '0')
    monkeypatch.setattr(gta, 'current_provider', 'openrouter')
    monkeypatch.setattr(gta, 'current_model_id', 'fixture/zero:free')
    monkeypatch.setattr(gta, '_CODING_MODE', False)
    monkeypatch.setattr('genesis_agent.model_router.is_light_turn', lambda _: True)
    monkeypatch.setattr(gta, 'count_usage', lambda *a, **k: None)
    pause = 'Error: безплатен облак — OpenRouter поиска пауза; опитай най-рано след 1200 s'
    strong = pause if strong_error else 'Цял силен отговор.'
    replies = deque([(light_text, capped), (strong, False)])
    sent = []

    def complete(self, messages, tools=None, **kw):
        sent.append(messages)
        content, hit_cap = replies.popleft()
        self.answer_capped = hit_cap
        calls = [{"function": {"name": "READ_FILE", "arguments": "{}"}}] if has_calls and len(sent) == 1 else None
        return SimpleNamespace(raw_text=content, tool_calls=calls, usage=None)

    monkeypatch.setattr(brain.Brain, 'complete', complete)
    monkeypatch.setattr('sys.stdin', io.StringIO(''))
    # No draft that escaped from a failed escalation may reach tool execution.
    parsed = []
    original = gta.parse_and_execute_tools
    monkeypatch.setattr(gta, 'parse_and_execute_tools',
                        lambda text, *a, **k: parsed.append(text) or original(text, *a, **k))
    args = ['обясни темата подробно', '--json', '--cwd', str(tmp_path)]
    rc = headless.run(args)
    report = json.loads(capsys.readouterr().out)
    if strong_error:
        assert rc == 1 and not report['ok'] and '1200' in report['error']
        assert report['result'] == (light_text if preserve else '')
        assert parsed == []
        assert len(sent) == 2
        if preserve:
            assert 'таван' in report['error'] and 'недовършен' in report['error']
            replies.append(('Следващият отговор е цял.', False))
            assert headless.run(args) == 0
            again = json.loads(capsys.readouterr().out)
            assert again['ok'] and again['result'] == 'Следващият отговор е цял.'
            assert again['error'] is None and len(sent) == 3
    else:
        assert rc == 0 and report['ok']
        assert report['result'] == (strong if capped else light_text)
        assert len(sent) == (2 if capped else 1)
