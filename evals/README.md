# Retrieval development checks

Use Python 3.12 with the production and dev extras. Run from the repository root.
The original review exporter depends on a retired UI. The SDK commands use the read-only MCP service.

```powershell
python -m evals.check_mcp
python -m evals.check_mcp --url "$env:MCP_URL" --run > baseline.json
python -m evals.check_mcp --run > current.json
python -m evals.compare_runs --baseline baseline.json --current current.json --markdown
python -m evals.explain_query --as-of 2026-04-02 --place de-by-passau --question "Ist eine Garage genehmigungsfrei?"
```

Set MCP_URL to an authorized Streamable HTTP endpoint including its MCP path. Omit --url to run the local stdio server. Discovery alone checks seven named tools and nonempty descriptions and schemas. The optional run sends six sequential search requests with a limit of five. Stdio and diagnostics need a configured database and cached BGE-M3 for dense results. Set HF_HUB_OFFLINE=1 for offline runs. Review retrieval status for degraded results. Keep reports outside Git.

The draft-v1 development probes measure first target provision rank. Three permit questions share a target. The remaining probes cover direct citation, a parking annex and an attic conversion with uncertain commencement. The targets are engineering hypotheses. A matching provision does not establish correct paragraphs, numerical exceptions, temporal applicability or answer quality. Never use these cases as an independent test set.

Hit rates and reciprocal rank include errors and misses as zero. Latencies are seconds including transport, with nearest-rank p95. Compare like environments and separate cold starts. The comparison exits nonzero for a rank regression or a current error. The runner commit identifies local code. Record remote Git revision, corpus fingerprint, model revision and deployment configuration separately before attribution. The server version identifies the SDK service and may differ from the application revision.

The local explain command outputs JSON with candidate IDs and scores. Exact lookups bypass fusion. Diagnostics remain outside the public interface.

For an isolated database, `python -m evals.corpus_integrity` compares `DATABASE_URL` with `OLD_DATABASE_URL`. `python -m evals.compare_retrievers --output report.json` runs the 30 development questions in `datasets/v2-draft.json` and writes JSON and Markdown; six held-out questions are excluded. Labels map to one provision each and are draft source mappings, not independently adjudicated complete legal evidence. Passage ranks are retained when scoring; repeated passages from a provision receive credit only once. Failures count as zero. The timing is the sum of shared measured retrieval components, not independent end-to-end MCP latency. Hybrid graph-only appends graph results after direct results, so it cannot change the top ten when at least ten direct passages exist; graph plus reranking tests the graph contribution through the current heuristic. The runner does not implement every special-case behavior of the public hybrid pipeline. Treat results as controlled component comparisons, not production quality or legal correctness claims.
