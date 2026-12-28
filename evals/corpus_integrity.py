"""Compare a rebuilt corpus with a restored baseline in isolated databases."""
import json
import os

import psycopg

from store.passages import build_passages

CHECKS = {
 'versions': 'select count(*) from provision_versions',
 'provisions': 'select count(*) from provisions',
 'chunks': 'select count(*) from provision_chunks',
 'embeddings': 'select count(*) from passage_embeddings',
 'edges': 'select count(*) from graph_edges',
 'unverified_versions': 'select count(*) from provision_versions where not effective_date_verified',
 'orphan_embeddings': 'select count(*) from passage_embeddings e left join provision_chunks c on c.chunk_id=e.passage_id where c.chunk_id is null',
 'missing_embeddings': "select count(*) from provision_chunks c left join passage_embeddings e on e.passage_id=c.chunk_id and e.model_id='BAAI/bge-m3' where e.passage_id is null",
 'wrong_parents': 'select count(*) from provision_chunks c join provision_versions v on v.version_id=c.version_id where c.parent_provision_id<>v.provision_id',
 'duplicate_provisions': 'select count(*) from (select law_id,article_number from provisions group by law_id,article_number having count(*)>1) x',
 'overlapping_versions': "select count(*) from provision_versions a join provision_versions b on a.provision_id=b.provision_id and a.version_id<b.version_id and daterange(a.valid_from,a.valid_to,'[]') && daterange(b.valid_from,b.valid_to,'[]')",
 'dangling_edges': """select count(*) from graph_edges e where
 (e.edge_type='refers_to' and (not exists(select 1 from provision_versions v where v.version_id=e.source_id) or not exists(select 1 from provisions p where p.id=e.target_id))) or
 (e.edge_type='based_on' and (not exists(select 1 from laws l where l.id=e.source_id) or not exists(select 1 from provisions p where p.id=e.target_id))) or
 (e.edge_type='supersedes' and (not exists(select 1 from provision_versions v where v.version_id=e.source_id) or not exists(select 1 from provision_versions v where v.version_id=e.target_id)))""",
 'annex_rows': "select count(*) from provision_chunks where parent_provision_id='by-passau/stpls/anlage-1' and citation like 'Anlage 1 Nr.%'",
}


def audit(url):
 with psycopg.connect(url) as c:
  result={name:c.execute(sql).fetchone()[0] for name,sql in CHECKS.items()}
  result['fingerprint']=c.execute("select md5(string_agg(version_id || ':' || content_hash, ',' order by version_id)) from provision_versions").fetchone()[0]
  result['by_law']=c.execute('select p.law_id,count(*) from provision_versions v join provisions p on p.id=v.provision_id group by p.law_id order by p.law_id').fetchall()
  expected = {}
  for vid,text,lid,article in c.execute('select v.version_id,v.text,p.law_id,p.article_number from provision_versions v join provisions p on p.id=v.provision_id'):
   expected.update((p['chunk_id'],p['text']) for p in build_passages(vid,lid,article,text))
  actual = dict(c.execute('select chunk_id,text from provision_chunks').fetchall())
  result['obsolete_passages'] = len(actual.keys() - expected.keys())
  result['missing_passages'] = len(expected.keys() - actual.keys())
  result['mismatched_passage_texts'] = sum(actual[k] != expected[k] for k in actual.keys() & expected.keys())
  return result

if __name__ == '__main__':
 print(json.dumps({'old':audit(os.environ['OLD_DATABASE_URL']), 'replacement':audit(os.environ['DATABASE_URL'])},indent=2))
