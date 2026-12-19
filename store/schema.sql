CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS btree_gist;

CREATE TABLE places (
    id               TEXT PRIMARY KEY,
    name             TEXT NOT NULL,
    level            TEXT NOT NULL CHECK (level IN ('eu', 'federal', 'state', 'municipal')),
    municipality_key TEXT,
    parent_id        TEXT REFERENCES places(id)
);

CREATE TABLE laws (
    id         TEXT PRIMARY KEY,
    short_name TEXT NOT NULL,
    title      TEXT NOT NULL,
    level      TEXT NOT NULL CHECK (level IN ('eu', 'federal', 'state', 'municipal')),
    issuer     TEXT NOT NULL,
    place_id   TEXT NOT NULL REFERENCES places(id)
);

CREATE TABLE amending_acts (
    id           TEXT PRIMARY KEY,
    title        TEXT NOT NULL,
    gazette_ref  TEXT NOT NULL,
    published_on DATE,
    effective_on DATE,
    source_url   TEXT
);

CREATE TABLE provisions (
    id             TEXT PRIMARY KEY,
    law_id         TEXT NOT NULL REFERENCES laws(id),
    article_number TEXT NOT NULL,
    part_path      TEXT,
    title          TEXT,
    UNIQUE (law_id, article_number)
);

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
    amending_act_id         TEXT REFERENCES amending_acts(id),
    supersedes_version_id   TEXT REFERENCES provision_versions(version_id),
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),

    CHECK (valid_to IS NULL OR valid_to >= valid_from),
    EXCLUDE USING gist (
        provision_id WITH =,
        daterange(valid_from, COALESCE(valid_to, 'infinity'::date), '[]') WITH &&
    )
);

CREATE INDEX idx_pv_provision_dates ON provision_versions (provision_id, valid_from, valid_to);
CREATE INDEX idx_pv_content_hash    ON provision_versions (content_hash);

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

CREATE TABLE provision_references (
    id                  BIGSERIAL PRIMARY KEY,
    source_version_id   TEXT NOT NULL REFERENCES provision_versions(version_id) ON DELETE CASCADE,
    target_provision_id TEXT REFERENCES provisions(id),
    target_version_id   TEXT REFERENCES provision_versions(version_id),
    edge_type           TEXT NOT NULL CHECK (edge_type IN ('refers_to', 'based_on')),
    raw_citation        TEXT NOT NULL,
    extraction_method   TEXT NOT NULL CHECK (extraction_method IN ('regex', 'llm', 'manual')),
    is_broken           BOOLEAN NOT NULL DEFAULT FALSE,
    reviewed            BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE INDEX idx_ref_source ON provision_references (source_version_id);
CREATE INDEX idx_ref_target ON provision_references (target_provision_id);

CREATE TABLE topics (
    id       TEXT PRIMARY KEY,
    label    TEXT NOT NULL,
    synonyms TEXT[] NOT NULL DEFAULT '{}'
);

CREATE TABLE provision_topics (
    provision_id TEXT NOT NULL REFERENCES provisions(id) ON DELETE CASCADE,
    topic_id     TEXT NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
    reviewed     BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (provision_id, topic_id)
);

CREATE TABLE provision_chunks (
    chunk_id       TEXT PRIMARY KEY,
    version_id     TEXT NOT NULL REFERENCES provision_versions(version_id) ON DELETE CASCADE,
    chunk_index    INT NOT NULL,
    paragraph_path TEXT,
    chunk_text     TEXT NOT NULL,
    fts            TSVECTOR GENERATED ALWAYS AS (to_tsvector('german', chunk_text)) STORED,
    embedding      VECTOR(1024)
);

CREATE INDEX idx_chunks_version ON provision_chunks (version_id);
CREATE INDEX idx_chunks_fts     ON provision_chunks USING GIN (fts);
CREATE INDEX idx_chunks_vec     ON provision_chunks USING hnsw (embedding vector_cosine_ops);
