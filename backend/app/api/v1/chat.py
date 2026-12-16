from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, Field, field_validator

from app.api.dependencies.auth import get_current_user, require_tenant_id
from app.core.errors import APIError
from app.services.cache import AnswerCache
from app.services.llm import LLMService, LLMServiceError, is_fallback_answer
from app.services.vector_store import VectorStoreService, VectorStoreError

logger = logging.getLogger(__name__)

_CONTEXT_TOP_K = 5

router = APIRouter(
    prefix="/chat",
    tags=["Conversational AI"],
)


class ChatQueryRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000, description="The user prompt text.")

    @field_validator("message", mode="before")
    @classmethod
    def strip_message(cls, value: str) -> str:
        if isinstance(value, str):
            return value.strip()
        return value


class ChatQueryResponse(BaseModel):
    answer: str = Field(..., description="The context-synthesized response from the LLM.")


async def _generate_answer(request: Request, tenant_id: str, message: str) -> str:
    """Run embedding, retrieval and generation for one question."""
    try:
        vector_store = VectorStoreService(tenant_id=tenant_id)
    except ValueError as exc:
        logger.warning(
            "Invalid tenant context when constructing VectorStoreService for tenant '%s'",
            tenant_id,
            exc_info=True,
        )
        raise APIError(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid tenant context.",
            error_code="INVALID_TENANT_CONTEXT",
        ) from exc

    try:
        query_vector = await asyncio.to_thread(vector_store.embed_query, message)
    except ValueError as exc:
        logger.warning("Rejected empty query for tenant '%s'", tenant_id)
        raise APIError(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="The message must contain non-whitespace text.",
            error_code="INVALID_QUERY",
        ) from exc
    except VectorStoreError as exc:
        logger.error(
            "Embedding generation failed for tenant '%s'",
            tenant_id,
            exc_info=True,
        )
        raise APIError(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Upstream embedding service failure. Please retry shortly.",
            error_code="EMBEDDING_FAILED",
        ) from exc

    try:
        context_matches = await asyncio.to_thread(
            vector_store.query_context,
            query_vector=query_vector,
            top_k=_CONTEXT_TOP_K,
        )
    except ValueError as exc:
        logger.warning(
            "Invalid vector query for tenant '%s': %s", tenant_id, exc
        )
        raise APIError(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="The query could not be processed.",
            error_code="INVALID_QUERY",
        ) from exc
    except VectorStoreError as exc:
        logger.error(
            "Vector store query failed for tenant '%s'",
            tenant_id,
            exc_info=True,
        )
        raise APIError(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Vector search service temporarily unavailable.",
            error_code="VECTOR_QUERY_FAILED",
        ) from exc

    llm_service: LLMService = request.app.state.llm_service
    try:
        return await llm_service.generate_rag_response(
            query=message,
            context_matches=context_matches,
        )
    except LLMServiceError as exc:
        logger.error(
            "LLM response generation failed for tenant '%s'",
            tenant_id,
            exc_info=True,
        )
        raise APIError(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Response generation service temporarily unavailable.",
            error_code="LLM_UNAVAILABLE",
        ) from exc


@router.post("/query", response_model=ChatQueryResponse, status_code=status.HTTP_200_OK)
async def query_tenant_knowledge_base(
    payload: ChatQueryRequest,
    request: Request,
    current_user: dict = Depends(get_current_user),
) -> ChatQueryResponse:
    tenant_id = require_tenant_id(current_user)
    rate_limiter = request.app.state.rate_limiter
    await rate_limiter.check_rate_limit(tenant_id, "chat:query", 100, 60)

    answer_cache: AnswerCache = request.app.state.answer_cache

    # Fast path: a warm cache should not take the single-flight lock.
    lookup = await answer_cache.lookup(tenant_id, payload.message)
    if lookup.answer is not None:
        return ChatQueryResponse(answer=lookup.answer)

    # Collapse concurrent identical misses inside this process. The winner
    # re-checks the cache after acquiring the lock, then performs the work.
    async with answer_cache.single_flight(tenant_id, payload.message):
        lookup = await answer_cache.lookup(tenant_id, payload.message)
        if lookup.answer is not None:
            return ChatQueryResponse(answer=lookup.answer)

        answer = await _generate_answer(request, tenant_id, payload.message)

        # Never cache the canonical fallback: a document upload must be able to
        # change the answer immediately, and a cached fallback makes a freshly
        # ingested document look broken. Also pin the write to the corpus
        # version used for retrieval; if it changed mid-request, skip the write.
        if not is_fallback_answer(answer) and lookup.corpus_version is not None:
            await answer_cache.set(
                tenant_id,
                payload.message,
                answer,
                corpus_version=lookup.corpus_version,
            )

        return ChatQueryResponse(answer=answer)
