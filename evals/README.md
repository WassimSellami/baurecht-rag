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
