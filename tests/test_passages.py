import pytest

from ingest.load_all import load_baybo_current, load_baybo_snapshots
from store.passages import build_passages


def test_list_items_keep_shared_condition_and_ignore_dates():
    text = '(1) Erlaubt sind 1.folgende Anlagen: a) Garagen bis 50 m², 2. Bauwerke vom 2. Mai 2025, 3. sonstige Anlagen.'
    rows = build_passages('v', 'by/baybo', '57', text)
    items = [r for r in rows if r['chunk_type'] == 'item']
    assert [r['chunk_label'] for r in items] == ['Abs. 1 Nr. 1', 'Abs. 1 Nr. 2', 'Abs. 1 Nr. 3']
    assert all('Erlaubt sind' in r['text'] for r in items)
    assert 'vom 2. Mai 2025' in items[1]['text']
    assert '3. sonstige Anlagen' not in items[1]['text']
    assert len(build_passages('v', 'by/baybo', '1', '(1) Vom 1. Mai bis zum 2. Juni gilt die Frist.')) == 1


def test_art57_compact_and_html_lists_are_split():
    snapshots, _, _ = load_baybo_snapshots()
    records = [r for r in load_baybo_current() + snapshots if r.article_number == '57']
    if not records:
        pytest.skip('Optional BayBO sources not present')
    for record in records:
        rows = build_passages(record.version_id, record.law_id, record.article_number, record.text)
        items = [r for r in rows if r['chunk_label'] and r['chunk_label'].startswith('Abs. 1 Nr.')]
        assert len(items) >= 16
        assert max(len(r['text']) for r in rows) < 4000
        assert all('Verfahrensfrei sind' in r['text'] for r in items)
        assert 'Garagen' in items[0]['text']
