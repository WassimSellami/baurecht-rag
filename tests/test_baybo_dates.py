from datetime import date

import pytest

from ingest.load_all import baybo_html_start_date, load_baybo_current, load_baybo_snapshots


def test_baybo_version_date_comes_from_source_metadata(tmp_path):
    page = tmp_path / 'article.html'
    page.write_text('<div id="doc-metadata">Text gilt ab: 01.05.2026</div>', encoding='utf-8')
    assert baybo_html_start_date(page) == date(2026, 5, 1)
    page.write_text('<main>Text gilt ab: 01.05.2026</main>', encoding='utf-8')
    with pytest.raises(ValueError, match='Missing or ambiguous'):
        baybo_html_start_date(page)
    page.write_text('<div id="doc-metadata">Text gilt ab: 01.05.2026 Text gilt ab: 01.04.2026</div>', encoding='utf-8')
    with pytest.raises(ValueError, match='Missing or ambiguous'):
        baybo_html_start_date(page)


def test_baybo_cached_html_is_not_backdated():
    records = load_baybo_current()
    if not records:
        pytest.skip('Optional local BayBO source not present')
    assert all(r.valid_from == date(2026, 5, 1) for r in records)
    assert all(not r.effective_date_verified for r in records)
    assert all(r.version_id.endswith('/2026-05-01') for r in records)
    by_article = {r.article_number: r for r in records}
    assert by_article['57'].valid_to == date(2026, 12, 31)
    assert by_article['44a'].valid_to == date(2026, 12, 31)
    assert by_article['1'].valid_to is None


def test_unallocated_article_markers_are_not_ingested():
    records, _, markers = load_baybo_snapshots()
    if not records:
        pytest.skip('Optional historical BayBO source not present')
    assert all('aufgrund neuer Artikelfolge in nachfolgender Neufassung nicht mehr belegt' not in r.text for r in records)
    assert len(markers) == 30
    assert {version for version, _, _, _ in markers} == {'2025-10-01', '2026-01-01'}
    assert {article for _, article, _, _ in markers} == {'8a', '22a', '25a', '25b', '25c', '38a', '44b', '44c', '44d', '68a', '68b', '68c', '71a', '74a', '74b'}
    assert not any(r.article_number in {article for _, article, _, _ in markers} and r.version_id.endswith(('/2025-10-01', '/2026-01-01')) for r in records)
