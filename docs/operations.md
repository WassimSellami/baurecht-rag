# Operations guide

> The local Compose configuration references `docker/initdb/001_create_extension.sql`, which is not tracked in the repository. Follow the [README quick start](../README.md#getting-started) for a fresh database until this is fixed.

A time-aware Bavarian building-law corpus with a read-only MCP interface.

> **Not affiliated with kibaudi.** **Not legal advice.** Search results are not a substitute for a professional legal opinion. This is a developer tool, not an official or complete source of law.

## Corpus and implemented features

- The local corpus loader supports BayBO, BauNVO, and three Passau statutes:
  Stellplatzsatzung, Werbeanlagensatzung, and Stadtbildsatzung.
- PostgreSQL stores dated provision versions and graph edges. The graph builder
  extracts `refers_to` and `based_on` edges and derives `supersedes` edges.
- The repository provides a read-only HTTP MCP server. The optional
  `agent/` package provides a separate local question-answering CLI.
- This is a developer retrieval aid, not legal advice or an official or
  complete source of law.

## Local PostgreSQL store

Start the PostgreSQL 16 database with `docker compose up -d`. On a new
database volume, Compose initializes the schema and jurisdiction/law seed data
from `store/`. The default credentials in Compose are for local development only.

Retrieval ranks legal paragraphs and numbered items independently, falling back
to the whole provision when it has no identifiable subdivisions. BM25 searches
all materialized passages; local BGE-M3 searches the passages with vectors. The
two lists are fused with reciprocal rank fusion, expanded through relevant
`refers_to` and `based_on` graph edges, then relevance-reranked. Exact
citation-only searches use direct provision lookup; a citation inside a broader
question does not receive a ranking override. MCP clients can retrieve the matching passage and request its full parent provision.
Comparison questions retrieve each side independently before merging results,
with provision-title matches prioritized over incidental mentions in body text.
For earlier-application questions, the selected effective date stays separate
from the event period in the question. Date-valid incoming references retrieve
transitional candidates, but only passages that explicitly cite the provision
named in the question receive the transition-priority boost.

The repository keeps only the SQL files used to initialize a fresh database:
the vector extension, `store/schema.sql`, and jurisdiction/law seed data.
Compose runs them only when PostgreSQL initializes an empty volume. Existing
volumes are not changed automatically, and this repository does not ship
upgrade migrations for them; do not delete a volume to pick up schema changes.

After the tables exist, materialize passage chunks and embed any missing
passages with the existing BGE-M3 model:

```powershell
python -m pip install -e ".[embeddings]"
python -m store.embed_provisions --dry-run
python -m store.embed_provisions --apply
```

The first apply downloads BGE-M3 if it is not already cached. Applying after a
passage-splitting change updates passage rows and regenerates vectors for changed
passage text; it does not delete law versions. Re-run it after updating the
paragraph splitter so lettered paragraphs are indexed separately. If graph edges
are not already populated, preview and then add them with:

```powershell
python -m graph.build_graph --dry-run
python -m graph.build_graph --apply
```

Inspect stored law coverage with `python -m store.coverage`. The report lists
validity ranges, sources, date-verification flags and missing publication dates;
the flags are not a substitute for checking the original sources.
In particular, older municipal imports marked a date verified when a publication
date existed; that does not establish the commencement date. Review those records
against the authoritative enactments before relying on date validity.

After updating local source files, run `python -m ingest.update --dry-run` to
preview loading, graph references and embeddings. After reviewing the output and
backing up the database, use `python -m ingest.update --apply`. The steps are
separate transactions: a failed run may have partially completed and can be
retried. It does not fetch sources or automatically verify dates. Conflicting
stored version IDs stop the loader for manual review. Apply requires every
local source URL to be registered with permission to acquire, retain and display
it. Existing manually collected sources with unknown rights are blocked until
their rights and source URLs are reviewed and registered.

## Source registry

Cached single-provision PDFs can be inspected with `python -m ingest.ocr PDF
--target LAW_ID --source-url URL`. The URL must be registered with acquisition,
retention and display rights. Textless pages require local `pdftoppm` and
Tesseract with German (`deu`) language data. The JSON report identifies the
original by hash and marks each OCR page for review. Review every OCR page
against the original, including dates, numbering and amounts; correct its `text`
and add `"reviewed": true` only when it is legible. Save the report as UTF-8.
Apply with the same arguments plus `--apply --review REPORT --article-number N
--valid-from YYYY-MM-DD`. The date must be established separately from source
evidence; the import records it as unverified. The command archives the PDF and
indexes within the database transaction. An unreadable page must remain
unreviewed and blocks publication. This path accepts one provision per PDF.

`python -m ingest.registry --dry-run` lists the 15 federal, 13 Bavarian and 11
Passau coverage targets, their collection boundaries and configured sources.
An unconfigured target is a known inventory gap, not a finding that its law is
unavailable. The registry includes federal sources and Bavarian source candidates;
the Bavarian candidates have unknown rights and are not yet importable. No new
target or source is enrolled from a citation. Source entries in
`ingest/sources.json` are deliberate operator configuration. Record a verifiable
rights basis and separate decisions for acquisition, retention, public display and
external processing. Unknown or denied permissions do not authorize an action.

`python -m ingest.registry --dry-run --check` checks the registered URLs against
the latest source observations without changing the database or archive.
`python -m ingest.registry --apply --check` records permitted originals and source
observations, without publishing any provision text. Both commands require a
database with `store/provenance.sql` applied. They report new, changed, unchanged,
unavailable or rights-blocked sources independently; redirects and unrelated
citations are not followed. Originals are shared by content hash, but each source
URL retains its own provenance. The monitor reports changes for review; it does
not establish commencement dates or publish updates automatically.

`python -m ingest.bavarian --dry-run` reports the Bavarian source candidates and
their rights gaps. An operator may inspect an approved local HTML original with
`--target by/feuv --source-url URL --html PATH --registry PATH`. A narrow
evidence-backed import also accepts `--promulgation-url URL --promulgation-html
PATH`. Both URLs must be registered for the target with acquisition, retention and
display rights. The operator must verify that the local files came from those URLs.
This controlled path accepts only simple HTML with no extra source text and with
content containers limited to provisions. Provision text containing timing terms
also requires review. The two HTML documents must identify the same instrument and contain
identical provision wording and titles; the promulgation must state an unambiguous
date on which the whole instrument takes effect, matching the consolidation's date.
With `--apply`, both originals are archived and linked to the published versions;
indexing and database writes commit together. Unsupported structures, annexes,
end dates, and other commencement forms remain gaps requiring review. This
path does not reconstruct amendments or replace overlapping existing versions.

`python -m ingest.passau --dry-run` reports source and rights gaps for all 11
registered Passau families. For one of the three named statutes, preview an
approved local consolidation against its matching Amtsblatt source:

```powershell
python -m ingest.passau --dry-run --target by-passau/stpls --source-url URL --html PATH --promulgation-url URL --promulgation-html PATH --registry ingest/sources.json
python -m ingest.passau --apply --target by-passau/stpls --source-url URL --html PATH --promulgation-url URL --promulgation-html PATH --registry ingest/sources.json
```

Both sources need registered acquisition, retention and display rights. This
initial path accepts simple provision-only HTML whose complete wording matches
the official notice, including one unambiguous commencement date. It links both
source documents to each published provision and assigns the law to Passau.
Catalogue listings, unknown rights, amendments, annexes and unsupported document
families remain review gaps; no Passau sources currently have approved rights in
the default registry.

Plan collection discovery can preview ArcGIS layer identities and linked source
URLs without publishing them:

```powershell
python -m ingest.plans --dry-run --discover-url https://stadtplan.passau.de/arcgisserver/rest/services/BEBAUUNGSPLAENE/MapServer/34 --plan-type bebauungsplan --output discovered-plans.json
```

The output is a plan catalog candidate. Review discovered links and register
each document's rights before applying it with `--catalog`. Applying a catalog
archives permitted originals; required PDF annexes need a declared page count
that matches the downloaded file.

To acquire the current BauNVO XML, use the separate `--baunvo` workflow. Supply
the start date you have reviewed against the relevant enactment; the consolidated
XML alone does not establish a commencement date, so imported dates remain marked
unverified. Preview makes no database or archive changes:

```powershell
python -m ingest.update --dry-run --baunvo --valid-from YYYY-MM-DD
python -m ingest.update --apply --baunvo --valid-from YYYY-MM-DD
```

Apply downloads the source ZIP, archives its original bytes by SHA-256 under
`data/originals`, records its URL and retrieval time, loads sections, builds
references and embeds passages using BGE-M3. Install `.[embeddings]` first.
Point `--archive-dir` at persistent storage if needed, and back it up alongside
PostgreSQL. A local permitted XML may be supplied with both `--xml` and
`--source-url`; that exact URL must be approved in the registry. The operator
must verify the original's provenance and reuse rights.
The provider's consolidated XML is not the official promulgation. Sections
without source text are reported and skipped. A changed provision conflicting
with an existing version is rejected for review; this command does not infer
amendment dates or close historical versions. Loading, graph building and
embedding are separate transactions, so retry an interrupted run before relying
on its results. Do not run it against a live reader expecting atomic publication.

On an existing database created before this change, an administrator must apply
`store/provenance.sql` and grant the ingestion writer SELECT, INSERT, UPDATE and
DELETE on `document_versions`, `provision_document_evidence`,
`federal_document_notices` and `source_observations`, plus USAGE and SELECT on the observation identity sequence;
grant the reader SELECT on the tables. New local Compose volumes and the explicit initialization
command install these tables. For example, with an administrator connection:

```powershell
psql "$env:DATABASE_URL" -v ON_ERROR_STOP=1 -f store/provenance.sql
```

Then grant privileges using the actual role names for your installation, for example:

```sql
GRANT SELECT ON document_versions, provision_document_evidence, federal_document_notices, source_observations TO corpus_reader;
GRANT SELECT, INSERT, UPDATE, DELETE ON document_versions, provision_document_evidence, federal_document_notices, source_observations TO corpus_writer;
GRANT USAGE, SELECT ON SEQUENCE source_observations_id_seq TO corpus_writer;
```

## Federal source inventory

`python -m ingest.federal --dry-run --check-notices` checks the 15 selected
federal XML consolidations and reports source outcomes, available section counts,
unindexed annexes and other gaps. It matches consolidation citations to the
Gesetze im Internet gazette notice feed when available. That feed covers a limited
recent period; absence of a match does not establish that no amendment exists.
Add `--check-changes` to compare downloaded bytes with source observations in
PostgreSQL. Only explicitly registered sources are fetched. Review the report
before import.

For a selected target, an operator can import the safely parsed sections after
independently reviewing their start date:

```powershell
python -m ingest.federal --apply --target de/bgb --valid-from YYYY-MM-DD
```

Dates remain marked unverified: the consolidation and RSS publication date do
not establish commencement. Annexes, tables, graphics, unnumbered text and other
unsupported structures are reported as gaps and are not indexed. Original ZIP
files, including their attachments, are archived. This is not a completeness or
historical coverage claim. The BGB is large and local BGE-M3 indexing may take
substantial time and memory.

For a changed consolidation, supply a registered notice feed with `--notice-url`.
The feed must identify the same gazette issue cited by the consolidation; a
notice alone cannot supply new wording. An operator must independently verify
the date supplied via `--valid-from` against the enactment. An unverified open
predecessor can then be closed and its successor inserted in one database
transaction; verified predecessors and conflicting dates stop for review. The
provenance migration above also updates the database trigger to allow that
limited closure. The federal importer commits provision changes, references and
embeddings together; a failed indexing step rolls back database changes. An
archived original can remain on disk after a failed run and can be reused.

## Production deployment with Coolify

`compose.prod.yml` builds the production app from `Dockerfile` and runs it
alongside PostgreSQL 16 with pgvector. The app listens on port `8000` in its
container and binds only to VM loopback port `8002` for a host-level reverse
proxy such as Caddy; do not bind the app to a public interface or publish the
database port. Do not configure the public proxy route until the first-boot
steps below are complete. Then configure HTTPS for the chosen hostname and
proxy to `127.0.0.1:8002` (or to container port `8000` when using a
container-aware proxy). `GET /readyz` is the readiness
endpoint. It stays unavailable until BGE-M3 is warmed and the restored
database has dated versions, passages and embeddings. The Compose `pg_isready` check only confirms that
PostgreSQL accepts connections; the app's `30m` health-check `start_period` is
only a startup grace period, not a readiness guarantee.

Set these as Coolify runtime secrets/environment values, not in source control:

- `DB_PASSWORD`: a strong database password. The app receives the host, port,
  database, user, and password as separate `PG*` settings; URI escaping is not
  required. Existing local `DATABASE_URL` configuration remains supported.
- For a separately provisioned read-only application login and database, set
  `APP_DB_USER`, `APP_DB_PASSWORD` and `APP_DB_NAME`. If omitted, the previous
  database connection is retained. Provision grants and configure and test
  backups for the selected database before switching traffic.
The public MCP service has no authentication. Anyone who can reach it can call
its read-only tools. It limits POST requests to 120 per minute across the service,
caps request bodies at 64 KiB, and bounds search and tool inputs. It does not
call a language model; clients generate their own answers.

The persistent volumes are `baurechtrag-prod-pgdata` (database) and
`baurechtrag-prod-bge-cache` (BGE-M3/Hugging Face model cache). The production
database is deliberately not initialized with a demo corpus. Before opening
the public route, make a full logical backup of the populated Docker Desktop
database (including provision versions/validity dates, passage chunks,
embeddings, and graph edges), transfer that backup securely to the VM, and
restore it into the new PostgreSQL database. With the local Compose database
published on `127.0.0.1:5432`, create a custom-format backup from a machine with
a compatible `pg_dump` client (it prompts for the local database password):

```powershell
pg_dump --host=127.0.0.1 --port=5432 --username=baurecht --format=custom `
  --file=baurecht.dump --dbname=baurecht
```

Transfer `baurecht.dump` securely to the Linux VM, then restore it into the
empty production database with:

```sh
docker compose -f compose.prod.yml exec -T db pg_restore \
  --no-owner --no-acl --exit-on-error -U baurecht -d baurecht < baurecht.dump
```

First-boot order (the `db` service's `pg_isready` check is only a connection
check, not evidence that the dump has been restored):

1. Configure the Coolify runtime variables above. Start only the `db` service
   from this Compose project:

   ```sh
   docker compose -f compose.prod.yml up -d db
   ```
2. Transfer and restore the populated custom-format dump using the command
   above. Do not start public traffic while restoring.
3. Start the `app` service:

   ```sh
   docker compose -f compose.prod.yml up -d app
   ```

   The app loads and warms BGE-M3, then `/readyz` checks that versions, passages
   and embeddings are present. Keep
   the Coolify domain unset. After `/readyz` returns `200` and the public-passage
   review below is complete, enable MCP if needed and verify the intended client
   before configuring the public domain. If Coolify starts both services together,
   leave external routing disabled until those conditions are met.

This describes the handoff only; no transfer or restore is performed by this
project. Do not copy PostgreSQL's data directory between major versions. Check
the source/target PostgreSQL compatibility before restoring. The local Compose
password must not be reused for production. The root `.dockerignore` excludes
`.env` files, common database dump/archive formats, `data/`, `.git`, and Python
virtual environments from the `COPY . .` build context.

The app exposes read-only tools over Streamable HTTP at `/mcp/`, including
search, provision lookup, version history and diffs, direct reference resolution,
applicable-law lookup, and date-validity checking. `check_citation` does not
assess whether a claim is supported by a provision. Compatibility is not claimed
for every chat application. The local `stdio` MCP command remains available.

Before launch, also review whether the source passages and full parent
provisions are permitted to be displayed publicly. Neither the database restore
nor that content review has been done here.

ARM64 note: neither image's published ARM64 manifest nor the ARM64
availability/performance of the `sentence-transformers`/PyTorch dependency
stack and BGE-M3 inference have been verified by inspection. Not pinning a
platform in Compose does not itself guarantee ARM64 support. Confirm these on
the target Oracle Cloud ARM64 VM before deployment.

## Local question-answering CLI

The optional LangGraph CLI uses the existing local hybrid retrieval function
and supports Gemini (default) or Groq's official Python SDK. It makes at most
one model request, checks every quote against its retrieved passage, and
confirms the passage version is valid on the explicitly supplied effective
date. It abstains when the evidence is missing or inconclusive. This is not
legal advice.

Set `LLM_PROVIDER=gemini` or `LLM_PROVIDER=groq` in `.env`. For Groq, set
`GROQ_API_KEY`; `GROQ_MODEL` defaults to `openai/gpt-oss-120b`.

From the repository root in PowerShell, create `.env` only if it does not
already exist, then set `GEMINI_API_KEY` and choose a `GEMINI_MODEL` available
on your Google AI Studio free tier:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
python -m pip install -e ".[agent]"
baurecht-agent --question "Was ist der Unterschied zwischen WR und WA?" --place-id de-by-passau --as-of 2025-01-01
```

For comparison questions, the CLI can resolve short forms against dated
provision-title metadata and retrieve each missing defining provision.
Add `--debug-retrieval` to print the ranked passages sent to the selected
provider on stderr; stdout remains JSON.

The effective date is independent of any filing or event date in the question.
The local PostgreSQL database must be running and populated with passages.
Retrieval/search ranking is unchanged.

## Local read-only MCP server

The MCP server exposes `search_law(question, place_id, as_of, limit=5)` and
the additional read-only tools described above. Search calls the existing hybrid retrieval function directly, uses the
explicit `as_of` date independently of dates in the question, and requires the
local PostgreSQL database to be available. It uses the repository-root `.env`
for the existing `DATABASE_URL` configuration when present, without replacing
environment variables. No Gemini or Groq credentials are needed.

Install the MCP dependencies and the local package from the repository root:

```powershell
python -m pip install -e ".[mcp]"
```

An example VS Code MCP configuration (save as `.vscode/mcp.json`) launches
the server with Python from the repository. Use the absolute path to the Python
interpreter where you installed the project dependencies; this avoids Copilot
rewriting `python -m` as a `pipx` package install.

```json
{
  "servers": {
    "baurecht-rag": {
      "type": "stdio",
      "command": "C:\\path\\to\\python.exe",
      "args": ["-m", "mcp_server.server"],
      "cwd": "C:\\path\\to\\baurecht-rag"
    }
  }
}
```

Example `search_law` call:

```json
{
  "question": "Was ist der Unterschied zwischen WR und WA?",
  "place_id": "de-by-passau",
  "as_of": "2025-01-01"
}
```

The local Compose image is PostgreSQL 16. If its existing `pgdata` volume was
created by the previous PostgreSQL 17 configuration, back it up and migrate it
with `pg_dump`/`pg_restore` before starting PostgreSQL 16. Do not remove the
volume to resolve a version mismatch; it may contain local law data. The
production Compose file uses its own separately named persistent volume.

## Sources and licences

See [sources.md](sources.md). The licence notes there are a reading of the sites' terms and of § 5 UrhG, not legal advice.

## Licence

The code in this repository is licensed under the MIT licence (see [LICENSE](../LICENSE)). Law texts are not part of this repository.
