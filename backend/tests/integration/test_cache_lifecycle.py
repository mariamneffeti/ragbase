from __future__ import annotations

import asyncio
import io
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.main import app
from app.services.cache import AnswerCache, SingleFlight
from app.services.llm import _FALLBACK_MESSAGE

CHAT_URL = "/api/v1/chat/query"


def _chat_store() -> MagicMock:
    store = MagicMock()
    store.embed_query.return_value = [0.1] * 8
    store.query_context.return_value = [
        {
            "id": "chunk-a",
            "metadata": {"text": "Grounded context", "title": "Document A"},
        }
    ]
    return store


@pytest.mark.asyncio
async def test_answer_cache_hit_skips_llm(client):
    store = _chat_store()

    with patch("app.api.v1.chat.VectorStoreService", return_value=store):
        first = await client.post(CHAT_URL, json={"message": "What is X?"})
        second = await client.post(CHAT_URL, json={"message": "What is X?"})

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json() == second.json() == {"answer": "Hello world"}
    assert app.state.llm_service.generate_rag_response.await_count == 1


@pytest.mark.asyncio
async def test_fallback_answer_is_not_cached(client):
    store = _chat_store()
    app.state.llm_service.generate_rag_response = AsyncMock(
        return_value=_FALLBACK_MESSAGE
    )

    with patch("app.api.v1.chat.VectorStoreService", return_value=store):
        first = await client.post(CHAT_URL, json={"message": "Unanswerable?"})
        second = await client.post(CHAT_URL, json={"message": "Unanswerable?"})

    assert first.status_code == 200
    assert first.json()["answer"] == _FALLBACK_MESSAGE
    assert second.status_code == 200
    assert app.state.llm_service.generate_rag_response.await_count == 2


@pytest.mark.asyncio
async def test_cache_read_failure_degrades_to_llm(client):
    store = _chat_store()
    failing_redis = AsyncMock()
    failing_redis.get.side_effect = RuntimeError("redis down")
    failing_redis.set.side_effect = RuntimeError("redis down")
    app.state.answer_cache = AnswerCache(
        failing_redis,
        SingleFlight(),
        model="test-model",
        prompt_version="test-prompt",
    )

    with patch("app.api.v1.chat.VectorStoreService", return_value=store):
        response = await client.post(CHAT_URL, json={"message": "What is X?"})

    assert response.status_code == 200
    assert response.json() == {"answer": "Hello world"}
    assert app.state.llm_service.generate_rag_response.await_count == 1


@pytest.mark.asyncio
async def test_cache_write_failure_still_returns_answer(client):
    store = _chat_store()
    redis = AsyncMock()

    async def fake_get(key: str):
        return "version-1" if key.startswith("corpus_version:") else None

    redis.get = AsyncMock(side_effect=fake_get)
    redis.set = AsyncMock(return_value=True)
    redis.setex = AsyncMock(side_effect=RuntimeError("redis down"))
    app.state.answer_cache = AnswerCache(
        redis,
        SingleFlight(),
        model="test-model",
        prompt_version="test-prompt",
    )

    with patch("app.api.v1.chat.VectorStoreService", return_value=store):
        response = await client.post(CHAT_URL, json={"message": "What is X?"})

    assert response.status_code == 200
    assert response.json() == {"answer": "Hello world"}


@pytest.mark.asyncio
async def test_upload_invalidates_answer_cache(client):
    chat_store = _chat_store()

    with patch("app.api.v1.chat.VectorStoreService", return_value=chat_store):
        first = await client.post(CHAT_URL, json={"message": "What is X?"})
        second = await client.post(CHAT_URL, json={"message": "What is X?"})

    assert first.status_code == 200
    assert second.status_code == 200
    assert app.state.llm_service.generate_rag_response.await_count == 1

    ingestion = MagicMock()
    ingestion.ingest_file = AsyncMock(
        return_value={
            "status": "success",
            "document_id": str(uuid.uuid4()),
            "chunks_processed": 1,
        }
    )
    with patch("app.api.v1.documents.VectorStoreService", return_value=MagicMock()), patch(
        "app.api.v1.documents.DocumentIngestionService", return_value=ingestion
    ):
        uploaded = await client.post(
            "/api/v1/documents/upload",
            files={"file": ("report.pdf", io.BytesIO(b"%PDF-1.4 test"), "application/pdf")},
        )
    assert uploaded.status_code == 201

    with patch("app.api.v1.chat.VectorStoreService", return_value=chat_store):
        after = await client.post(CHAT_URL, json={"message": "What is X?"})

    assert after.status_code == 200
    assert app.state.llm_service.generate_rag_response.await_count == 2


@pytest.mark.asyncio
async def test_text_ingest_invalidates_answer_cache(client):
    chat_store = _chat_store()

    with patch("app.api.v1.chat.VectorStoreService", return_value=chat_store):
        first = await client.post(CHAT_URL, json={"message": "What is X?"})
        second = await client.post(CHAT_URL, json={"message": "What is X?"})

    assert first.status_code == 200
    assert second.status_code == 200
    assert app.state.llm_service.generate_rag_response.await_count == 1

    ingest_store = MagicMock()
    ingest_store.embed_passages.return_value = [[0.1] * 8]
    with patch("app.api.v1.documents.VectorStoreService", return_value=ingest_store):
        ingest = await client.post(
            "/api/v1/documents/ingest/text",
            json={
                "title": "New document",
                "content": "This is a new document with enough content.",
            },
        )
    assert ingest.status_code == 201

    with patch("app.api.v1.chat.VectorStoreService", return_value=chat_store):
        after = await client.post(CHAT_URL, json={"message": "What is X?"})

    assert after.status_code == 200
    assert app.state.llm_service.generate_rag_response.await_count == 2


@pytest.mark.asyncio
async def test_delete_invalidates_answer_cache(client):
    chat_store = _chat_store()

    with patch("app.api.v1.chat.VectorStoreService", return_value=chat_store):
        first = await client.post(CHAT_URL, json={"message": "What is X?"})
        second = await client.post(CHAT_URL, json={"message": "What is X?"})

    assert first.status_code == 200
    assert second.status_code == 200
    assert app.state.llm_service.generate_rag_response.await_count == 1

    document_id = str(uuid.uuid4())
    delete_store = MagicMock()
    delete_store.fetch_ids_by_document.return_value = [f"{document_id}#chunk_0"]
    with patch("app.api.v1.documents.VectorStoreService", return_value=delete_store):
        deleted = await client.delete(f"/api/v1/documents/{document_id}")
    assert deleted.status_code == 204

    with patch("app.api.v1.chat.VectorStoreService", return_value=chat_store):
        after = await client.post(CHAT_URL, json={"message": "What is X?"})

    assert after.status_code == 200
    assert app.state.llm_service.generate_rag_response.await_count == 2


@pytest.mark.asyncio
async def test_concurrent_identical_questions_share_one_llm_call(client):
    store = _chat_store()
    calls = 0

    async def generate(**kwargs):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.25)
        return "Hello world"

    app.state.llm_service.generate_rag_response = generate

    with patch("app.api.v1.chat.VectorStoreService", return_value=store):
        responses = await asyncio.gather(
            client.post(CHAT_URL, json={"message": "What is X?"}),
            client.post(CHAT_URL, json={"message": "What is X?"}),
        )

    assert [response.status_code for response in responses] == [200, 200]
    assert [response.json() for response in responses] == [
        {"answer": "Hello world"},
        {"answer": "Hello world"},
    ]
    assert calls == 1
