from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Request, UploadFile, status
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator

from app.api.dependencies.auth import require_tenant_id
from app.core.errors import APIError
from app.core.rate_limiter import RateLimiterError
from app.repositories.documents import (
    DocumentRecord,
    DocumentRegistryError,
    DocumentRepository,
    DocumentStatus,
)
from app.services.vector_store import VectorStoreError, VectorStoreService
from app.tasks.ingestion import (
    DocumentIngestionService,  # kept importable for tests/backward compatibility
    IngestionError,
    split_into_chunks,
)
from app.tasks.reconciliation import (
    DocumentReconciliationService,
    ReconciliationError,
    ReconciliationUnavailableError,
)
from app.utils.file_validator import get_file_validator

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/documents", tags=["Knowledge Base Ingestion"])

_MAX_CONTENT_LENGTH = 200_000


class DocumentSummary(BaseModel):
    document_id: str
    title: str
    chunk_count: int
    filename: str | None = None
    status: str = "ready"
    error: str | None = None
    content_hash: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class IngestTextRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200, description="Title of the document.")
    content: str = Field(
        ...,
        min_length=10,
        max_length=_MAX_CONTENT_LENGTH,
        description="The raw text content to index.",
    )

    @field_validator("title", "content", mode="before")
    @classmethod
    def strip_text_fields(cls, value: str) -> str:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("title")
    @classmethod
    def sanitize_title(cls, v: str) -> str:
        sanitized = " ".join(
            v.replace('"', "").replace("'", "").replace("\\", "").split()
        )
        if not sanitized:
            raise ValueError("title must contain visible characters.")
        return sanitized


class IngestResponse(BaseModel):
    status: str = "ready"
    document_id: str
    chunks_processed: int


def _get_repository(request: Request) -> DocumentRepository:
    repository = getattr(request.app.state, "document_repository", None)
    if repository is None:
        raise APIError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Document registry is not initialized.",
            error_code="DOCUMENT_REGISTRY_UNAVAILABLE",
        )
    return repository


def _get_worker(request: Request):
    worker = getattr(request.app.state, "ingestion_worker", None)
    if worker is None:
        raise APIError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Document ingestion worker is not initialized.",
            error_code="INGESTION_WORKER_UNAVAILABLE",
        )
    return worker


def _to_summary(record: DocumentRecord) -> DocumentSummary:
    return DocumentSummary(
        document_id=record.document_id,
        title=record.title or record.filename or record.document_id,
        chunk_count=record.chunk_count,
        filename=record.filename,
        status=record.status.value,
        error=record.error,
        content_hash=record.content_hash,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


async def _legacy_list_documents(
    tenant_id: str,
) -> list[DocumentSummary]:
    """Read pre-registry vectors from Pinecone as a migration fallback."""
    try:
        vector_store = VectorStoreService(tenant_id=tenant_id)
    except ValueError as exc:
        raise APIError(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid tenant context.",
            error_code="INVALID_TENANT_CONTEXT",
        ) from exc

    summaries: list[DocumentSummary] = []
    try:
        doc_ids: list[str] = []
        async for page in vector_store.list_document_ids_paginated(page_size=1_000):
            doc_ids.extend(page)

        sem = asyncio.Semaphore(10)

        async def build_summary(doc_id: str) -> DocumentSummary:
            async with sem:
                chunk_ids = await asyncio.to_thread(
                    vector_store.fetch_ids_by_document, doc_id
                )
                chunk_count = len(chunk_ids)

                title = doc_id
                filename = None
                if chunk_ids:
                    first_chunk_id = chunk_ids[0]
                    try:
                        metadata = await vector_store.get_metadata_async(first_chunk_id)
                        if metadata:
                            title = metadata.get("title", title)
                            filename = metadata.get("filename")
                    except VectorStoreError:
                        logger.warning(
                            "Could not fetch metadata for chunk '%s', using doc_id as title.",
                            first_chunk_id,
                        )

                return DocumentSummary(
                    document_id=doc_id,
                    title=title,
                    chunk_count=chunk_count,
                    filename=filename,
                    status=DocumentStatus.READY.value,
                )

        summaries = await asyncio.gather(*(build_summary(doc_id) for doc_id in doc_ids))
    except VectorStoreError as exc:
        logger.error(
            "Failed to list documents for tenant '%s': %s",
            tenant_id,
            exc,
        )
        raise APIError(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to retrieve document list from knowledge base.",
            error_code="VECTOR_STORE_UNAVAILABLE",
        ) from exc

    return summaries


async def _validate_extractable_content(
    vector_store: VectorStoreService,
    content: bytes,
    content_type: str,
    filename: str,
    tenant_id: str,
) -> None:
    """Reject unparseable or empty documents before accepting an upload."""
    ingestion = DocumentIngestionService(vector_store=vector_store)
    try:
        extracted = await asyncio.to_thread(
            ingestion._extract_text, content, content_type, filename
        )
        if not extracted or not str(extracted).strip():
            raise IngestionError("Document text extraction yielded empty content.")
    except Exception as exc:
        logger.warning(
            "Rejected unprocessable document '%s' for tenant '%s': %s",
            filename,
            tenant_id,
            exc,
        )
        raise APIError(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "Document content could not be extracted. "
                "It may be empty, corrupted, or an image-only scan."
            ),
            error_code="DOCUMENT_UNPROCESSABLE",
        ) from exc


@router.post(
    "/ingest/text",
    response_model=IngestResponse,
    status_code=status.HTTP_201_CREATED,
)
async def ingest_raw_text(
    payload: IngestTextRequest,
    request: Request,
    tenant_id: str = Depends(require_tenant_id),
) -> IngestResponse:
    rate_limiter = request.app.state.rate_limiter
    try:
        await rate_limiter.check_rate_limit(tenant_id, "documents:ingest", 20, 60)
    except RateLimiterError as exc:
        logger.error("Rate limiter failure: %s", exc)
        raise APIError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Service temporarily unavailable.",
            error_code="RATE_LIMITER_UNAVAILABLE",
        ) from exc

    answer_cache = request.app.state.answer_cache
    repository = _get_repository(request)
    worker = _get_worker(request)

    try:
        vector_store = VectorStoreService(tenant_id=tenant_id)
    except ValueError as exc:
        logger.warning("Invalid request: %s", exc)
        raise APIError(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid request parameters.",
            error_code="INVALID_TENANT_CONTEXT",
        ) from exc

    try:
        chunks = split_into_chunks(payload.content, chunk_size=250, overlap=50)
    except ValueError as exc:
        raise APIError(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
            error_code="INVALID_DOCUMENT_CONTENT",
        ) from exc

    if not chunks:
        raise APIError(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Content could not be parsed into chunks.",
            error_code="DOCUMENT_UNPROCESSABLE",
        )

    document_id = str(uuid.uuid4())
    content_bytes = payload.content.encode("utf-8")
    try:
        await repository.create(
            document_id,
            tenant_id,
            filename=None,
            title=payload.title,
            content_hash=hashlib.sha256(content_bytes).hexdigest(),
            source_type="text",
            content_type="text/plain",
            content=content_bytes,
        )
    except DocumentRegistryError as exc:
        logger.error("Could not register text document for tenant '%s'", tenant_id)
        raise APIError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Document registry is temporarily unavailable.",
            error_code="DOCUMENT_REGISTRY_UNAVAILABLE",
        ) from exc

    try:
        await worker.process_document(
            tenant_id, document_id, vector_store=vector_store
        )
        record = await repository.get(tenant_id, document_id, include_content=False)
    except DocumentRegistryError as exc:
        logger.error("Could not process text document for tenant '%s'", tenant_id)
        raise APIError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Document registry is temporarily unavailable.",
            error_code="DOCUMENT_REGISTRY_UNAVAILABLE",
        ) from exc

    await answer_cache.invalidate(tenant_id)

    if record is None:
        raise APIError(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Document record disappeared during ingestion.",
            error_code="INTERNAL_ERROR",
        )
    if record.status == DocumentStatus.FAILED:
        raise APIError(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=record.error or "Document ingestion failed.",
            error_code="INGESTION_FAILED",
        )

    return IngestResponse(
        status=record.status.value,
        document_id=document_id,
        chunks_processed=record.chunk_count,
    )


@router.get("/list", response_model=list[DocumentSummary])
async def list_documents(
    request: Request,
    tenant_id: str = Depends(require_tenant_id),
) -> list[DocumentSummary]:
    repository = _get_repository(request)
    try:
        records = await repository.list_for_tenant(tenant_id)
    except DocumentRegistryError as exc:
        logger.error("Could not read document registry for tenant '%s'", tenant_id)
        raise APIError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Document registry is temporarily unavailable.",
            error_code="DOCUMENT_REGISTRY_UNAVAILABLE",
        ) from exc

    if records:
        return [_to_summary(record) for record in records]

    return await _legacy_list_documents(tenant_id)


@router.post("/reconcile")
async def reconcile_documents(
    request: Request,
    dry_run: bool = False,
    tenant_id: str = Depends(require_tenant_id),
):
    repository = _get_repository(request)
    try:
        vector_store = VectorStoreService(tenant_id=tenant_id)
    except ValueError as exc:
        raise APIError(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid tenant context.",
            error_code="INVALID_TENANT_CONTEXT",
        ) from exc

    service = DocumentReconciliationService(repository, vector_store)
    try:
        return await service.reconcile_tenant(tenant_id, dry_run=dry_run)
    except ReconciliationUnavailableError as exc:
        logger.error("Reconciliation index failure for tenant '%s': %s", tenant_id, exc)
        raise APIError(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Knowledge base index is temporarily unavailable.",
            error_code="VECTOR_STORE_UNAVAILABLE",
        ) from exc
    except ReconciliationError as exc:
        logger.warning(
            "Reconciliation aborted for tenant '%s': %s", tenant_id, exc
        )
        raise APIError(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
            error_code="RECONCILIATION_ABORTED",
        ) from exc
    except DocumentRegistryError as exc:
        logger.error("Reconciliation registry failure for tenant '%s'", tenant_id)
        raise APIError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Document registry is temporarily unavailable.",
            error_code="DOCUMENT_REGISTRY_UNAVAILABLE",
        ) from exc


@router.post("/upload", status_code=status.HTTP_201_CREATED, response_model=DocumentSummary)
async def upload_document(
    file: UploadFile,
    request: Request,
    tenant_id: str = Depends(require_tenant_id),
) -> DocumentSummary:
    rate_limiter = request.app.state.rate_limiter
    try:
        await rate_limiter.check_rate_limit(tenant_id, "documents:upload", 20, 60)
    except RateLimiterError as exc:
        logger.error("Rate limiter failure during upload for tenant '%s'", tenant_id)
        raise APIError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Service temporarily unavailable.",
            error_code="RATE_LIMITER_UNAVAILABLE",
        ) from exc

    answer_cache = request.app.state.answer_cache
    repository = _get_repository(request)
    worker = _get_worker(request)

    try:
        vector_store = VectorStoreService(tenant_id=tenant_id)
    except ValueError as exc:
        raise APIError(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid tenant context.",
            error_code="INVALID_TENANT_CONTEXT",
        ) from exc

    await get_file_validator().validate(file)
    try:
        content = await file.read()
    except Exception as exc:
        raise APIError(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Could not read uploaded file.",
            error_code="UPLOAD_READ_FAILED",
        ) from exc

    document_id = str(uuid.uuid4())
    filename = file.filename or f"{document_id}.bin"
    content_type = file.content_type or "application/octet-stream"
    await _validate_extractable_content(
        vector_store, content, content_type, filename, tenant_id
    )
    try:
        record = await repository.create(
            document_id,
            tenant_id,
            filename=filename,
            title=filename,
            content_hash=hashlib.sha256(content).hexdigest(),
            source_type="upload",
            content_type=content_type,
            content=content,
        )
    except DocumentRegistryError as exc:
        logger.error("Could not register upload for tenant '%s'", tenant_id)
        raise APIError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Document registry is temporarily unavailable.",
            error_code="DOCUMENT_REGISTRY_UNAVAILABLE",
        ) from exc

    await answer_cache.invalidate(tenant_id)
    await worker.enqueue(tenant_id, document_id, vector_store=vector_store)
    return _to_summary(record)


@router.get("/status/{document_id}", response_model=DocumentSummary)
async def get_document_status_alias(
    document_id: str,
    request: Request,
    tenant_id: str = Depends(require_tenant_id),
) -> DocumentSummary:
    return await get_document_status(document_id, request, tenant_id)


@router.get("/{document_id}/status", response_model=DocumentSummary)
async def get_document_status(
    document_id: str,
    request: Request,
    tenant_id: str = Depends(require_tenant_id),
) -> DocumentSummary:
    repository = _get_repository(request)
    try:
        record = await repository.get(
            tenant_id, document_id, include_content=False
        )
    except DocumentRegistryError as exc:
        raise APIError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Document registry is temporarily unavailable.",
            error_code="DOCUMENT_REGISTRY_UNAVAILABLE",
        ) from exc
    if record is None:
        raise APIError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No document found with ID '{document_id}'.",
            error_code="DOCUMENT_NOT_FOUND",
        )
    return _to_summary(record)


@router.post("/{document_id}/retry", response_model=DocumentSummary)
async def retry_document(
    document_id: str,
    request: Request,
    tenant_id: str = Depends(require_tenant_id),
) -> DocumentSummary:
    repository = _get_repository(request)
    worker = _get_worker(request)
    try:
        vector_store = VectorStoreService(tenant_id=tenant_id)
    except ValueError as exc:
        raise APIError(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid tenant context.",
            error_code="INVALID_TENANT_CONTEXT",
        ) from exc

    try:
        record = await repository.get(
            tenant_id, document_id, include_content=False
        )
        if record is None:
            raise APIError(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No document found with ID '{document_id}'.",
                error_code="DOCUMENT_NOT_FOUND",
            )
        if record.status != DocumentStatus.FAILED:
            raise APIError(
                status_code=status.HTTP_409_CONFLICT,
                detail="Only failed documents can be retried.",
                error_code="DOCUMENT_NOT_RETRYABLE",
            )
        reset = await repository.reset_failed_to_pending(tenant_id, document_id)
        if not reset:
            raise APIError(
                status_code=status.HTTP_409_CONFLICT,
                detail="Document status changed before retry could be scheduled.",
                error_code="DOCUMENT_NOT_RETRYABLE",
            )
        updated = await repository.get(
            tenant_id, document_id, include_content=False
        )
    except DocumentRegistryError as exc:
        raise APIError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Document registry is temporarily unavailable.",
            error_code="DOCUMENT_REGISTRY_UNAVAILABLE",
        ) from exc

    await worker.enqueue(tenant_id, document_id, vector_store=vector_store)
    assert updated is not None
    return _to_summary(updated)


@router.get("/{document_id}", response_model=DocumentSummary)
async def get_document(
    document_id: str,
    request: Request,
    tenant_id: str = Depends(require_tenant_id),
) -> DocumentSummary:
    return await get_document_status(document_id, request, tenant_id)


@router.delete("/{document_id}")
async def delete_document(
    document_id: str,
    request: Request,
    tenant_id: str = Depends(require_tenant_id),
) -> Response:
    rate_limiter = request.app.state.rate_limiter
    try:
        await rate_limiter.check_rate_limit(tenant_id, "documents:delete", 30, 60)
    except RateLimiterError as exc:
        logger.error("Rate limiter failure: %s", exc)
        raise APIError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Service temporarily unavailable.",
            error_code="RATE_LIMITER_UNAVAILABLE",
        ) from exc

    answer_cache = request.app.state.answer_cache
    repository = _get_repository(request)
    try:
        vector_store = VectorStoreService(tenant_id=tenant_id)
    except ValueError as exc:
        raise APIError(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid tenant context.",
            error_code="INVALID_TENANT_CONTEXT",
        ) from exc

    try:
        record = await repository.get(
            tenant_id, document_id, include_content=False
        )
    except DocumentRegistryError as exc:
        raise APIError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Document registry is temporarily unavailable.",
            error_code="DOCUMENT_REGISTRY_UNAVAILABLE",
        ) from exc

    try:
        chunk_ids = await asyncio.to_thread(
            vector_store.fetch_ids_by_document, document_id
        )
    except VectorStoreError as exc:
        logger.error(
            "Failed to look up chunk IDs for document '%s', tenant '%s'",
            document_id,
            tenant_id,
            exc_info=True,
        )
        raise APIError(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to resolve document chunks for deletion.",
            error_code="VECTOR_STORE_UNAVAILABLE",
        ) from exc

    if not chunk_ids and record is None:
        raise APIError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No document found with ID '{document_id}'.",
            error_code="DOCUMENT_NOT_FOUND",
        )

    if chunk_ids:
        try:
            await asyncio.to_thread(vector_store.delete_documents, chunk_ids)
        except VectorStoreError as exc:
            logger.error(
                "Deletion failed for document '%s', tenant '%s'",
                document_id,
                tenant_id,
                exc_info=True,
            )
            # A partially completed delete must not leave cached answers that
            # quote the removed chunks.
            await answer_cache.invalidate(tenant_id)
            raise APIError(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Failed to delete document from the knowledge base.",
                error_code="VECTOR_STORE_UNAVAILABLE",
            ) from exc

    if record is not None:
        try:
            await repository.delete(tenant_id, document_id)
        except DocumentRegistryError as exc:
            await answer_cache.invalidate(tenant_id)
            raise APIError(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Failed to remove document from the registry.",
                error_code="DOCUMENT_REGISTRY_UNAVAILABLE",
            ) from exc

    await answer_cache.invalidate(tenant_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
