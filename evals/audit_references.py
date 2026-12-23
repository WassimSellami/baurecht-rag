"""Inventory unresolved regex citations without inferring missing legal relationships."""
import argparse
import json
from collections import Counter
from pathlib import Path

import psycopg

from graph.build_graph import CITATION_RE, LAW_NAME_TO_ID, resolve_target
from store.queries import database_conninfo


def audit():
    with psycopg.connect(database_conninfo()) as conn:
        provisions = {r[0] for r in conn.execute('select id from provisions')}
        versions = conn.execute('select v.version_id,p.law_id,v.text from provision_versions v join provisions p on p.id=v.provision_id order by v.version_id').fetchall()
    rows = []
    for version_id, law_id, text in versions:
        for match in CITATION_RE.finditer(text or ''):
            kind = match.group('kind_first') or match.group('kind')
            number = match.group('num_first') or match.group('num')
            explicit = match.group('law_first') or match.group('law')
            target = resolve_target(kind, number, explicit, law_id)
            if target in provisions:
                continue
            if explicit and explicit.casefold() not in {name.casefold() for name in LAW_NAME_TO_ID}:
                category = 'explicit_outside_supported_corpus'
            elif target:
                category = 'target_provision_absent_cause_unverified'
            else:
                category = 'ambiguous_or_unsupported_implicit_reference'
            rows.append({'source_version':version_id, 'citation':match.group(0).strip(),
                         'proposed_target':target, 'category':category})
    return {'counts':dict(Counter(r['category'] for r in rows)), 'total':len(rows), 'references':rows,
            'limitations':'Only regex-detected unresolved occurrences; parser misses and historical causes require independent review.'}


def main():
    p=argparse.ArgumentParser();p.add_argument('--output',required=True);args=p.parse_args()
    Path(args.output).write_text(json.dumps(audit(),ensure_ascii=False,indent=2)+'\n',encoding='utf-8')


if __name__ == '__main__':
    main()
