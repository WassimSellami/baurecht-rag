-- Apply once as the database owner on databases created before this file existed.
CREATE TABLE IF NOT EXISTS document_versions (
    id TEXT PRIMARY KEY,
    content_hash TEXT NOT NULL,
    source_url TEXT NOT NULL,
    retrieved_at TIMESTAMPTZ NOT NULL,
    extraction_method TEXT NOT NULL,
    archive_path TEXT NOT NULL,
    UNIQUE (content_hash, source_url, extraction_method)
);

CREATE TABLE IF NOT EXISTS provision_document_evidence (
    provision_version_id TEXT NOT NULL REFERENCES provision_versions(version_id),
    document_version_id TEXT NOT NULL REFERENCES document_versions(id),
    PRIMARY KEY (provision_version_id, document_version_id)
);
