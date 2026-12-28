from graph.build_graph import CITATION_RE, resolve_target


def test_citation_alias_and_article_suffix_are_case_insensitive():
    match = CITATION_RE.search('Nach art. 82C BAYBO gilt das Verfahren.')
    assert match
    assert resolve_target(match.group('kind'), match.group('num'), match.group('law'), 'de/baunvo') == 'by/baybo/art-82c'
    assert resolve_target('ART.', '82C', None, 'by/baybo') == 'by/baybo/art-82c'
    assert resolve_target('§', '35', 'BAUGB', 'by/baybo') == 'de/baugb/sec-35'
    compact = CITATION_RE.search('§ 1Ziffer 1a')
    assert compact and compact.group('num') == '1'
