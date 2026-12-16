from __future__ import annotations

import asyncio
import io
import logging
from collections.abc import Callable

from fastapi import UploadFile

from app.repositories.documents import (
    DocumentRecord,
    DocumentRegistryError,
    DocumentRepository,
)
from app.services.cache import AnswerCache
from app.services.vector_store import VectorStoreService
from app.tasks.ingestion import DocumentIngestionService, IngestionError

logger = logging.getLogger(__name__)


def _default_vector_store_factory(tenant_id: str) -> VectorStoreService:
    return VectorStoreService(tenant_id=tenant_id)


def _format_error(exc: Exception) -> str:
    message = str(exc).strip() or exc.__class__.__name__
    return message[:500]


def _upload_from_record(record: DocumentRecord) -> UploadFile:
    return UploadFile(
        filename=record.filename or f"{record.document_id}.bin",
        file=io.BytesIO(record.content or b""),
        headers={"content-type": record.content_type or "application/octet-stream"},
    )


class DocumentIngestionWorker:
    """Persistent-queue worker that drives the document status state machine.

    Jobs are durable because the payload and `pending` status live in the
    registry database. On startup, pending rows are re-enqueued and rows left
    in `processing` by a previous process are marked failed for reconciliation.
    """

    def __init__(
        self,
        repository: DocumentRepository,
        answer_cache: AnswerCache,
        vector_store_factory: Callable[[str], VectorStoreService] | None = None,
        concurrency: int = 2,
    ) -> None:
        if concurrency < 1:
            raise ValueError("concurrency must be at least 1.")
        self.repository = repository
        self.answer_cache = answer_cache
        self.vector_store_factory = (
            vector_store_factory or _default_vector_store_factory
        )
        self.concurrency = concurrency
        self._queue: asyncio.Queue[
            tuple[str, str, VectorStoreService | None]
        ] = asyncio.Queue()
        self._tasks: list[asyncio.Task[None]] = []
        self._started = False

    @property
    def started(self) -> bool:
        return self._started

    async def start(self) -> None:
        if self._started:
            return

        failed = await self.repository.fail_all_processing(
            "Ingestion interrupted by process restart."
        )
        if failed:
            logger.warning(
                "Marked %d interrupted document ingestion(s) as failed on startup.",
                failed,
            )

        self._started = True
        self._tasks = [
            asyncio.create_task(
                self._worker_loop(), name=f"document-ingestion-worker-{i}"
            )
            for i in range(self.concurrency)
        ]

        for record in await self.repository.list_pending():
            await self._queue.put((record.tenant_id, record.document_id, None))

        logger.info(
            "Document ingestion worker started with %d task(s).", self.concurrency
        )

    async def stop(self) -> None:
        if not self._started:
            return

        self._started = False
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

        while not self._queue.empty():
            try:
                self._queue.get_nowait()
                self._queue.task_done()
            except asyncio.QueueEmpty:
                break

        try:
            failed = await self.repository.fail_all_processing(
                "Ingestion interrupted by shutdown."
            )
            if failed:
                logger.warning(
                    "Marked %d in-flight document ingestion(s) as failed on shutdown.",
                    failed,
                )
        except DocumentRegistryError:
            logger.exception("Could not mark in-flight documents failed on shutdown.")

        logger.info("Document ingestion worker stopped.")

    async def enqueue(
        self,
        tenant_id: str,
        document_id: str,
        *,
        vector_store: VectorStoreService | None = None,
    ) -> None:
        await self._queue.put((tenant_id, document_id, vector_store))

    async def wait_until_idle(self) -> None:
        """Wait until every queued job has finished (success or failure)."""
        await self._queue.join()

    async def _worker_loop(self) -> None:
        while True:
            tenant_id, document_id, vector_store = await self._queue.get()
            try:
                await self.process_document(
                    tenant_id, document_id, vector_store=vector_store
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "Unhandled error while processing document '%s' (tenant '%s')",
                    document_id,
                    tenant_id,
                )
            finally:
                self._queue.task_done()

    async def process_document(
        self,
        tenant_id: str,
        document_id: str,
        *,
        vector_store: VectorStoreService | None = None,
    ) -> None:
        claimed = await self.repository.claim_pending(tenant_id, document_id)
        if not claimed:
            return

        record = await self.repository.get(tenant_id, document_id, include_content=True)
        if record is None:
            return

        try:
            if vector_store is None:
                vector_store = self.vector_store_factory(tenant_id)
            ingestion = DocumentIngestionService(vector_store=vector_store)

            if record.source_type == "upload":
                if record.content is None:
                    raise IngestionError(
                        "Stored upload content is missing; please re-upload the file."
                    )
                result = await ingestion.ingest_file(
                    _upload_from_record(record),
                    record.document_id,
                    title=record.title,
                )
            else:
                if record.content is None:
                    raise IngestionError("Stored text content is missing.")
                text = record.content.decode("utf-8", errors="replace")
                title = record.title or record.filename or record.document_id
                result = await ingestion.ingest_text(
                    record.document_id, title, text
                )
        except Exception as exc:
            await self._best_effort_cleanup(vector_store, document_id)
            await self._record_failure(record, exc)
            return

        try:
            updated = await self.repository.mark_ready(
                tenant_id, document_id, int(result["total_chunks"])
            )
        except Exception as exc:
            await self._best_effort_cleanup(vector_store, document_id)
            await self._record_failure(record, exc)
            return

        if not updated:
            logger.warning(
                "Document '%s' (tenant '%s') left processing state before completion; "
                "removing its vectors.",
                document_id,
                tenant_id,
            )
            await self._best_effort_cleanup(vector_store, document_id)
            await self.answer_cache.invalidate(tenant_id)
            return

        await self.answer_cache.invalidate(tenant_id)
        logger.info(
            "Document ingestion ready | tenant=%s doc_id=%s chunks=%s",
            tenant_id,
            document_id,
            result["total_chunks"],
        )

    async def _record_failure(self, record: DocumentRecord, exc: Exception) -> None:
        error = _format_error(exc)
        logger.error(
            "Document ingestion failed | tenant=%s doc_id=%s error=%s",
            record.tenant_id,
            record.document_id,
            error,
            exc_info=True,
        )
        try:
            await self.repository.mark_failed(
                record.tenant_id, record.document_id, error
            )
        except DocumentRegistryError:
            logger.critical(
                "Could not mark document '%s' failed in the registry.",
                record.document_id,
                exc_info=True,
            )
        await self.answer_cache.invalidate(record.tenant_id)

    async def _best_effort_cleanup(
        self, vector_store: VectorStoreService | None, document_id: str
    ) -> None:
        if vector_store is None:
            return
        try:
            await vector_store.delete_by_document_id_async(document_id)
        except Exception:
            logger.critical(
                "Cleanup of vectors for document '%s' failed; reconciliation needed.",
                document_id,
                exc_info=True,
            )
