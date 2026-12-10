BEGIN;

CREATE TABLE IF NOT EXISTS contracts (
    id                 BIGSERIAL PRIMARY KEY,
    supplier_id        BIGINT       NOT NULL REFERENCES suppliers(id),
    contract_no        VARCHAR(100) NOT NULL,
    doc_type           VARCHAR(20)  NOT NULL CHECK (doc_type IN ('CONTRACT', 'AMENDMENT')),
    parent_contract_id BIGINT       REFERENCES contracts(id),
    effective_from     DATE         NOT NULL,
    effective_to       DATE,
    file_path          TEXT         NOT NULL,
    file_sha256        CHAR(64)     NOT NULL,
    file_type          VARCHAR(10)  NOT NULL CHECK (file_type IN ('PDF', 'DOCX')),
    page_count         INTEGER,
    ingest_status      VARCHAR(20)  NOT NULL DEFAULT 'PENDING'
                       CHECK (ingest_status IN ('PENDING', 'PROCESSING', 'READY', 'FAILED')),
    ingest_error       TEXT,
    ingest_ms          INTEGER,
    chunk_count        INTEGER,
    structure_mode     VARCHAR(20)
                       CHECK (structure_mode IS NULL OR structure_mode IN ('CLAUSE', 'ARTICLE', 'PARAGRAPH')),
    ingest_warnings    JSONB        NOT NULL DEFAULT '[]'::jsonb,
    uploaded_by        BIGINT       REFERENCES users(id),
    created_at         TIMESTAMPTZ  NOT NULL DEFAULT now(),
    archived_at        TIMESTAMPTZ,
    CHECK (effective_to IS NULL OR effective_to >= effective_from),
    CHECK (
        (doc_type = 'CONTRACT' AND parent_contract_id IS NULL)
        OR (doc_type = 'AMENDMENT' AND parent_contract_id IS NOT NULL)
    )
);

-- Ràng buộc duy nhất chỉ trên hợp đồng chưa xóa mềm để cho phép tải lại file sau khi xóa mềm (R3.4)
CREATE UNIQUE INDEX IF NOT EXISTS uq_contracts_contract_no_active
    ON contracts (contract_no) WHERE archived_at IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_contracts_file_sha256_active
    ON contracts (file_sha256) WHERE archived_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_contracts_supplier_active
    ON contracts (supplier_id, effective_from, effective_to) WHERE archived_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_contracts_parent
    ON contracts (parent_contract_id) WHERE parent_contract_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS contract_chunks (
    id          BIGSERIAL PRIMARY KEY,
    contract_id BIGINT      NOT NULL REFERENCES contracts(id) ON DELETE CASCADE,
    clause_ref  TEXT        NOT NULL,
    article_no  INTEGER,
    clause_no   TEXT,
    heading     TEXT        NOT NULL DEFAULT '',
    page_start  INTEGER,
    page_end    INTEGER,
    text        TEXT        NOT NULL,
    embed_text  TEXT        NOT NULL,
    embedding   vector(1024),
    tsv         tsvector,
    ord         INTEGER     NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_contract_chunks_embedding_hnsw
    ON contract_chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS idx_contract_chunks_tsv_gin
    ON contract_chunks USING gin (tsv);
CREATE INDEX IF NOT EXISTS idx_contract_chunks_contract_ord
    ON contract_chunks (contract_id, ord);

CREATE TABLE IF NOT EXISTS contract_amendment_targets (
    id                    BIGSERIAL PRIMARY KEY,
    amendment_contract_id BIGINT      NOT NULL REFERENCES contracts(id) ON DELETE CASCADE,
    amendment_chunk_id    BIGINT      NOT NULL REFERENCES contract_chunks(id) ON DELETE CASCADE,
    target_contract_id    BIGINT      NOT NULL REFERENCES contracts(id) ON DELETE CASCADE,
    target_clause_no      TEXT        NOT NULL,
    source                VARCHAR(10) NOT NULL DEFAULT 'AUTO' CHECK (source IN ('AUTO', 'MANUAL'))
);

CREATE INDEX IF NOT EXISTS idx_amendment_targets_target
    ON contract_amendment_targets (target_contract_id, target_clause_no);
CREATE INDEX IF NOT EXISTS idx_amendment_targets_amendment
    ON contract_amendment_targets (amendment_contract_id);

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_svc') THEN
        GRANT SELECT ON contracts, contract_chunks, contract_amendment_targets TO agent_svc;
    END IF;
END$$;

COMMIT;
