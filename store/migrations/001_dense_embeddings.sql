CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS provision_embeddings (
    version_id TEXT NOT NULL REFERENCES provision_versions(version_id),
    model_id   TEXT NOT NULL,
    embedding  vector(1024) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (version_id, model_id)
);

CREATE INDEX IF NOT EXISTS idx_provision_embeddings_hnsw
    ON provision_embeddings USING hnsw (embedding vector_cosine_ops);
