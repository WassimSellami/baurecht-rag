# BaurechtRAG

A time-aware legal knowledge graph for Bavarian building law, with agentic RAG and a read-only MCP server. 

> **Not affiliated with kibaudi.** **Not legal advice.** Answers are AI-generated and are no substitute for a professional legal opinion. This is a developer tool, not an official or complete source of law.

## Scope (v1)

- Bayerische Bauordnung (BayBO) "in force from":
  - 1 Jan 2025 — *reconstructed from amending laws, not yet verified*
  - 1 Aug 2025 — *reconstructed from amending laws, not yet verified*
  - 1 Oct 2025
  - 1 Jan 2026
  - 1 Apr 2026
  - *BayBO changes quickly. The ministry page I fetched is cached from 29 Sep 2025 but already shows 2026 content, so re-check it before each release.*
- Federal Baunutzungsverordnung (BauNVO)
- Three Passau statutes: Stellplatzsatzung, Werbeanlagensatzung, Stadtbildsatzung
- A knowledge graph linking provisions by `refers_to`, `amended_by`, `supersedes`, `based_on`, `applies_in` and `about`
- Seven read-only MCP tools, including `check_citation` for stale-citation detection
- An agentic RAG pipeline (LangGraph) that answers only from retrieved passages, verifies every citation and abstains when the law does not decide a question
- *Dates as listed by the Bavarian building ministry, checked 17 Dec 2026.*

## Local PostgreSQL store

Start the PostgreSQL 16 + pgvector database with `docker compose up -d`. On a new
database volume, Compose initializes the schema and jurisdiction/law seed data from
`store/`; run the store tests with `python -m pytest tests/test_store_schema.py`.
The default credentials in Compose are for local development only.

The Compose image is PostgreSQL 16. If the existing `pgdata` volume was created by
the previous PostgreSQL 17 configuration, back it up and migrate it with
`pg_dump`/`pg_restore` before starting PostgreSQL 16. Do not remove the volume to
resolve a version mismatch; it may contain local law data.

## Sources and licences

See [docs/sources.md](docs/sources.md). The licence notes there are a reading of the sites' terms and of § 5 UrhG, not legal advice.

## Licence

The code in this repository is licensed under the MIT licence (see [LICENSE](LICENSE)). Law texts are not part of this repository.
