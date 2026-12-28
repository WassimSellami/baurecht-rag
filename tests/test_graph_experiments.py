from evals.graph_experiments import intent_uses_graph, rank_candidates


def test_graph_policies_are_bounded_and_intent_gated():
    direct = [{'chunk_id': str(i), 'provision_id': str(i), '_fusion_score': 1/(60+i)} for i in range(1, 11)]
    graph = [{'chunk_id': 'new', 'provision_id': 'new'}, {'chunk_id': 'new2', 'provision_id': 'new2'}]
    assert rank_candidates(direct, graph, 'append') == direct
    result = rank_candidates(direct, graph, 'bounded')
    assert [r['provision_id'] for r in result[-2:]] == ['new', 'new2']
    assert len(result) == 10
    assert rank_candidates(direct, graph, 'intent', question='Wie hoch ist das Dach?') == direct
    assert intent_uses_graph('Welche Ausnahme gilt nach Art. 63?')
    assert rank_candidates(direct, graph, 'intent', question='Welche Ausnahme gilt nach Art. 63?') == result
