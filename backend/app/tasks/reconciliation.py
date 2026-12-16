from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator
from enum import Enum
from typing import TypedDict

from tenacity import retry, stop_after_attempt, wait_exponential

from app.repositories.documents import (
    DocumentRepository,
    DocumentStatus,
)
from app.services.vector_store import VectorStoreService

logger = logging.getLogger(__name__)

_DEFAULT_BATCH_SIZE = 50
_DEFAULT_MAX_CONCURRENT_DELETES = 10
_DEFAULT_PAGE_SIZE = 1_000


class ReconStatus(str, Enum):
    SUCCESS = "success"
    PARTIAL_FAILURE = "partial_failure"
    DRY_RUN = "dry_run"


class ReconciliationResult(TypedDict):
    tenant_id: str
    orphaned_documents_removed: list[str]
    orphaned_removal_failed: list[str]
    orphaned_documents_would_remove: list[str] 
    missing_documents_flagged: list[str]
    total_active_vectors_scanned: int
    status: ReconStatus


class ReconciliationError(Exception):
    pass


class ReconciliationUnavailableError(ReconciliationError):
    """Raised when the vector index cannot be read during reconciliation."""


class RegistryReconciliationResult(ReconciliationResult, total=False):
    interrupted_documents_failed: list[str]


class VectorReconciliationService:
    def __init__(
        self,
        vector_store: VectorStoreService,
        batch_size: int = _DEFAULT_BATCH_SIZE,
        max_concurrent_deletes: int = _DEFAULT_MAX_CONCURRENT_DELETES,
        page_size: int = _DEFAULT_PAGE_SIZE,
    ) -> None:
        self.vector_store = vector_store
        self.batch_size = batch_size
        self.page_size = page_size
        self._deletion_semaphore = asyncio.Semaphore(max_concurrent_deletes)

    @property
    def tenant_id(self) -> str:
        return self.vector_store.tenant_id

    async def reconcile_tenant(
        self,
        authoritative_document_ids: set[str],
        dry_run: bool = False,
        *,
        allow_empty_authoritative: bool = False,
    ) -> ReconciliationResult:
        if not authoritative_document_ids:
            logger.warning(
                "reconcile_tenant called with an empty authoritative set for tenant '%s'. "
                "Every indexed document would be treated as an orphan. "
                "Pass at least one document ID, or verify the caller is correct.",
                self.tenant_id,
            )

        logger.info(
            "Starting vector reconciliation for tenant '%s' (authoritative docs: %d, dry_run: %s).",
            self.tenant_id,
            len(authoritative_document_ids),
            dry_run,
        )

        indexed_document_ids = await self._fetch_indexed_document_ids()

        if (
            not authoritative_document_ids
            and indexed_document_ids
            and not allow_empty_authoritative
        ):
            raise ReconciliationError(
                "Aborting reconciliation: the authoritative document set is empty "
                "while indexed vectors exist. Refusing to purge every document."
            )

        if not authoritative_document_ids and not indexed_document_ids:
            return ReconciliationResult(
                tenant_id=self.tenant_id,
                orphaned_documents_removed=[],
                orphaned_removal_failed=[],
                orphaned_documents_would_remove=[],
                missing_documents_flagged=[],
                total_active_vectors_scanned=0,
                status=ReconStatus.DRY_RUN if dry_run else ReconStatus.SUCCESS,
            )

        orphaned_ids = indexed_document_ids - authoritative_document_ids
        missing_ids = authoritative_document_ids - indexed_document_ids

        logger.info(
            "Reconciliation analysis for tenant '%s': %d orphan(s), %d missing.",
            self.tenant_id,
            len(orphaned_ids),
            len(missing_ids),
        )

        if dry_run:
            return ReconciliationResult(
                tenant_id=self.tenant_id,
                orphaned_documents_removed=[],
                orphaned_removal_failed=[],
                orphaned_documents_would_remove=list(orphaned_ids),
                missing_documents_flagged=list(missing_ids),
                total_active_vectors_scanned=len(indexed_document_ids),
                status=ReconStatus.DRY_RUN,
            )

        purged, failed = await self._purge_in_batches(orphaned_ids)

        status = ReconStatus.SUCCESS if not failed else ReconStatus.PARTIAL_FAILURE
        return ReconciliationResult(
            tenant_id=self.tenant_id,
            orphaned_documents_removed=purged,
            orphaned_removal_failed=failed,
            orphaned_documents_would_remove=[],
            missing_documents_flagged=list(missing_ids),
            total_active_vectors_scanned=len(indexed_document_ids),
            status=status,
        )

    async def _fetch_indexed_document_ids(self) -> set[str]:
        indexed: set[str] = set()
        try:
            async for page in self.vector_store.list_document_ids_paginated(
                page_size=self.page_size
            ):
                indexed.update(page)
        except Exception as exc:
            logger.error(
                "Failed to retrieve indexed document IDs for tenant '%s': %s",
                self.tenant_id,
                exc,
            )
            raise ReconciliationUnavailableError(
                "Aborting reconciliation: index metadata unreachable."
            ) from exc
        return indexed

    async def _purge_in_batches(
        self, orphaned_ids: set[str]
    ) -> tuple[list[str], list[str]]:
        purged: list[str] = []
        failed: list[str] = []

        orphaned_list = list(orphaned_ids)
        for i in range(0, len(orphaned_list), self.batch_size):
            batch = orphaned_list[i : i + self.batch_size]
            tasks = [self._purge_document(doc_id) for doc_id in batch]
            results = await asyncio.gather(*tasks, return_exceptions=True)

            batch_purged = sum(1 for r in results if not isinstance(r, Exception))
            logger.debug(
                "Batch %d–%d for tenant '%s': purged %d/%d.",
                i,
                i + len(batch),
                self.tenant_id,
                batch_purged,
                len(batch),
            )

            for doc_id, result in zip(batch, results):
                if isinstance(result, Exception):
                    logger.error(
                        "Failed to purge orphaned vectors for document '%s' (tenant '%s'): %s",
                        doc_id,
                        self.tenant_id,
                        result,
                    )
                    failed.append(doc_id)
                else:
                    purged.append(doc_id)

        return purged, failed

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        reraise=True,
    )
    async def _purge_document(self, document_id: str) -> None:
        async with self._deletion_semaphore:
            logger.debug(
                "Purging vectors for document '%s' (tenant '%s').",
                document_id,
                self.tenant_id,
            )
            await self.vector_store.delete_by_document_id_async(document_id)

class DocumentReconciliationService:
    """Reconcile the durable document registry with Pinecone vectors.

    The registry is the source of truth for a tenant. Vectors belonging to
    documents that are not `ready` are purged as orphans. Ready documents
    whose vectors disappeared are marked `failed` so they can be retried or
    removed. An empty ready set with non-empty vectors aborts instead of
    deleting the whole namespace.
    """

    def __init__(
        self,
        repository: DocumentRepository,
        vector_store: VectorStoreService,
        *,
        batch_size: int = _DEFAULT_BATCH_SIZE,
        max_concurrent_deletes: int = _DEFAULT_MAX_CONCURRENT_DELETES,
        page_size: int = _DEFAULT_PAGE_SIZE,
    ) -> None:
        self.repository = repository
        self.vector_store = vector_store
        self.batch_size = batch_size
        self.max_concurrent_deletes = max_concurrent_deletes
        self.page_size = page_size

    async def reconcile_tenant(
        self,
        tenant_id: str,
        *,
        dry_run: bool = False,
    ) -> RegistryReconciliationResult:
        if tenant_id != self.vector_store.tenant_id:
            raise ReconciliationError(
                "Tenant mismatch between registry request and vector store."
            )

        records = await self.repository.list_for_tenant(tenant_id)
        processing_ids = [
            record.document_id
            for record in records
            if record.status == DocumentStatus.PROCESSING
        ]

        interrupted: list[str] = []
        if processing_ids and not dry_run:
            await self.repository.fail_all_processing(
                "Ingestion interrupted before reconciliation.",
                tenant_id=tenant_id,
            )
            interrupted = processing_ids

        authoritative = {
            record.document_id
            for record in records
            if record.status == DocumentStatus.READY
        }

        vector_service = VectorReconciliationService(
            self.vector_store,
            batch_size=self.batch_size,
            max_concurrent_deletes=self.max_concurrent_deletes,
            page_size=self.page_size,
        )
        result = await vector_service.reconcile_tenant(
            authoritative,
            dry_run=dry_run,
            allow_empty_authoritative=bool(records),
        )

        flagged = list(result["missing_documents_flagged"])
        if not dry_run:
            newly_flagged: list[str] = []
            for document_id in result["missing_documents_flagged"]:
                updated = await self.repository.flag_ready_as_failed(
                    tenant_id,
                    document_id,
                    "Vector data missing during reconciliation.",
                )
                if updated:
                    newly_flagged.append(document_id)
            flagged = newly_flagged

        return RegistryReconciliationResult(
            tenant_id=tenant_id,
            orphaned_documents_removed=result["orphaned_documents_removed"],
            orphaned_removal_failed=result["orphaned_removal_failed"],
            orphaned_documents_would_remove=result[
                "orphaned_documents_would_remove"
            ],
            missing_documents_flagged=flagged,
            total_active_vectors_scanned=result["total_active_vectors_scanned"],
            status=result["status"],
            interrupted_documents_failed=interrupted,
        )
