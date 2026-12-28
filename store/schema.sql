CREATE EXTENSION IF NOT EXISTS btree_gist;
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE places (
    id               TEXT PRIMARY KEY,
    name             TEXT NOT NULL,
    level            TEXT NOT NULL CHECK (level IN ('eu', 'federal', 'state', 'municipal')),
    municipality_key TEXT,
    parent_id        TEXT REFERENCES places(id)
);

CREATE TABLE laws (
    id       TEXT PRIMARY KEY,
    short_name TEXT NOT NULL,
    title    TEXT NOT NULL,
    level    TEXT NOT NULL CHECK (level IN ('eu', 'federal', 'state', 'municipal')),
    issuer   TEXT NOT NULL,
    place_id TEXT NOT NULL REFERENCES places(id)
);

CREATE TABLE municipal_plans (
    plan_id TEXT PRIMARY KEY,
    plan_type TEXT NOT NULL CHECK (plan_type IN ('bebauungsplan', 'flaechennutzungsplan')),
    title TEXT NOT NULL,
    source_url TEXT NOT NULL,
    original_map_url TEXT,
    map_status TEXT NOT NULL CHECK (map_status IN ('available', 'missing', 'rights_unknown', 'rights_denied')),
    discovered_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE municipal_plan_documents (
    plan_id TEXT NOT NULL REFERENCES municipal_plans(plan_id),
    document_id TEXT NOT NULL,
    document_type TEXT NOT NULL CHECK (document_type IN ('text', 'map', 'amendment', 'annex')),
    source_url TEXT NOT NULL,
    required BOOLEAN NOT NULL DEFAULT FALSE,
    rights_status TEXT NOT NULL CHECK (rights_status IN ('permitted', 'unknown', 'denied')),
    PRIMARY KEY (plan_id, document_id)
);

CREATE TABLE provisions (
    id             TEXT PRIMARY KEY,
    law_id         TEXT NOT NULL REFERENCES laws(id),
    article_number TEXT NOT NULL,
    part_path      TEXT,
    title          TEXT,
    plan_id        TEXT REFERENCES municipal_plans(plan_id),
    geographically_restricted BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE UNIQUE INDEX idx_provisions_law_article
    ON provisions (law_id, article_number) WHERE plan_id IS NULL;
CREATE UNIQUE INDEX idx_provisions_plan_article
    ON provisions (plan_id, article_number) WHERE plan_id IS NOT NULL;

CREATE TABLE provision_versions (
    version_id              TEXT PRIMARY KEY,
    provision_id            TEXT NOT NULL REFERENCES provisions(id),
    text                    TEXT NOT NULL,
    valid_from              DATE NOT NULL,
    valid_to                DATE,
    source_published_on     DATE,
    effective_date_verified BOOLEAN NOT NULL DEFAULT FALSE,
    content_hash            TEXT NOT NULL,
    source_url              TEXT NOT NULL,
    supersedes_version_id   TEXT REFERENCES provision_versions(version_id),
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),

    CHECK (valid_to IS NULL OR valid_to >= valid_from),
    EXCLUDE USING gist (
        provision_id WITH =,
        daterange(valid_from, COALESCE(valid_to, 'infinity'::date), '[]') WITH &&
    )
);

-- Historical source placeholders are provenance records, not legal provisions.
CREATE TABLE historical_provision_markers (
    source_version TEXT NOT NULL,
    article_number TEXT NOT NULL,
    marker_text TEXT NOT NULL,
    source_url TEXT NOT NULL,
    PRIMARY KEY (source_version, article_number)
);

CREATE INDEX idx_pv_provision_dates ON provision_versions (provision_id, valid_from, valid_to);
CREATE INDEX idx_pv_content_hash ON provision_versions (content_hash);

CREATE TABLE provision_chunks (
    chunk_id          TEXT PRIMARY KEY,
    version_id        TEXT NOT NULL REFERENCES provision_versions(version_id),
    ordinal           INTEGER NOT NULL,
    parent_provision_id TEXT NOT NULL REFERENCES provisions(id),
    citation          TEXT NOT NULL,
    chunk_type        TEXT NOT NULL CHECK (chunk_type IN ('provision', 'paragraph', 'item')),
    chunk_label       TEXT,
    text              TEXT NOT NULL,
    UNIQUE (version_id, ordinal)
);

CREATE INDEX idx_provision_chunks_version ON provision_chunks (version_id, ordinal);

CREATE TABLE passage_embeddings (
    passage_id TEXT NOT NULL REFERENCES provision_chunks(chunk_id),
    model_id   TEXT NOT NULL,
    embedding  vector(1024) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (passage_id, model_id)
);

CREATE INDEX idx_passage_embeddings_hnsw
    ON passage_embeddings USING hnsw (embedding vector_cosine_ops);

CREATE FUNCTION reject_provision_version_mutation()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'provision_versions is append-only'
        USING ERRCODE = '55000';
END;
$$;

CREATE TRIGGER provision_versions_append_only
BEFORE UPDATE OR DELETE ON provision_versions
FOR EACH ROW EXECUTE FUNCTION reject_provision_version_mutation();

CREATE TABLE graph_edges (
    id                BIGSERIAL PRIMARY KEY,
    source_id         TEXT NOT NULL,          -- e.g. 'by/baybo/art-57/2026-04-01' or 'by-passau/stpls'
    edge_type         TEXT NOT NULL,          -- 'refers_to' | 'based_on' | 'about'
    target_id         TEXT NOT NULL,          -- e.g. 'by/baybo/art-6' or 'by/baybo/art-81'
    raw_citation      TEXT,                   -- exact matched snippet, e.g. 'Art. 79 Abs. 1 Ziffer 8 BayBO'
    extraction_method TEXT NOT NULL,          -- 'regex' | 'llm' | 'manual'
    verified          BOOLEAN DEFAULT FALSE,
    UNIQUE (source_id, edge_type, target_id, raw_citation)
);
