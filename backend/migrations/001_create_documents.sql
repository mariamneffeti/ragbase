-- Durable document registry and ingestion queue backing store.
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL UNIQUE,
    tenant_id TEXT NOT NULL,
    filename TEXT,
    title TEXT,
    content_hash TEXT,
    status TEXT NOT NULL
        CHECK (status IN ('pending', 'processing', 'ready', 'failed')),
    chunk_count INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    source_type TEXT NOT NULL DEFAULT 'upload',
    content_type TEXT,
    content BLOB,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_documents_tenant_created
    ON documents (tenant_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_documents_tenant_status
    ON documents (tenant_id, status);

CREATE INDEX IF NOT EXISTS idx_documents_status_updated
    ON documents (status, updated_at);
