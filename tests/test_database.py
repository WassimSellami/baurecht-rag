"""Integration checks against a disposable database supplied by the caller."""

import os
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import psycopg

from graph.build_graph import build_edges
from ingest.load_all import VersionRecord, apply_to_db
from mcp_server import server
from store.embed_provisions import embed_missing

DB = os.environ.get("BAURECHT_TEST_DATABASE_URL")


@unittest.skipUnless(DB, "Set BAURECHT_TEST_DATABASE_URL to an empty disposable database")
class DatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.environment = patch.dict(os.environ, {"DATABASE_URL": DB})
        cls.environment.start()
        with psycopg.connect(DB) as conn:
            conn.execute(Path("store/schema.sql").read_text(encoding="utf-8"))
            conn.execute("INSERT INTO places (id,name,level) VALUES ('de-by','Bayern','state')")
            conn.execute(
                "INSERT INTO laws VALUES ('by/baybo','BayBO','Bayerische Bauordnung','state','Bayern','de-by')"
            )
            conn.execute(
                "INSERT INTO provisions (id,law_id,article_number,title) VALUES ('by/baybo/art-57','by/baybo','57','Carport'), ('by/baybo/art-6','by/baybo','6','Abstand')"
            )
            conn.execute("""INSERT INTO provision_versions
                (version_id,provision_id,text,valid_from,valid_to,content_hash,source_url,effective_date_verified)
                VALUES ('v1','by/baybo/art-57','Carport nach Art. 6', '2025-01-01','2025-12-31','hash1','https://example.org/1',false),
                       ('v2','by/baybo/art-57','Carport neu nach Art. 6', '2026-01-01',NULL,'hash2','https://example.org/2',true),
                       ('v3','by/baybo/art-6','Abstand gilt', '2025-01-01',NULL,'hash3','https://example.org/3',true)""")
            conn.execute(
                "INSERT INTO graph_edges (source_id,edge_type,target_id,raw_citation,extraction_method) VALUES ('v1','refers_to','by/baybo/art-6','Art. 6','manual')"
            )
            conn.execute(
                "INSERT INTO provision_chunks (chunk_id,version_id,ordinal,parent_provision_id,citation,chunk_type,text) VALUES ('c1','v1',1,'by/baybo/art-57','Art. 57 BayBO','provision','Carport nach Art. 6')"
            )

    @classmethod
    def tearDownClass(cls):
        cls.environment.stop()

    def test_exact_citation_matches_whole_labels(self):
        with psycopg.connect(DB) as conn:
            for n, label in enumerate(("Abs. 10 Nr. 1", "Abs. 1 Nr. 10", "Abs. 1 Nr. 1"), 2):
                conn.execute("""
                    INSERT INTO provision_chunks
                    (chunk_id,version_id,ordinal,parent_provision_id,citation,chunk_type,chunk_label,text)
                    VALUES (%s,'v2',%s,'by/baybo/art-57',%s,'item',%s,'Test')
                """, (f"item-{n}", n, f"Art. 57 {label}", label))
        result = server.search_law("Art. 57 Abs. 1 Nr. 1 BayBO", "de-by", "2026-01-01")
        self.assertEqual([r["passage_id"] for r in result["results"]], ["item-4"])

    def test_all_tools_with_real_queries(self):
        self.assertEqual(
            server.get_norm("BayBO Art. 57", "2025-02-01")["version"]["version_id"], "v1"
        )
        self.assertEqual(len(server.list_versions("BayBO Art. 57")["versions"]), 2)
        self.assertTrue(
            server.diff_versions("BayBO Art. 57", "2025-01-01", "2026-01-01")["diff"][
                "word_changes"
            ]
        )
        self.assertEqual(
            server.resolve_references("BayBO Art. 57", "2025-02-01")["references"][0]["version_id"],
            "v3",
        )
        outgoing = server.resolve_references("BayBO Art. 57", "2025-02-01", "outgoing")["references"][0]
        self.assertFalse(outgoing["source_effective_date_verified"])
        self.assertTrue(outgoing["target_effective_date_verified"])
        self.assertFalse(outgoing["edge_verified"])
        self.assertEqual(outgoing["extraction_method"], "manual")
        incoming = server.resolve_references("BayBO Art. 6", "2025-02-01", "incoming")["references"][0]
        self.assertFalse(incoming["source_effective_date_verified"])
        self.assertTrue(incoming["target_effective_date_verified"])
        self.assertEqual(incoming["target_url"], "https://example.org/3")
        self.assertTrue(server.applicable_law("Carport", "de-by", "2025-02-01")["results"])
        check = server.check_citation("A claim", "BayBO Art. 57", "2025-02-01")
        self.assertIsNone(check["valid_on_date"])
        self.assertTrue(check["changed_after"])
        self.assertEqual(check["claim_support_assessment"], "not_assessed")
        result = server.search_law("Carport", "de-by", "2025-02-01")
        self.assertFalse(result["results"][0]["effective_date_verified"])
        self.assertIn("unverified", result["notice"])

    def test_verified_boundary_after_uncertain_version(self):
        for day, expected in (("2024-12-31", None), ("2025-12-31", None), ("2026-01-01", True)):
            result = server.check_citation("claim", "Art. 57 BayBO", day)
            self.assertIs(result["valid_on_date"], expected)
        missing = server.check_citation("claim", "Art. 57 BayBO", "2024-12-31")
        self.assertEqual(missing["coverage_status"], "missing_version")
        self.assertIsNone(missing["changed_after"])

    def test_bracketed_corpus_gaps_are_reported(self):
        with psycopg.connect(DB) as conn:
            conn.execute("INSERT INTO provisions (id,law_id,article_number) VALUES ('by/baybo/art-3','by/baybo','3')")
            conn.execute("""INSERT INTO provision_versions
                (version_id,provision_id,text,valid_from,valid_to,content_hash,source_url,effective_date_verified)
                VALUES ('gap-old','by/baybo/art-3','old','2025-01-01','2025-01-31','gap1','https://example.org/a',true),
                       ('gap-new','by/baybo/art-3','new','2025-03-01',NULL,'gap2','https://example.org/b',false)""")
        gaps = server.queries.temporal_coverage_gaps(date(2025, 2, 1), 'de-by', None)
        self.assertEqual(gaps, [{'law_id': 'by/baybo', 'provisions_with_gaps': 1}])
        self.assertEqual(server.queries.temporal_coverage_gaps(date(2025, 3, 1), 'de-by', None), [])
        result = server.search_law('Art. 57 BayBO', 'de-by', '2025-02-01')
        self.assertEqual(result['temporal_coverage_gaps'], gaps)
        self.assertIn('no stored version', result['notice'])

    def test_existing_version_conflict_stops_update(self):
        record = VersionRecord(
            "by/baybo",
            "by/baybo/art-57",
            "57",
            None,
            "v1",
            "changed",
            date(2025, 1, 1),
            date(2025, 12, 31),
            None,
            False,
            "different-hash",
            "https://example.org/1",
        )
        with self.assertRaisesRegex(ValueError, "Existing version differs"):
            apply_to_db([record], DB)
        self.assertEqual(
            server.get_norm("BayBO Art. 57", "2025-02-01")["version"]["content_hash"], "hash1"
        )

    def test_expired_cached_version_is_not_returned_as_future_law(self):
        with psycopg.connect(DB) as conn:
            conn.execute("INSERT INTO provisions (id,law_id,article_number) VALUES ('by/baybo/art-4','by/baybo','4')")
            conn.execute("""INSERT INTO provision_versions
                (version_id,provision_id,text,valid_from,valid_to,content_hash,source_url,effective_date_verified)
                VALUES ('future-old','by/baybo/art-4','old','2026-05-01','2026-12-31','future','https://example.org/future',false)""")
        result = server.check_citation('claim', 'Art. 4 BayBO', '2027-01-01')
        self.assertIsNone(result['valid_on_date'])
        self.assertEqual(result['coverage_status'], 'missing_version')
        self.assertIn('by/baybo', {gap['law_id'] for gap in server.queries.temporal_coverage_gaps(date(2027, 1, 1), 'de-by', None)})

    def test_only_verified_authorization_edges_are_exposed(self):
        with psycopg.connect(DB) as conn:
            conn.execute("INSERT INTO places (id,name,level,parent_id) VALUES ('de-by-test','Test','municipal','de-by')")
            conn.execute("INSERT INTO laws VALUES ('by-test/statute','TestS','Test statute','municipal','Test','de-by-test')")
            conn.execute("INSERT INTO provisions (id,law_id,article_number) VALUES ('by-test/statute/sec-1','by-test/statute','1')")
            conn.execute("""INSERT INTO provision_versions
                (version_id,provision_id,text,valid_from,content_hash,source_url,effective_date_verified)
                VALUES ('municipal-v1','by-test/statute/sec-1','Parkraum nach Art. 6 BayBO','2025-01-01','hash4','https://example.org/4',false)""")
            conn.execute("""INSERT INTO graph_edges (source_id,edge_type,target_id,raw_citation,extraction_method)
                VALUES ('by-test/statute','based_on','by/baybo/art-6','Art. 6 BayBO','manual')""")
            conn.execute("""INSERT INTO provision_chunks (chunk_id,version_id,ordinal,parent_provision_id,citation,chunk_type,text)
                VALUES ('state-chunk','v3',1,'by/baybo/art-6','Art. 6 BayBO','provision','Abstand gilt')""")
        seed = {"version_id": "municipal-v1", "provision_id": "by-test/statute/sec-1",
                "law_id": "by-test/statute", "citation": "§ 1 TestS"}
        self.assertEqual(server.queries._expand_graph_candidates([seed], date(2025, 2, 1), 'de-by-test', None, 10), [])
        result = server.applicable_law('Parkraum', 'de-by-test', '2025-02-01')['results']
        self.assertEqual(result[0]['enabling_references'], [])
        with psycopg.connect(DB) as conn:
            conn.execute("UPDATE graph_edges SET verified=true WHERE source_id='by-test/statute' AND edge_type='based_on'")
        self.assertTrue(server.queries._expand_graph_candidates([seed], date(2025, 2, 1), 'de-by-test', None, 10))
        build_edges(DB, True)
        with psycopg.connect(DB) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM graph_edges WHERE edge_type='based_on' AND extraction_method='regex'").fetchone()[0], 0)
        result = server.applicable_law('Parkraum', 'de-by-test', '2025-02-01')['results']
        self.assertEqual(result[0]['enabling_references'][0]['target_id'], 'by/baybo/art-6')

    def test_z_rebuild_removes_obsolete_chunks_atomically(self):
        with psycopg.connect(DB) as conn:
            conn.execute(
                "INSERT INTO passage_embeddings VALUES ('c1','old-model',%s::vector,now())",
                ("[" + ",".join(["0"] * 1024) + "]",),
            )
        with (
            patch("store.embed_provisions.encode_texts", side_effect=[[[0.0] * 1024], RuntimeError("failure")]),
            self.assertRaisesRegex(RuntimeError, "failure"),
        ):
            embed_missing(DB, True, 1)
        with psycopg.connect(DB) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM provision_chunks WHERE chunk_id='c1'").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT count(*) FROM passage_embeddings WHERE passage_id='c1'").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT count(*) FROM passage_embeddings WHERE model_id='BAAI/bge-m3'").fetchone()[0], 0)
        with patch("store.embed_provisions.encode_texts", side_effect=lambda texts, batch_size: [[0.0] * 1024 for _ in texts]):
            embed_missing(DB, True, 2)
        with psycopg.connect(DB) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM provision_chunks WHERE chunk_id='c1'").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT count(*) FROM passage_embeddings WHERE passage_id='c1'").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT count(*) FROM provision_chunks").fetchone()[0], conn.execute("SELECT count(*) FROM passage_embeddings").fetchone()[0])
