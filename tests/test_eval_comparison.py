import json
from pathlib import Path

from evals.compare_retrievers import MODES, summarize


def test_metrics_include_failures_and_duplicate_provisions():
    cases = [
        {'required_evidence': [['a'], ['b']]},
        {'required_evidence': [['c']]},
    ]
    rows = [{mode: {'provisions': ['a', 'a', 'b'], 'seconds': 1.0} for mode in MODES}, {'error': 'failure'}]
    result = summarize(rows, cases)['hybrid']
    assert result['hit1'] == 0.5
    assert result['recall5'] == 0.5
    assert result['coverage10'] == 0.5
    assert result['coverage5'] == 0.5
    assert result['group_recall5'] == 0.5
    assert result['mrr'] == 0.5
    assert result['failures'] == 1


def test_draft_questions_have_no_corrupted_question_marks():
    cases = json.loads(Path('evals/datasets/v2-draft.json').read_text(encoding='utf-8'))
    assert sum(c['split'] == 'development' for c in cases) >= 30
    assert any(c['split'] == 'held_out' for c in cases)
    assert all(c['question'].endswith('?') and '?' not in c['question'][:-1] for c in cases)


def test_mcp_mode_metrics_include_failures_and_duplicate_passages():
    from evals.compare_mcp_modes import summarize as summarize_mcp

    stats = summarize_mcp([
        {'targets': ['a', 'b'], 'provision_ids': ['a', 'a', 'b'], 'seconds': 1.0},
        {'targets': ['c'], 'error': 'failure', 'seconds': 2.0},
    ])
    assert stats['hit1'] == 0.5
    assert stats['recall5'] == 0.5
    assert stats['complete5'] == 0.5
    assert stats['errors'] == 1
