"""A missing independent reviewer must not spend further strict-cloud turns."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from genesis_agent import autonomous_loop as al
from genesis_agent import brain, free_models, paths
from genesis_agent.executor import ExecResult
from genesis_agent.skill_loader import SKILLS_ROOT
from genesis_agent.storage_monitor import StorageReport
from genesis_agent.verifier import VerifyResult

WRITER = 'fixture/writer-200b:free'
REVIEWER = 'fixture/reviewer-120b:free'
CODE = '```python\nassert 2 + 3 == 5\nprint(5)\n```'


@pytest.mark.parametrize('case', ['unavailable', 'quota', 'yes', 'no_then_yes'])
def test_public_mission_uses_independent_review_without_rewriting_on_error(monkeypatch, tmp_path, case):
    monkeypatch.setenv('GENESIS_STRICT_FREE_CLOUD', '1')
    monkeypatch.setenv('OPENROUTER_API_KEY', 'synthetic-only')
    monkeypatch.setattr(paths, 'ENV_FILES', ())
    monkeypatch.setattr(brain, 'ENV_FILES', ())
    monkeypatch.setattr(brain, '_EXHAUSTED', {})
    monkeypatch.setattr(brain, '_KEY_429_MODELS', {})
    monkeypatch.setattr(brain, '_dead_models', lambda: set())
    monkeypatch.setattr('genesis_agent.provider_stats.deprioritize_flaky', lambda c: c)
    monkeypatch.setattr(free_models, 'CACHE_PATH', tmp_path / 'catalog.json')
    models = [WRITER] if case == 'unavailable' else [WRITER, REVIEWER]
    monkeypatch.setattr(free_models, '_fetch_catalog', lambda: [
        {'id': m, 'pricing': {'prompt': '0', 'completion': '0'}} for m in models])
    assert free_models.refresh()[0] == len(models)
    monkeypatch.setattr(al, 'check_storage', lambda: StorageReport(
        total_bytes=0, threshold_bytes=1, compression_required=False, log_path=None, candidates_path=None))
    monkeypatch.setattr(brain.Brain, 'build_context', lambda self, goal: '')
    monkeypatch.setattr(brain.Brain, 'system_prompt_base', lambda self: 'fixture')
    monkeypatch.setattr('genesis_agent.code_validate.validate_code_with_ruff', lambda c: (True, ''))
    monkeypatch.setattr('genesis_agent.verifier.verify_skill', lambda c: VerifyResult(
        verified=True, method='self_test_passed'))
    executed, saved, requests, quality = [], [], [], []
    monkeypatch.setattr(al, 'run_python_subprocess', lambda c: executed.append(c) or ExecResult(
        ok=True, stdout='5\n', stderr='', returncode=0))
    monkeypatch.setattr(al, 'save_skill', lambda **kw: saved.append(kw) or SKILLS_ROOT / 'fixture.md')
    monkeypatch.setattr(al, '_note_quality_failure', lambda b, count, threshold: quality.append(count) or count + 1)
    def no_repair(*args):
        pytest.fail('A passing self-test must not trigger emergency repair')
    monkeypatch.setattr(al, 'emergency_repair', no_repair)

    def reply(content, status=200):
        body = ({'choices': [{'message': {'content': content}, 'finish_reason': 'stop'}]}
                if status == 200 else {'error': {'message': content}})
        return SimpleNamespace(status_code=status, text=json.dumps(body), headers={}, json=lambda: body)

    def post(url, *, headers, json, timeout, **kwargs):
        assert url == 'https://openrouter.ai/api/v1/chat/completions'
        model = json['model']
        assert model in models
        requests.append(model)
        if model == WRITER:
            return reply(CODE)
        if case == 'quota':
            return reply('synthetic quota exhausted', 429)
        if case == 'no_then_yes' and requests.count(REVIEWER) == 1:
            return reply('NO: improve explanation')
        return reply('YES')

    monkeypatch.setattr(brain, '_post_with_deadline', post)
    outcome = al.run_autonomous_loop('compute the sum of two and three', max_rounds=3)
    if case in ('unavailable', 'quota'):
        assert not outcome.success and outcome.skill_path is None and not saved
        assert outcome.rounds == len(executed) == requests.count(WRITER) == 1
        assert not quality
        assert 'провер' in outcome.reason and 'Error:' in outcome.reason
        assert outcome.last_stdout == '5\n'
        if case == 'quota':
            assert 'HTTP_429' in outcome.reason
    else:
        assert outcome.success and len(saved) == 1
        assert outcome.rounds == (2 if case == 'no_then_yes' else 1)
        assert requests == [WRITER, REVIEWER] * outcome.rounds
        assert len(quality) == (1 if case == 'no_then_yes' else 0)
