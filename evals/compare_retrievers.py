"""Controlled draft retrieval comparison on a private corpus; no external APIs."""
import argparse
import hashlib
import json
import math
import os
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path
from statistics import mean, median
from time import perf_counter

import psycopg

from evals.graph_experiments import rank_candidates
from store import queries as q

MODES = ('bm25', 'dense', 'hybrid', 'hybrid_rerank', 'hybrid_graph', 'hybrid_graph_rerank',
         'graph_integrated', 'graph_bounded', 'graph_intent')


def evaluate(case):
    question, day, place = case['question'], date.fromisoformat(case['as_of']), case['place']
    start = perf_counter()
    lexical = q.search_law((question + ' ' + q._permit_phrase(question)).strip(), day, place=place, limit=80)
    t_bm = perf_counter() - start
    start = perf_counter()
    dense = q.search_law_dense(question, day, place=place, limit=80)
    t_dense = perf_counter() - start
    if not dense:
        raise RuntimeError('No dense results; benchmark requires a complete embedding index')
    scores, candidates, sims = Counter(), {}, {}
    for results in (lexical, dense):
        for rank, row in enumerate(results, 1):
            scores[row['chunk_id']] += 1 / (q._RRF_K + rank)
            candidates.setdefault(row['chunk_id'], dict(row))
    for row in dense:
        sims[row['chunk_id']] = row['rank']
    direct = sorted(candidates.values(), key=lambda r: (-scores[r['chunk_id']], r['law_id'], r['article_number'], r['chunk_id']))
    for row in direct:
        row['_fusion_score'] = scores[row['chunk_id']]
        row['_dense_similarity'] = sims.get(row['chunk_id'], 0.0)
    start = perf_counter()
    rerank = q._rerank_candidates(question, direct, 10, as_of=day)
    t_rerank = perf_counter() - start
    start = perf_counter()
    graph = q._expand_graph_candidates(direct[:5], day, place, None, limit=50)
    extended = {r['chunk_id']: dict(r) for r in direct}
    for row in graph:
        if row['chunk_id'] in extended and row.get('originating_hit'):
            item = dict(row)
            item['_fusion_score'] = scores[row['chunk_id']]
            item['_dense_similarity'] = sims.get(row['chunk_id'], 0.0)
            extended[row['chunk_id']] = item
        elif row['chunk_id'] not in extended:
            item = dict(row)
            item['_fusion_score'] = 0.0
            item['_dense_similarity'] = 0.0
            extended[item['chunk_id']] = item
    t_graph = perf_counter() - start
    start = perf_counter()
    graph_rerank = q._rerank_candidates(question, list(extended.values()), 10, as_of=day)
    t_graph_rerank = perf_counter() - start
    policies, policy_times = {}, {}
    for policy in ('integrated', 'bounded', 'intent'):
        start = perf_counter()
        policies[policy] = rank_candidates(direct, graph, policy, question=question)
        policy_times[policy] = perf_counter() - start
    rankings = {'bm25': lexical[:10], 'dense': dense[:10], 'hybrid': direct[:10],
                'hybrid_rerank': rerank, 'hybrid_graph': list(extended.values())[:10],
                'hybrid_graph_rerank': graph_rerank,
                **{f'graph_{p}': rows for p, rows in policies.items()}}
    timings = {'bm25': t_bm, 'dense': t_dense, 'hybrid': t_bm+t_dense,
               'hybrid_rerank': t_bm+t_dense+t_rerank, 'hybrid_graph': t_bm+t_dense+t_graph,
               'hybrid_graph_rerank': t_bm+t_dense+t_graph+t_graph_rerank,
               **{f'graph_{p}': t_bm+t_dense+t_graph+t for p, t in policy_times.items()}}
    result = {mode: {'provisions': [r['provision_id'] for r in rankings[mode]], 'seconds': timings[mode]} for mode in MODES}
    result['graph_diagnostics'] = {'returned': len(graph),
                                   'new_chunks': sum(r['chunk_id'] not in candidates for r in graph),
                                   'new_provisions': len({r['provision_id'] for r in graph} - {r['provision_id'] for r in direct})}
    relevant = set().union(*map(set, case['required_evidence']))
    baseline = set(result['hybrid']['provisions'])
    result['graph_diagnostics']['outcomes'] = {}
    for mode in ('hybrid_graph', 'graph_integrated', 'graph_bounded', 'graph_intent'):
        current = set(result[mode]['provisions'])
        result['graph_diagnostics']['outcomes'][mode] = {
            'added_labelled_relevant': len((current - baseline) & relevant),
            'displaced_labelled_relevant': len((baseline - current) & relevant),
            'added_unjudged': len((current - baseline) - relevant),
        }
    return result


def summarize(rows, cases):
    result = {}
    for mode in MODES:
        measures = []
        for case, row in zip(cases, rows):
            hits = row.get(mode, {}).get('provisions', [])
            groups = [set(g) for g in case['required_evidence']]
            relevant = set.union(*groups)
            # Keep original passage positions: duplicated provisions do not gain additional credit.
            ranks = [i for i, p in enumerate(hits, 1) if p in relevant and p not in hits[:i-1]]
            found5, found10 = set(hits[:5]), set(hits[:10])
            ideal = sum(1 / math.log2(i+1) for i in range(1, min(len(relevant),10)+1))
            measures.append({'hit1': float(bool(hits) and hits[0] in relevant),
                'recall5': len(found5 & relevant)/len(relevant), 'recall10': len(found10 & relevant)/len(relevant),
                'mrr': 1/ranks[0] if ranks else 0, 'ndcg10': sum(1/math.log2(i+1) for i in ranks)/ideal,
                'coverage5': float(all(g & found5 for g in groups)),
                'coverage10': float(all(g & found10 for g in groups)),
                'group_recall5': sum(bool(g & found5) for g in groups)/len(groups),
                'group_recall10': sum(bool(g & found10) for g in groups)/len(groups)})
        times = sorted(row[mode]['seconds'] for row in rows if mode in row)
        result[mode] = {key: mean(x[key] for x in measures) for key in measures[0]}
        result[mode].update(p50=median(times) if times else None, p95=times[(95*len(times)-1)//100] if times else None,
                            failures=len(rows)-len(times))
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--dataset', default='evals/datasets/v2-draft.json')
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    cases = [c for c in json.loads(Path(args.dataset).read_text(encoding='utf-8')) if c['split'] == 'development']
    for case in cases:
        if 'required_evidence_groups' in case:
            case['required_evidence'] = [group['acceptable_evidence'] for group in case['required_evidence_groups']]
    if not cases:
        raise ValueError('No development cases')
    # Warm model and caches outside timed samples.
    evaluate(cases[0])
    rows = []
    for case in cases:
        try:
            row = evaluate(case)
        except Exception as exc:  # noqa: BLE001 - count every failed case
            row = {'error': f'{type(exc).__name__}: {exc}'}
        rows.append(row)
        print(case['id'], row.get('error', 'ok'), flush=True)
    with psycopg.connect(q.database_conninfo()) as conn:
        fingerprint = conn.execute("""select md5(string_agg(version_id || ':' || content_hash, ',' order by version_id))
                                      from provision_versions""").fetchone()[0]
    report = {'dataset': args.dataset, 'dataset_sha256': hashlib.sha256(Path(args.dataset).read_bytes()).hexdigest(),
              'timestamp': datetime.now(UTC).isoformat(), 'corpus_fingerprint': fingerprint,
              'model': q.MODEL_ID, 'environment': os.environ.get('EVAL_ENVIRONMENT', 'unspecified'),
              'split': 'development', 'cases': cases, 'rows': rows,
              'configuration': '80 candidates per retriever, RRF, top 5 graph seeds, 50 expanded passages; shared component times summed',
              'metrics': summarize(rows,cases),
              'categories': {category: summarize([r for c,r in zip(cases,rows) if c['category'] == category],
                                                 [c for c in cases if c['category'] == category])
                             for category in sorted({c['category'] for c in cases})}}
    Path(args.output).write_text(json.dumps(report,indent=2,ensure_ascii=False)+'\n',encoding='utf-8')
    lines = ['| Mode | Hit@1 | Recall@5 | Recall@10 | Group recall@5 | Group recall@10 | Complete@5 | Complete@10 | MRR | nDCG@10 | P50 s | P95 s | Failures |',
             '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for mode, m in report['metrics'].items():
        values = [m[k] for k in ('hit1','recall5','recall10','group_recall5','group_recall10',
                                  'coverage5','coverage10','mrr','ndcg10','p50','p95')]
        lines.append('| ' + mode + ' | ' + ' | '.join(f'{v:.3f}' if v is not None else 'n/a' for v in values) + f' | {m["failures"]} |')
    Path(args.output).with_suffix('.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')


if __name__ == '__main__':
    main()
