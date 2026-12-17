# BaurechtRAG

A time-aware legal knowledge graph for Bavarian building law, with agentic RAG and a read-only MCP server. Personal learning and demo project by Wassim Sellami.

> **Not affiliated with kibaudi.** **Not legal advice.** Answers are AI-generated and are no substitute for a professional legal opinion. This is a developer tool, not an official or complete source of law.

## Scope (v1)

- Bayerische Bauordnung (BayBO) in five versions: 1 Jan 2025, 1 Aug 2025, 1 Oct 2025, 1 Jan 2026, 1 Apr 2026
- Federal Baunutzungsverordnung (BauNVO)
- Three Passau statutes: Stellplatzsatzung, Werbeanlagensatzung, Stadtbildsatzung
- A knowledge graph linking provisions by `refers_to`, `amended_by`, `supersedes`, `based_on`, `applies_in` and `about`
- Seven read-only MCP tools, including `check_citation` for stale-citation detection
- An agentic RAG pipeline (LangGraph) that answers only from retrieved passages, verifies every citation and abstains when the law does not decide a question

## Repository rule

Only fetchers, parsers, hashes, source URLs and version metadata are committed. **No law texts** are committed, especially not the consolidated texts from BAYERN.RECHT or the Passau collection. `data/raw/` and `data/parsed/` are ignored by git.

## Quick start

Requires Python 3.12+ and Docker.

```bash
docker compose up -d            # PostgreSQL 17 with pgvector
pip install -e ".[dev]"         # install the project
cp .env.example .env            # adjust if needed
```

## Layout

| Folder | Purpose |
|---|---|
| `ingest/` | Fetchers, parsers, version builder |
| `store/` | Schema, migrations, bitemporal queries |
| `graph/` | Node and edge builders, reference extractor and resolver |
| `mcp_server/` | Read-only MCP tools with typed inputs and outputs |
| `agent/` | LangGraph workflow, prompts, output schema |
| `evals/` | Hand-labelled question set, judge rubric, runners, results |
| `docs/` | Sources with licence notes, architecture, limitations |

## Sources and licences

See [docs/sources.md](docs/sources.md). The licence notes there are a reading of the sites' terms and of § 5 UrhG, not legal advice.

## Licence

The code in this repository is licensed under the MIT licence (see [LICENSE](LICENSE)). Law texts are not part of this repository.
