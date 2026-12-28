import os
import unittest
from unittest.mock import patch

from starlette.testclient import TestClient

from mcp_server import server
from mcp_server.http import app


class ToolTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(server.queries, "temporal_coverage_gaps", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_citation_mapping(self):
        self.assertEqual(server._provision_id("BayBO Art. 57"), "by/baybo/art-57")
        self.assertEqual(server._provision_id("by/baybo/art-57"), "by/baybo/art-57")
        with self.assertRaises(ValueError):
            server._provision_id("BayBO Art. 57 Abs. 1")

    def test_bavarian_instrument_citation_uses_section_number(self):
        with patch.object(server.queries, "get_norm_record", return_value=None) as lookup:
            server.get_norm("FeuV § 1", "2026-01-01")
        lookup.assert_called_once_with("by/feuv/sec-1", server._parse_effective_date("2026-01-01"))

    def test_citation_check_does_not_claim_semantic_support(self):
        with patch.object(
            server.queries,
            "check_citation",
            return_value={"claim_support_assessment": "not_assessed"},
        ) as check:
            result = server.check_citation("Test claim", "BayBO Art. 57", "2025-01-01")
        self.assertEqual(result["claim_support_assessment"], "not_assessed")
        self.assertEqual(check.call_args.args[1], "by/baybo/art-57")

    def test_limits_and_date_validation(self):
        with self.assertRaises(ValueError):
            server.search_law("question", "de", "2025-01-01", 11)
        with self.assertRaises(ValueError):
            server.get_norm("BayBO Art. 57", "2025-02-30")
        with self.assertRaises(ValueError):
            server.resolve_references("BayBO Art. 57", "2025-01-01", "other")
        with self.assertRaises(ValueError):
            server.search_law("question", "de", "2025-01-01", retrieval_mode="other")

    def test_plain_hybrid_is_default_and_legacy_mode_remains_available(self):
        details = {"results": [], "dense_status": "available", "notice": None}
        with patch.object(server, "search_law_hybrid_detailed", return_value=details) as search:
            result = server.search_law("question", "passau", "2026-04-02", retrieval_mode="hybrid")
            self.assertEqual(result["retrieval_mode"], "hybrid")
            self.assertFalse(search.call_args.kwargs["use_graph"])
            self.assertFalse(search.call_args.kwargs["use_reranker"])
            server.search_law("question", "passau", "2026-04-02")
            self.assertFalse(search.call_args.kwargs["use_graph"])
            self.assertFalse(search.call_args.kwargs["use_reranker"])
            server.search_law("question", "passau", "2026-04-02", retrieval_mode="default")
            self.assertNotIn("use_graph", search.call_args.kwargs)

    def test_place_names_and_invalid_place_errors(self):
        details = {"results": [], "dense_status": "available", "notice": None}
        with patch.object(server, "search_law_hybrid_detailed", return_value=details) as search:
            response = server.search_law("WR und WA", " Passau ", "2026-01-01")
            self.assertIn("does not establish", response["notice"])
            self.assertEqual(search.call_args.kwargs["place"], "de-by-passau")
        with patch.object(server.queries, "applicable_law", return_value=[]) as lookup:
            server.applicable_law("carport", "Stadt Passau", "2026-01-01")
            self.assertEqual(lookup.call_args.args[1], "de-by-passau")
        with patch.object(
            server, "search_law_hybrid_detailed", side_effect=ValueError("Unknown place: Munich")
        ):
            error = server.search_law("WR", "Munich", "2026-01-01")["error"]
            self.assertEqual(error["code"], "invalid_input")
            self.assertIn("Unknown place", error["message"])

    def test_missing_and_unverified_versions_are_explicit(self):
        with patch.object(server.queries, "get_norm_record", return_value=None):
            self.assertIn("No stored version", server.get_norm("BayBO Art. 57", "2025-01-01")["notice"])
        with patch.object(server.queries, "get_norm_record", return_value={"effective_date_verified": False}):
            self.assertIn("unverified", server.get_norm("BayBO Art. 57", "2025-01-01")["notice"])

    def test_tools_delegate_to_existing_queries(self):
        with patch.object(
            server.queries, "list_versions", return_value=[{"version_id": "v1", "effective_date_verified": False}]
        ) as versions:
            self.assertEqual(
                server.list_versions("BayBO Art. 57")["versions"][0]["version_id"], "v1"
            )
            versions.assert_called_once_with("by/baybo/art-57")
            self.assertIn("unverified", server.list_versions("BayBO Art. 57")["notice"])
        with patch.object(server.queries, "diff_versions", return_value=None):
            self.assertIsNone(
                server.diff_versions("BayBO Art. 57", "2025-01-01", "2026-01-01")["diff"]
            )
        with patch.object(server, "_resolve_references", return_value=[]) as resolve:
            self.assertEqual(
                server.resolve_references("BayBO Art. 57", "2025-01-01")["references"], []
            )
            self.assertEqual(resolve.call_args.args[0], "by/baybo/art-57")
        with patch.object(server.queries, "applicable_law", return_value=[]) as applicable:
            self.assertEqual(
                server.applicable_law("carport", "de-by-passau", "2025-01-01")["results"], []
            )
            self.assertEqual(applicable.call_args.args[1], "de-by-passau")

    def test_http_initialization_and_removed_ui(self):
        with (  # noqa: SIM117
            patch("mcp_server.http.encode_texts"),
            patch("mcp_server.http.corpus_ready", return_value=True),
        ):
            with TestClient(app, base_url="http://localhost") as client:
                self.assertEqual(client.get("/").status_code, 404)
                self.assertEqual(client.post("/api/search").status_code, 404)
                self.assertEqual(client.get("/readyz").status_code, 200)
                response = client.post(
                    "/mcp/",
                    headers={"accept": "application/json, text/event-stream"},
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {},
                            "clientInfo": {"name": "test", "version": "1"},
                        },
                    },
                )
                self.assertEqual(response.status_code, 200, response.text)
                self.assertIn("mcp-session-id", response.headers)
                session = response.headers["mcp-session-id"]
                headers = {
                    "accept": "application/json, text/event-stream",
                    "mcp-session-id": session,
                }
                response = client.post(
                    "/mcp/",
                    headers=headers,
                    json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                )
                self.assertEqual(response.status_code, 200, response.text)
                for name in (
                    "search_law",
                    "get_norm",
                    "list_versions",
                    "diff_versions",
                    "resolve_references",
                    "applicable_law",
                    "check_citation",
                ):
                    self.assertIn(name, response.text)
                with patch.object(server.queries, "get_norm_record", return_value=None):
                    response = client.post(
                        "/mcp/",
                        headers=headers,
                        json={
                            "jsonrpc": "2.0",
                            "id": 3,
                            "method": "tools/call",
                            "params": {
                                "name": "get_norm",
                                "arguments": {"citation": "BayBO Art. 57", "as_of": "2025-01-01"},
                            },
                        },
                    )
                self.assertEqual(response.status_code, 200, response.text)
                self.assertNotIn('"isError":true', response.text)
                if os.environ.get("BAURECHT_TEST_DATABASE_URL"):
                    with patch.dict(
                        os.environ, {"DATABASE_URL": os.environ["BAURECHT_TEST_DATABASE_URL"]}
                    ):
                        response = client.post(
                            "/mcp/",
                            headers=headers,
                            json={
                                "jsonrpc": "2.0",
                                "id": 4,
                                "method": "tools/call",
                                "params": {
                                    "name": "get_norm",
                                    "arguments": {
                                        "citation": "BayBO Art. 57",
                                        "as_of": "2025-02-01",
                                    },
                                },
                            },
                        )
                    self.assertIn("2025-01-01", response.text)
                    self.assertNotIn('"isError":true', response.text)
                self.assertEqual(client.post("/mcp/", content=b"x" * 65537).status_code, 413)


if __name__ == "__main__":
    unittest.main()
