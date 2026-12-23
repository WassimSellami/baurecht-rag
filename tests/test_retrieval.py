import asyncio
from unittest.mock import patch

import pytest

from evals.check_mcp import CASES, TOOLS, check, metrics
from store import queries


def test_discovery_via_stdio():
    assert set(asyncio.run(check())["tools"]) == TOOLS


def test_errors_and_empty_queries_count_as_misses():
    stats = metrics(
        [
            {"error": "timeout", "seconds": 2},
            {"hits": [], "seconds": 1},
            {"rank": 2, "seconds": 0.1},
        ]
    )
    assert stats["mrr"] == 1 / 6
    assert stats["hit@3"] == 1 / 3
    assert stats["errors"] == stats["empty"] == 1
    assert stats["p95"] == 2


@pytest.mark.parametrize("case", CASES[:3])
def test_permit_heading_survives_threshold(case):
    _, day, question, _ = case
    heading = {
        "chunk_id": "a",
        "law_id": "state",
        "article_number": "23",
        "title": None,
        "text": "Art. 23 Verfahrensfreie Bauvorhaben (1) Gebäude",
        "rank": 0.533,
    }
    mention = dict(heading, chunk_id="b", text="(1) Nicht verfahrensfreie Bauvorhaben")
    trace = {}
    with (
        patch.object(queries, "_passage_coverage", return_value=(2, 2)),
        patch.object(queries, "_search_exact_citation", return_value=None),
        patch.object(queries, "search_law", return_value=[]) as lexical,
        patch.object(queries, "search_law_dense", return_value=[mention, heading]),
        patch.object(queries, "_expand_graph_candidates", return_value=[]),
    ):
        result = queries.search_law_hybrid_detailed(question, day, trace=trace)
    assert "verfahrensfreie bauvorhaben" in lexical.call_args.args[0]
    assert [r["chunk_id"] for r in result["results"]] == ["a"]
    assert trace["rerank"]["b"]["decision"] == "below threshold"
    assert trace["final"] == ["a"]
    assert "trace" not in result


def test_no_expansion_for_permit_expiration():
    assert not queries._permit_phrase("Wann erlischt meine Baugenehmigung?")


def test_wrong_law_marker_cannot_resolve_to_an_article():
    with pytest.raises(ValueError, match="marker"):
        queries._search_exact_citation("§ 57 BayBO", queries.date(2026, 4, 2), None, None, 5)


def test_compare_rejects_mismatched_cases_and_counts_errors():
    from evals.compare_runs import compare

    row = {"id": "test", "args": {}, "target": "p", "seconds": 1, "rank": 2}
    base = {"dataset": "draft", "rows": [row]}
    new = {"dataset": "draft", "rows": [{**row, "rank": None, "error": "timeout"}]}
    assert compare(base, new)[0]["regression"]
    new["rows"][0]["args"] = {"limit": 1}
    with pytest.raises(ValueError):
        compare(base, new)
