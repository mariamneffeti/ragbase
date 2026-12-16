from __future__ import annotations

import asyncio
import io
import uuid
from unittest.mock import patch

import pytest

from app.main import app
from app.repositories.documents import DocumentRepository, DocumentStatus
from app.tasks.ingestion_worker import DocumentIngestionWorker
from app.tasks.reconciliation import (
    DocumentReconciliationService,
    ReconciliationError,
)

DOCUMENTS_URL = "/api/v1/documents"
RECONCILE_URL = "/api/v1/documents/reconcile"


class FakeVectorStore:
    def __init__(self, tenant_id: str = "tenant-1") -> None:
        self.tenant_id = tenant_id
        self.vectors: dict[str, dict] = {}
        self.fail_upserts = False

    async def upsert_document_chunks(
        self,
        document_id: str,
        chunks: list[str],
        metadata_template: dict | None = None,
    ) -> None:
        if self.fail_upserts:
            raise RuntimeError("forced vector upsert failure")
        for index, chunk in enumerate(chunks):
            self.vectors[f"{document_id}#{index}"] = {
                "metadata": {
                    **(metadata_template or {}),
                    "document_id": document_id,
                    "chunk_index": index,
                    "text": chunk,
                }
            }

    async def delete_by_document_id_async(self, document_id: str) -> None:
        self.delete_by_document_id(document_id)

    def delete_by_document_id(self, document_id: str) -> None:
        for vector_id in self.fetch_ids_by_document(document_id):
            self.vectors.pop(vector_id, None)

    def fetch_ids_by_document(self, document_id: str) -> list[str]:
        return [
            vector_id
            for vector_id in list(self.vectors)
            if vector_id.split("#", 1)[0] == document_id
        ]

    def delete_documents(self, vector_ids: list[str]) -> None:
        for vector_id in vector_ids:
            self.vectors.pop(vector_id, None)

    def embed_passages(self, chunks: list[str]) -> list[list[float]]:
        return [[0.1, 0.2, 0.3] for _ in chunks]

    def upsert_documents(self, vectors: list[dict], batch_size: int = 100) -> None:
        if self.fail_upserts:
            raise RuntimeError("forced vector upsert failure")
        for vector in vectors:
            self.vectors[vector["id"]] = {"metadata": vector["metadata"]}

    async def list_document_ids_paginated(self, page_size: int = 1000):
        document_ids = sorted(
            {vector_id.split("#", 1)[0] for vector_id in self.vectors}
        )
        if document_ids:
            yield document_ids

    async def get_metadata_async(self, vector_id: str):
        vector = self.vectors.get(vector_id)
        return vector.get("metadata") if vector else None


async def _upload_txt(client, content: bytes = b"alpha beta gamma delta"):
    return await client.post(
        f"{DOCUMENTS_URL}/upload",
        files={"file": ("notes.txt", io.BytesIO(content), "text/plain")},
    )


async def _wait_for_status(client, document_id: str, expected: set[str]) -> dict:
    last = {}
    for _ in range(200):
        response = await client.get(f"{DOCUMENTS_URL}/{document_id}")
        assert response.status_code == 200
        last = response.json()
        if last["status"] in expected:
            return last
        await asyncio.sleep(0.01)
    raise AssertionError(f"Document stayed in unexpected state: {last}")


@pytest.mark.asyncio
async def test_upload_polls_from_pending_to_ready(client):
    store = FakeVectorStore()
    with patch("app.api.v1.documents.VectorStoreService", return_value=store):
        uploaded = await _upload_txt(client)

    assert uploaded.status_code == 201
    body = uploaded.json()
    assert body["status"] == "pending"
    assert body["chunk_count"] == 0

    final = await _wait_for_status(client, body["document_id"], {"ready", "failed"})
    assert final["status"] == "ready"
    assert final["chunk_count"] >= 1

    listed = await client.get(f"{DOCUMENTS_URL}/list")
    assert listed.status_code == 200
    assert [doc["document_id"] for doc in listed.json()] == [body["document_id"]]
    assert listed.json()[0]["status"] == "ready"


@pytest.mark.asyncio
async def test_forced_ingestion_failure_marks_document_failed_with_error(client):
    store = FakeVectorStore()
    store.fail_upserts = True
    with patch("app.api.v1.documents.VectorStoreService", return_value=store):
        uploaded = await _upload_txt(client)

    assert uploaded.status_code == 201
    document_id = uploaded.json()["document_id"]

    final = await _wait_for_status(client, document_id, {"ready", "failed"})
    assert final["status"] == "failed"
    assert final["error"]
    assert final["chunk_count"] == 0
    assert store.fetch_ids_by_document(document_id) == []

    record = await app.state.document_repository.get("tenant-1", document_id)
    assert record is not None
    assert record.status == DocumentStatus.FAILED


@pytest.mark.asyncio
async def test_failed_document_can_be_retried(client, monkeypatch):
    store = FakeVectorStore()
    store.fail_upserts = True
    with patch("app.api.v1.documents.VectorStoreService", return_value=store):
        uploaded = await _upload_txt(client)
    document_id = uploaded.json()["document_id"]
    failed = await _wait_for_status(client, document_id, {"ready", "failed"})
    assert failed["status"] == "failed"

    store.fail_upserts = False
    with patch("app.api.v1.documents.VectorStoreService", return_value=store):
        retried = await client.post(f"{DOCUMENTS_URL}/{document_id}/retry")
    assert retried.status_code == 200
    assert retried.json()["status"] == "pending"

    final = await _wait_for_status(client, document_id, {"ready", "failed"})
    assert final["status"] == "ready"
    assert store.fetch_ids_by_document(document_id)


@pytest.mark.asyncio
async def test_crashed_processing_document_is_failed_and_orphans_reconciled(client):
    repository: DocumentRepository = app.state.document_repository
    document_id = str(uuid.uuid4())
    await repository.create(
        document_id,
        "tenant-1",
        filename="crashed.txt",
        title="Crashed document",
        content_hash="crashed-hash",
        source_type="upload",
        content_type="text/plain",
        content=b"partially indexed content",
    )
    assert await repository.claim_pending("tenant-1", document_id)

    store = FakeVectorStore()
    store.vectors[f"{document_id}#0"] = {
        "metadata": {"document_id": document_id, "text": "partial"}
    }

    # A restarted worker fails any document left in `processing`.
    recovered_worker = DocumentIngestionWorker(
        repository,
        app.state.answer_cache,
        vector_store_factory=lambda tenant_id: store,
    )
    await recovered_worker.start()
    await recovered_worker.stop()

    record = await repository.get("tenant-1", document_id)
    assert record is not None
    assert record.status == DocumentStatus.FAILED
    assert record.error and "restart" in record.error.lower()

    with patch("app.api.v1.documents.VectorStoreService", return_value=store):
        reconciled = await client.post(RECONCILE_URL)

    assert reconciled.status_code == 200
    result = reconciled.json()
    assert result["status"] == "success"
    assert document_id in result["orphaned_documents_removed"]
    assert store.fetch_ids_by_document(document_id) == []


@pytest.mark.asyncio
async def test_delete_removes_registry_and_vectors_then_reconciles_zero_orphans(client):
    store = FakeVectorStore()
    with patch("app.api.v1.documents.VectorStoreService", return_value=store):
        uploaded = await _upload_txt(client)
    document_id = uploaded.json()["document_id"]
    ready = await _wait_for_status(client, document_id, {"ready", "failed"})
    assert ready["status"] == "ready"
    assert store.fetch_ids_by_document(document_id)

    with patch("app.api.v1.documents.VectorStoreService", return_value=store):
        deleted = await client.delete(f"{DOCUMENTS_URL}/{document_id}")
    assert deleted.status_code == 204
    assert store.fetch_ids_by_document(document_id) == []
    assert await app.state.document_repository.get("tenant-1", document_id) is None

    missing = await client.get(f"{DOCUMENTS_URL}/{document_id}")
    assert missing.status_code == 404

    with patch("app.api.v1.documents.VectorStoreService", return_value=store):
        reconciled = await client.post(RECONCILE_URL)
    assert reconciled.status_code == 200
    result = reconciled.json()
    assert result["status"] == "success"
    assert result["orphaned_documents_removed"] == []
    assert result["orphaned_removal_failed"] == []
    assert result["orphaned_documents_would_remove"] == []


@pytest.mark.asyncio
async def test_empty_authoritative_set_aborts_reconciliation(client):
    store = FakeVectorStore()
    store.vectors["orphan-doc#0"] = {
        "metadata": {"document_id": "orphan-doc", "text": "orphaned vector"}
    }

    with patch("app.api.v1.documents.VectorStoreService", return_value=store):
        response = await client.post(RECONCILE_URL)

    assert response.status_code == 409
    assert "authoritative" in response.json()["detail"].lower()
    assert "orphan-doc#0" in store.vectors

    service = DocumentReconciliationService(
        app.state.document_repository, store
    )
    with pytest.raises(ReconciliationError):
        await service.reconcile_tenant("tenant-1")
    assert "orphan-doc#0" in store.vectors


@pytest.mark.asyncio
async def test_reconciliation_flags_ready_document_with_missing_vectors(client):
    repository: DocumentRepository = app.state.document_repository
    document_id = str(uuid.uuid4())
    await repository.create(
        document_id,
        "tenant-1",
        filename="missing.txt",
        title="Missing vectors",
        content_hash="missing-hash",
        source_type="upload",
        content_type="text/plain",
        content=b"some content",
    )
    assert await repository.claim_pending("tenant-1", document_id)
    assert await repository.mark_ready("tenant-1", document_id, 2)

    store = FakeVectorStore()
    with patch("app.api.v1.documents.VectorStoreService", return_value=store):
        response = await client.post(RECONCILE_URL)

    assert response.status_code == 200
    result = response.json()
    assert document_id in result["missing_documents_flagged"]
    record = await repository.get("tenant-1", document_id)
    assert record is not None
    assert record.status == DocumentStatus.FAILED
    assert record.error and "missing" in record.error.lower()


@pytest.mark.asyncio
async def test_reconciliation_fails_in_flight_processing_and_purges_vectors(client):
    repository: DocumentRepository = app.state.document_repository
    document_id = str(uuid.uuid4())
    await repository.create(
        document_id,
        "tenant-1",
        filename="inflight.txt",
        title="In flight",
        content_hash="inflight-hash",
        source_type="upload",
        content_type="text/plain",
        content=b"some content",
    )
    assert await repository.claim_pending("tenant-1", document_id)

    store = FakeVectorStore()
    store.vectors[f"{document_id}#0"] = {
        "metadata": {"document_id": document_id, "text": "partial"}
    }
    with patch("app.api.v1.documents.VectorStoreService", return_value=store):
        response = await client.post(RECONCILE_URL)

    assert response.status_code == 200
    result = response.json()
    assert document_id in result["interrupted_documents_failed"]
    assert document_id in result["orphaned_documents_removed"]
    assert store.fetch_ids_by_document(document_id) == []
    record = await repository.get("tenant-1", document_id)
    assert record is not None and record.status == DocumentStatus.FAILED
