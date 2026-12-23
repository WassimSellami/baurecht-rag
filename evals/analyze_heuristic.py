"""Per-candidate heuristic diagnostics and single-feature ablations."""
import argparse
import json
from collections import Counter
from datetime import date
from pathlib import Path

from store import queries as q

ABLATIONS = ('filter', 'coverage', 'bm25', 'dense', 'heading_bonus', 'transition_bonus')


def analyze(case):
    question, day, place = case['question'], date.fromisoformat(case['as_of']), case['place']
    lexical = q.search_law((question + ' ' + q._permit_phrase(question)).strip(), day, place=place, limit=80)
    dense = q.search_law_dense(question, day, place=place, limit=80)
    if not dense:
        raise ValueError('Dense retrieval is unavailable')
    fused, scores, dense_scores = {}, Counter(), {}
    for results in (lexical, dense):
        for rank, row in enumerate(results, 1):
            fused.setdefault(row['chunk_id'], dict(row))
            scores[row['chunk_id']] += 1 / (q._RRF_K + rank)
    for row in dense:
        dense_scores[row['chunk_id']] = row['rank']
    direct = sorted(fused.values(), key=lambda r: (-scores[r['chunk_id']], r['law_id'], r['article_number'], r['chunk_id']))
    for r in direct:
        r['_fusion_score'] = scores[r['chunk_id']]
        r['_dense_similarity'] = dense_scores.get(r['chunk_id'], 0.0)
    expected = set().union(*map(set, case['required_evidence']))
    def position(items):
        return next((i for i, r in enumerate(items, 1) if r['provision_id'] in expected), None)
    traces, outputs = {}, {}
    for name in ('baseline', *ABLATIONS):
        trace = {}
        outputs[name] = q._rerank_candidates(question, direct, 10, as_of=day, trace=trace,
                    disabled_features=frozenset() if name == 'baseline' else frozenset([name]))
        traces[name] = trace
    expected_candidates = [r for r in direct if r['provision_id'] in expected]
    decisions = [traces['baseline']['rerank'][r['chunk_id']]['decision'] for r in expected_candidates]
    original, final = position(direct[:10]), position(outputs['baseline'])
    if original and (not final or final > original):
        cause = 'threshold_filter' if expected_candidates and all(x == 'below threshold' for x in decisions) else 'score_reordering_or_cutoff'
    elif not original and final:
        cause = 'improved'
    else:
        cause = 'unchanged_or_no_regression'
    return {'id': case['id'], 'question': question, 'expected_evidence': case['required_evidence'],
            'label_review': 'draft; legal relevance not independently reviewed',
            'original_rank': original, 'reranked_rank': final, 'classification': cause,
            'candidates': [{'chunk_id': r['chunk_id'], 'provision_id': r['provision_id'],
                            'fusion_rank': i, **traces['baseline']['rerank'][r['chunk_id']]}
                           for i, r in enumerate(direct, 1)],
            'rankings': {name: [{'chunk_id': r['chunk_id'], 'provision_id': r['provision_id'], 'score': r['rank']} for r in rows] for name, rows in outputs.items()},
            'ablation_expected_ranks': {name: position(rows) for name, rows in outputs.items()}}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    cases = [c for c in json.loads(Path('evals/datasets/v2-draft.json').read_text(encoding='utf-8')) if c['split'] == 'development']
    rows = []
    for case in cases:
        try:
            rows.append(analyze(case))
            print(case['id'], rows[-1]['classification'], flush=True)
        except Exception as exc:  # noqa: BLE001 - preserve failures in report
            rows.append({'id': case['id'], 'error': repr(exc)})
    Path(args.output).write_text(json.dumps(rows, indent=2, ensure_ascii=False)+'\n', encoding='utf-8')


if __name__ == '__main__':
    main()
