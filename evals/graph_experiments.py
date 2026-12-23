"""Experimental graph ranking policies; never used by the production server."""
import re


def rank_candidates(direct, expanded, policy, limit=10, question=''):
    if policy not in {'none', 'append', 'integrated', 'bounded', 'intent'}:
        raise ValueError(f'Unknown policy: {policy}')
    unique = {r['chunk_id']: r for r in direct}
    graph = []
    for row in expanded:
        if row['chunk_id'] not in unique:
            unique[row['chunk_id']] = row
            graph.append(row)
    if policy == 'none':
        return direct[:limit]
    if policy == 'append':
        return [*direct, *graph][:limit]
    if policy == 'intent' and not intent_uses_graph(question):
        return direct[:limit]
    if policy == 'integrated':
        # A graph result contributes half the weight of a direct RRF list.
        graph_scores = {r['chunk_id']: 0.5 / (60 + i) for i, r in enumerate(graph, 1)}
        return sorted(unique.values(), key=lambda r: (-(r.get('_fusion_score', 0) + graph_scores.get(r['chunk_id'], 0)), r['chunk_id']))[:limit]
    # Allocate at most two places to new provisions; keep graph order from the server.
    available = {r['provision_id'] for r in direct[:limit]}
    selected = []
    for row in graph:
        if row['provision_id'] not in available:
            selected.append(row)
            available.add(row['provision_id'])
        if len(selected) == min(2, limit):
            break
    return [*direct[:max(0, limit-len(selected))], *selected][:limit]


def intent_uses_graph(question):
    return bool(re.search(r'\b(?:verweis|verweist|zusammenhang|ausnahme|grundlage|erm[aä]chtigung|überleitung|übergang|satzung)\w*\b|(?:art\.|§)\s*\d', question, re.IGNORECASE))
