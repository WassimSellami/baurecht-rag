# BaurechtRAG

A time-aware Bavarian building-law corpus with a local PostgreSQL retrieval UI.

> **Not affiliated with kibaudi.** **Not legal advice.** Search results are not a substitute for a professional legal opinion. This is a developer tool, not an official or complete source of law.

## Corpus and implemented features

- The local corpus loader supports BayBO, BauNVO, and three Passau statutes:
  Stellplatzsatzung, Werbeanlagensatzung, and Stadtbildsatzung.
- PostgreSQL stores dated provision versions and graph edges. The graph builder
  extracts `refers_to` and `based_on` edges and derives `supersedes` edges.
- The runnable retrieval interface is a loopback-only browser UI. The
  `agent/` package provides a local question-answering CLI, and `mcp_server/`
  provides a local, read-only stdio MCP tool for passage search.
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
question does not receive a ranking override. The UI shows the matching passage
and lets you open its full parent provision.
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

Run the local retrieval search box with `python -m search_ui.server`, then open
`http://127.0.0.1:8765`. It queries the local database and displays passages with
their law, version, validity dates and source. The UI binds to loopback only; do
not expose it on a network. Retrieved law text is rendered locally and is not
stored in the repository.
The UI returns five passages by default. An optional exact date and place ID can
be supplied; a place search includes its parent jurisdictions. The explicit UI
date takes precedence over a date in the question. Otherwise, full dates in
`YYYY-MM-DD`, `DD.MM.YYYY`, or written German form (for example, `1. Januar
2025`) are used as a fallback and removed from the ranked search text. A bare
year is not interpreted as an arbitrary day: the UI uses today's date, removes
the year from the search text, and displays a notice. The effective date is
always shown.

The UI reports partial embedding coverage and continues with keyword search for
unembedded passages. If BGE-M3 is unavailable, it shows a degraded-mode notice
and returns keyword/graph results. An empty relevant result is reported
separately from missing corpus coverage.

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
database has the required tables/extensions plus dated versions, passages,
embeddings, and graph edges. The Compose `pg_isready` check only confirms that
PostgreSQL accepts connections; the app's `30m` health-check `start_period` is
only a startup grace period, not a readiness guarantee.

Set these as Coolify runtime secrets/environment values, not in source control:

- `DB_PASSWORD`: a strong database password. The app receives the host, port,
  database, user, and password as separate `PG*` settings; URI escaping is not
  required. Existing local `DATABASE_URL` configuration remains supported.
- `GROQ_API_KEY` and `GEMINI_API_KEY`.
- `GEMINI_MODEL`, set to a model available to the Google account. `GROQ_MODEL`
  is optional and defaults to `openai/gpt-oss-120b`.
- `MCP_BEARER_TOKEN`: a randomly generated token of at least 32 characters.
- `MCP_HTTP_ENABLED`: leave `false` (the default) until authentication has been
  confirmed with the first intended MCP client. After restore/readiness, enable
  it only while the app remains private, then verify the first client before
  configuring the public domain. Invalid values prevent startup.

The public UI enforces a 16 KiB request-body cap, 2,000-character question
limit, two concurrent searches, and 12 requests per minute per peer IP. It
tries Groq first and uses Gemini only for a timeout, rate limit, or temporary
provider/connection failure. Both drafts go through the existing citation and
effective-date verifier. If provider generation is unavailable, the response
shows the retrieved passages; if retrieval has no evidence, it does not ask a
model to answer without evidence. Provider keys are used only by the server.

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

   The app loads and warms BGE-M3, then `/readyz` checks the schema/extensions
   and that versions, passages, embeddings, and graph edges are present. Keep
   the Coolify domain unset. After `/readyz` returns `200` and the public-passage
   review below is complete, enable MCP privately (if needed), confirm bearer
   authentication with the intended client, and only then configure the public
   domain. If Coolify starts both services together, leave external routing
   disabled until those conditions are met.

This describes the handoff only; no transfer or restore is performed by this
project. Do not copy PostgreSQL's data directory between major versions. Check
the source/target PostgreSQL compatibility before restoring. The local Compose
password must not be reused for production. The root `.dockerignore` excludes
`.env` files, common database dump/archive formats, `data/`, `.git`, and Python
virtual environments from the `COPY . .` build context.

With `MCP_HTTP_ENABLED=false`, `/mcp` is not mounted. When enabled, the same
app process exposes only the read-only
`search_law(question, place_id, as_of, limit=5)` tool using Streamable HTTP at
`/mcp`. Every MCP request must include `Authorization: Bearer
<MCP_BEARER_TOKEN>`; no anonymous access is enabled. MCP uses the existing
retrieval function and in-process BGE-M3 instance, returns passages/citations,
and does not invoke either LLM provider. Confirm that the intended MCP client
supports Streamable HTTP and bearer-token authentication while the app is
private; leave the flag false if authentication or compatibility cannot be
confirmed. Compatibility is not claimed for every chat application. The local
`stdio` MCP command remains unchanged.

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

The optional MCP server exposes only `search_law(question, place_id, as_of,
limit=5)`. It calls the existing hybrid retrieval function directly, uses the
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
      "cwd": "D:\\Academique\\Coding\\BaurechtRAG"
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

See [docs/sources.md](docs/sources.md). The licence notes there are a reading of the sites' terms and of § 5 UrhG, not legal advice.

## Licence

The code in this repository is licensed under the MIT licence (see [LICENSE](LICENSE)). Law texts are not part of this repository.
