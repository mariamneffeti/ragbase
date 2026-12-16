from __future__ import annotations

import io
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.api.dependencies.auth import get_current_user
from app.core.rate_limiter import RateLimiterError, RateLimiterService
from app.main import app
from app.services.cache import AnswerCache, SingleFlight
from app.services.vector_store import VectorStoreError

CHAT_URL = "/api/v1/chat/query"
INGEST_URL = "/api/v1/documents/ingest/text"
UPLOAD_URL = "/api/v1/documents/upload"
LIST_URL = "/api/v1/documents/list"
RECONCILE_URL = "/api/v1/documents/reconcile"


def _chat_store() -> MagicMock:
    store = MagicMock()
    store.tenant_id = "tenant-1"
    store.embed_query.return_value = [0.1] * 8
    store.query_context.return_value = [
        {
            "id": "chunk-a",
            "metadata": {"text": "Grounded context", "title": "Document A"},
        }
    ]
    return store


@pytest.mark.asyncio
async def test_whitespace_chat_message_returns_422(client):
    response = await client.post(CHAT_URL, json={"message": "   \n\t  "})

    assert response.status_code == 422
    body = response.json()
    assert body["error_code"] == "VALIDATION_ERROR"
    assert "detail" in body
    app.state.llm_service.generate_rag_response.assert_not_awaited()


@pytest.mark.asyncio
async def test_cache_outage_still_returns_chat_answer(client):
    store = _chat_store()
    broken_redis = AsyncMock()
    broken_redis.get.side_effect = RuntimeError("redis down")
    broken_redis.set.side_effect = RuntimeError("redis down")
    broken_redis.setex.side_effect = RuntimeError("redis down")
    app.state.answer_cache = AnswerCache(
        broken_redis,
        SingleFlight(),
        model="test-model",
        prompt_version="test-prompt",
    )

    with patch("app.api.v1.chat.VectorStoreService", return_value=store):
        response = await client.post(CHAT_URL, json={"message": "What is X?"})

    assert response.status_code == 200
    assert response.json() == {"answer": "Hello world"}


@pytest.mark.asyncio
async def test_chat_rate_limiter_outage_returns_503(client):
    with patch.object(
        app.state.rate_limiter,
        "check_rate_limit",
        new_callable=AsyncMock,
        side_effect=RateLimiterError("redis down"),
    ):
        response = await client.post(CHAT_URL, json={"message": "What is X?"})

    assert response.status_code == 503
    body = response.json()
    assert body["error_code"] == "RATE_LIMITER_UNAVAILABLE"
    assert "detail" in body


@pytest.mark.asyncio
async def test_rate_limiter_wraps_unexpected_backend_errors():
    redis = MagicMock()
    script = AsyncMock(side_effect=RuntimeError("unexpected backend failure"))
    redis.register_script.return_value = script
    limiter = RateLimiterService(redis_client=redis)

    with pytest.raises(RateLimiterError):
        await limiter.check_rate_limit("tenant-1", "chat:query", 5, 60)


@pytest.mark.asyncio
async def test_chat_embedding_failure_returns_502(client):
    store = _chat_store()
    store.embed_query.side_effect = VectorStoreError("embedding provider down")

    with patch("app.api.v1.chat.VectorStoreService", return_value=store):
        response = await client.post(CHAT_URL, json={"message": "What is X?"})

    assert response.status_code == 502
    body = response.json()
    assert body["error_code"] == "EMBEDDING_FAILED"
    assert "detail" in body
    app.state.llm_service.generate_rag_response.assert_not_awaited()


@pytest.mark.asyncio
async def test_chat_vector_query_failure_returns_502(client):
    store = _chat_store()
    store.query_context.side_effect = VectorStoreError("pinecone query down")

    with patch("app.api.v1.chat.VectorStoreService", return_value=store):
        response = await client.post(CHAT_URL, json={"message": "What is X?"})

    assert response.status_code == 502
    body = response.json()
    assert body["error_code"] == "VECTOR_QUERY_FAILED"
    assert "detail" in body
    app.state.llm_service.generate_rag_response.assert_not_awaited()


@pytest.mark.asyncio
async def test_upload_empty_file_returns_400(client):
    response = await client.post(
        UPLOAD_URL,
        files={"file": ("empty.txt", io.BytesIO(b""), "text/plain")},
    )

    assert response.status_code == 400
    assert response.json()["error_code"] == "FILE_VALIDATION_FAILED"
    assert await app.state.document_repository.list_for_tenant("tenant-1") == []


@pytest.mark.asyncio
async def test_upload_whitespace_only_text_returns_422(client):
    response = await client.post(
        UPLOAD_URL,
        files={"file": ("blank.txt", io.BytesIO(b"   \n\t  "), "text/plain")},
    )

    assert response.status_code == 422
    assert response.json()["error_code"] == "DOCUMENT_UNPROCESSABLE"
    assert await app.state.document_repository.list_for_tenant("tenant-1") == []


@pytest.mark.asyncio
async def test_upload_scanned_pdf_returns_422(client):
    pdf_bytes = b"%PDF-1.4\n" + b"0" * 512
    with patch(
        "app.api.v1.documents.DocumentIngestionService._extract_text",
        return_value=" \n ",
    ):
        response = await client.post(
            UPLOAD_URL,
            files={"file": ("scan.pdf", io.BytesIO(pdf_bytes), "application/pdf")},
        )

    assert response.status_code == 422
    assert response.json()["error_code"] == "DOCUMENT_UNPROCESSABLE"
    assert await app.state.document_repository.list_for_tenant("tenant-1") == []


@pytest.mark.asyncio
async def test_upload_corrupt_pdf_returns_422(client):
    pdf_bytes = b"%PDF-1.4\nthis is not a valid pdf"
    response = await client.post(
        UPLOAD_URL,
        files={"file": ("broken.pdf", io.BytesIO(pdf_bytes), "application/pdf")},
    )

    assert response.status_code == 422
    assert response.json()["error_code"] == "DOCUMENT_UNPROCESSABLE"
    assert await app.state.document_repository.list_for_tenant("tenant-1") == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"title": "Doc", "content": "          "},
        {"title": "   ", "content": "This content is long enough."},
        {"title": '"""', "content": "This content is long enough."},
    ],
)
async def test_text_ingest_invalid_input_returns_422(client, payload):
    response = await client.post(INGEST_URL, json=payload)

    assert response.status_code == 422
    assert response.json()["error_code"] == "VALIDATION_ERROR"


@pytest.mark.asyncio
async def test_text_ingest_vector_failure_returns_502(client):
    store = MagicMock()
    store.tenant_id = "tenant-1"
    store.embed_passages.return_value = [[0.1] * 4]
    store.upsert_documents.side_effect = VectorStoreError("upsert down")
    store.delete_documents = MagicMock()
    store.delete_by_document_id_async = AsyncMock()

    with patch("app.api.v1.documents.VectorStoreService", return_value=store):
        response = await client.post(
            INGEST_URL,
            json={
                "title": "Doc",
                "content": "This content is long enough to ingest.",
            },
        )

    assert response.status_code == 502
    assert response.json()["error_code"] == "INGESTION_FAILED"


@pytest.mark.asyncio
async def test_list_documents_vector_failure_returns_502(client):
    store = MagicMock()
    store.tenant_id = "tenant-1"

    async def failing_pages(page_size: int = 1_000):
        raise VectorStoreError("pinecone list down")
        yield []

    store.list_document_ids_paginated = failing_pages

    with patch("app.api.v1.documents.VectorStoreService", return_value=store):
        response = await client.get(LIST_URL)

    assert response.status_code == 502
    assert response.json()["error_code"] == "VECTOR_STORE_UNAVAILABLE"


@pytest.mark.asyncio
async def test_delete_document_vector_failure_returns_502(client):
    store = MagicMock()
    store.tenant_id = "tenant-1"
    store.fetch_ids_by_document.side_effect = VectorStoreError("pinecone down")

    with patch("app.api.v1.documents.VectorStoreService", return_value=store):
        response = await client.delete("/api/v1/documents/doc-missing")

    assert response.status_code == 502
    assert response.json()["error_code"] == "VECTOR_STORE_UNAVAILABLE"


@pytest.mark.asyncio
async def test_reconcile_index_failure_returns_502(client):
    store = MagicMock()
    store.tenant_id = "tenant-1"

    async def failing_pages(page_size: int = 1_000):
        raise VectorStoreError("pinecone list down")
        yield []

    store.list_document_ids_paginated = failing_pages

    with patch("app.api.v1.documents.VectorStoreService", return_value=store):
        response = await client.post(RECONCILE_URL)

    assert response.status_code == 502
    assert response.json()["error_code"] == "VECTOR_STORE_UNAVAILABLE"


@pytest.mark.asyncio
@pytest.mark.parametrize("tenant_claim", [123, "", "   ", "t" * 129])
async def test_invalid_tenant_claim_returns_401_on_chat(client, tenant_claim):
    previous = app.dependency_overrides[get_current_user]

    async def bad_identity():
        return {"sub": "user-1", "tenant_id": tenant_claim}

    app.dependency_overrides[get_current_user] = bad_identity
    try:
        response = await client.post(CHAT_URL, json={"message": "What is X?"})
    finally:
        app.dependency_overrides[get_current_user] = previous

    assert response.status_code == 401
    assert response.json()["error_code"] == "INVALID_TENANT_CLAIM"


@pytest.mark.asyncio
async def test_invalid_tenant_claim_returns_401_on_documents(client):
    previous = app.dependency_overrides[get_current_user]

    async def bad_identity():
        return {"sub": "user-1", "tenant_id": 123}

    app.dependency_overrides[get_current_user] = bad_identity
    try:
        response = await client.get(LIST_URL)
    finally:
        app.dependency_overrides[get_current_user] = previous

    assert response.status_code == 401
    assert response.json()["error_code"] == "INVALID_TENANT_CLAIM"


@pytest.mark.asyncio
async def test_unknown_route_uses_standard_error_envelope(client):
    response = await client.get("/api/v1/not-a-real-route")

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOT_FOUND"
    assert "detail" in response.json()
