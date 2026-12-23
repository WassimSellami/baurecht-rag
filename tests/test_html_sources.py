import pytest

from ingest.load_all import extract_html_body, load_baunvo


def test_declared_encoding_and_required_body(tmp_path):
    p = tmp_path / 'law.html'
    p.write_bytes('<meta charset="iso-8859-1"><div class="jnhtml">Für Grundstücke gilt die Regel.</div>'.encode('iso-8859-1'))
    assert extract_html_body(p, required_selector='div.jnhtml') == 'Für Grundstücke gilt die Regel.'
    p.write_text('<body>Navigation § 24 (weggefallen)</body>', encoding='utf-8')
    assert extract_html_body(p, required_selector='div.jnhtml') == ''


def test_baunvo_bodyless_pages_are_not_indexed():
    records = load_baunvo()
    if not records:
        pytest.skip('Optional local BauNVO source not present')
    assert not {'24', '26', '27'} & {r.article_number for r in records}
    assert all('\ufffd' not in r.text for r in records)
