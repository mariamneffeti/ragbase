from __future__ import annotations

import functools
import logging
import sqlite3
from contextlib import contextmanager
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, TypeVar

import anyio

logger = logging.getLogger(__name__)

_MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"

T = TypeVar("T")


class DocumentRegistryError(Exception):
    """Raised when the durable document registry cannot be read or written."""


class DocumentStatus(str, Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class DocumentRecord:
    document_id: str
    tenant_id: str
    filename: str | None
    title: str | None
    content_hash: str | None
    status: DocumentStatus
    chunk_count: int
    error: str | None
    source_type: str
    content_type: str | None
    content: bytes | None
    attempts: int
    created_at: datetime
    updated_at: datetime


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.isoformat()


def _parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _row_to_record(row: sqlite3.Row) -> DocumentRecord:
    content: bytes | None = None
    if "content" in row.keys():
        raw_content = row["content"]
        if isinstance(raw_content, memoryview):
            content = bytes(raw_content)
        else:
            content = raw_content

    return DocumentRecord(
        document_id=row["document_id"],
        tenant_id=row["tenant_id"],
        filename=row["filename"],
        title=row["title"],
        content_hash=row["content_hash"],
        status=DocumentStatus(row["status"]),
        chunk_count=int(row["chunk_count"]),
        error=row["error"],
        source_type=row["source_type"],
        content_type=row["content_type"],
        content=content,
        attempts=int(row["attempts"]),
        created_at=_parse_iso(row["created_at"]),
        updated_at=_parse_iso(row["updated_at"]),
    )


_DOCUMENT_COLUMNS = (
    "document_id, tenant_id, filename, title, content_hash, status, "
    "chunk_count, error, source_type, content_type, content, attempts, "
    "created_at, updated_at"
)

_DOCUMENT_COLUMNS_WITHOUT_CONTENT = (
    "document_id, tenant_id, filename, title, content_hash, status, "
    "chunk_count, error, source_type, content_type, attempts, "
    "created_at, updated_at"
)


class DocumentRepository:
    """SQLite-backed durable registry and ingestion queue.

    The database is intentionally accessed through short-lived connections and
    `anyio.to_thread` so blocking sqlite calls never run on the event loop. The
    schema is managed by versioned SQL files in `backend/migrations/`.
    """

    def __init__(
        self,
        db_path: str | Path,
        migrations_dir: str | Path | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.migrations_dir = (
            Path(migrations_dir) if migrations_dir is not None else _MIGRATIONS_DIR
        )

    # ── Connection / migrations ─────────────────────────────────────────

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _initialize_sync(self) -> None:
        with self._connection() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
            applied = {
                row["version"]
                for row in conn.execute("SELECT version FROM schema_migrations")
            }

            for migration_path in sorted(self.migrations_dir.glob("*.sql")):
                version = migration_path.stem
                if version in applied:
                    continue

                sql = migration_path.read_text(encoding="utf-8")
                conn.executescript(sql)
                conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (version, _iso(_utcnow())),
                )
                logger.info(
                    "Applied document registry migration %s from %s.",
                    version,
                    migration_path,
                )

    async def initialize(self) -> None:
        await self._call(self._initialize_sync)

    async def _call(self, func: Callable[..., T], *args: Any) -> T:
        try:
            return await anyio.to_thread.run_sync(functools.partial(func, *args))
        except sqlite3.Error as exc:
            logger.error("Document registry operation failed: %s", exc, exc_info=True)
            raise DocumentRegistryError(
                f"Document registry operation failed: {exc}"
            ) from exc

    # ── Create / read ───────────────────────────────────────────────────

    def _create_sync(
        self,
        document_id: str,
        tenant_id: str,
        filename: str | None,
        title: str | None,
        content_hash: str | None,
        source_type: str,
        content_type: str | None,
        content: bytes | None,
    ) -> DocumentRecord:
        now = _utcnow()
        now_iso = _iso(now)
        with self._connection() as conn:
            conn.execute(
                "INSERT INTO documents ("
                "id, document_id, tenant_id, filename, title, content_hash, status, "
                "chunk_count, error, source_type, content_type, content, attempts, "
                "created_at, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, ?, ?, 0, ?, ?)",
                (
                    document_id,
                    document_id,
                    tenant_id,
                    filename,
                    title,
                    content_hash,
                    DocumentStatus.PENDING.value,
                    source_type,
                    content_type,
                    content,
                    now_iso,
                    now_iso,
                ),
            )
            row = conn.execute(
                f"SELECT {_DOCUMENT_COLUMNS} FROM documents WHERE document_id = ?",
                (document_id,),
            ).fetchone()
        assert row is not None
        return _row_to_record(row)

    async def create(
        self,
        document_id: str,
        tenant_id: str,
        *,
        filename: str | None = None,
        title: str | None = None,
        content_hash: str | None = None,
        source_type: str = "upload",
        content_type: str | None = None,
        content: bytes | None = None,
    ) -> DocumentRecord:
        return await self._call(
            self._create_sync,
            document_id,
            tenant_id,
            filename,
            title,
            content_hash,
            source_type,
            content_type,
            content,
        )

    def _get_sync(
        self, tenant_id: str, document_id: str, include_content: bool
    ) -> DocumentRecord | None:
        columns = (
            _DOCUMENT_COLUMNS if include_content else _DOCUMENT_COLUMNS_WITHOUT_CONTENT
        )
        with self._connection() as conn:
            row = conn.execute(
                f"SELECT {columns} FROM documents "
                "WHERE tenant_id = ? AND document_id = ?",
                (tenant_id, document_id),
            ).fetchone()
        return _row_to_record(row) if row is not None else None

    async def get(
        self,
        tenant_id: str,
        document_id: str,
        *,
        include_content: bool = True,
    ) -> DocumentRecord | None:
        return await self._call(
            self._get_sync, tenant_id, document_id, include_content
        )

    def _list_for_tenant_sync(self, tenant_id: str) -> list[DocumentRecord]:
        with self._connection() as conn:
            rows = conn.execute(
                f"SELECT {_DOCUMENT_COLUMNS_WITHOUT_CONTENT} FROM documents "
                "WHERE tenant_id = ? ORDER BY created_at DESC, document_id DESC",
                (tenant_id,),
            ).fetchall()
        return [_row_to_record(row) for row in rows]

    async def list_for_tenant(self, tenant_id: str) -> list[DocumentRecord]:
        return await self._call(self._list_for_tenant_sync, tenant_id)

    def _list_pending_sync(self) -> list[DocumentRecord]:
        with self._connection() as conn:
            rows = conn.execute(
                f"SELECT {_DOCUMENT_COLUMNS} FROM documents "
                "WHERE status = ? ORDER BY created_at ASC",
                (DocumentStatus.PENDING.value,),
            ).fetchall()
        return [_row_to_record(row) for row in rows]

    async def list_pending(self) -> list[DocumentRecord]:
        return await self._call(self._list_pending_sync)

    # ── State transitions ───────────────────────────────────────────────

    def _claim_pending_sync(self, tenant_id: str, document_id: str) -> bool:
        now_iso = _iso(_utcnow())
        with self._connection() as conn:
            cursor = conn.execute(
                "UPDATE documents SET status = ?, attempts = attempts + 1, "
                "error = NULL, updated_at = ? "
                "WHERE tenant_id = ? AND document_id = ? AND status = ?",
                (
                    DocumentStatus.PROCESSING.value,
                    now_iso,
                    tenant_id,
                    document_id,
                    DocumentStatus.PENDING.value,
                ),
            )
        return cursor.rowcount == 1

    async def claim_pending(self, tenant_id: str, document_id: str) -> bool:
        return await self._call(self._claim_pending_sync, tenant_id, document_id)

    def _mark_ready_sync(
        self, tenant_id: str, document_id: str, chunk_count: int
    ) -> bool:
        now_iso = _iso(_utcnow())
        with self._connection() as conn:
            cursor = conn.execute(
                "UPDATE documents SET status = ?, chunk_count = ?, error = NULL, "
                "content = NULL, updated_at = ? "
                "WHERE tenant_id = ? AND document_id = ? AND status = ?",
                (
                    DocumentStatus.READY.value,
                    chunk_count,
                    now_iso,
                    tenant_id,
                    document_id,
                    DocumentStatus.PROCESSING.value,
                ),
            )
        return cursor.rowcount == 1

    async def mark_ready(
        self, tenant_id: str, document_id: str, chunk_count: int
    ) -> bool:
        return await self._call(
            self._mark_ready_sync, tenant_id, document_id, chunk_count
        )

    def _mark_failed_sync(
        self, tenant_id: str, document_id: str, error: str
    ) -> bool:
        now_iso = _iso(_utcnow())
        with self._connection() as conn:
            cursor = conn.execute(
                "UPDATE documents SET status = ?, error = ?, updated_at = ? "
                "WHERE tenant_id = ? AND document_id = ? AND status IN (?, ?)",
                (
                    DocumentStatus.FAILED.value,
                    error,
                    now_iso,
                    tenant_id,
                    document_id,
                    DocumentStatus.PENDING.value,
                    DocumentStatus.PROCESSING.value,
                ),
            )
        return cursor.rowcount == 1

    async def mark_failed(
        self, tenant_id: str, document_id: str, error: str
    ) -> bool:
        return await self._call(
            self._mark_failed_sync, tenant_id, document_id, error
        )

    def _flag_ready_as_failed_sync(
        self, tenant_id: str, document_id: str, error: str
    ) -> bool:
        now_iso = _iso(_utcnow())
        with self._connection() as conn:
            cursor = conn.execute(
                "UPDATE documents SET status = ?, error = ?, updated_at = ? "
                "WHERE tenant_id = ? AND document_id = ? AND status = ?",
                (
                    DocumentStatus.FAILED.value,
                    error,
                    now_iso,
                    tenant_id,
                    document_id,
                    DocumentStatus.READY.value,
                ),
            )
        return cursor.rowcount == 1

    async def flag_ready_as_failed(
        self, tenant_id: str, document_id: str, error: str
    ) -> bool:
        return await self._call(
            self._flag_ready_as_failed_sync, tenant_id, document_id, error
        )

    def _reset_failed_to_pending_sync(
        self, tenant_id: str, document_id: str
    ) -> bool:
        now_iso = _iso(_utcnow())
        with self._connection() as conn:
            cursor = conn.execute(
                "UPDATE documents SET status = ?, chunk_count = 0, error = NULL, "
                "updated_at = ? "
                "WHERE tenant_id = ? AND document_id = ? AND status = ?",
                (
                    DocumentStatus.PENDING.value,
                    now_iso,
                    tenant_id,
                    document_id,
                    DocumentStatus.FAILED.value,
                ),
            )
        return cursor.rowcount == 1

    async def reset_failed_to_pending(
        self, tenant_id: str, document_id: str
    ) -> bool:
        return await self._call(
            self._reset_failed_to_pending_sync, tenant_id, document_id
        )

    def _delete_sync(self, tenant_id: str, document_id: str) -> bool:
        with self._connection() as conn:
            cursor = conn.execute(
                "DELETE FROM documents WHERE tenant_id = ? AND document_id = ?",
                (tenant_id, document_id),
            )
        return cursor.rowcount == 1

    async def delete(self, tenant_id: str, document_id: str) -> bool:
        return await self._call(self._delete_sync, tenant_id, document_id)

    # ── Recovery helpers ───────────────────────────────────────────────

    def _fail_all_processing_sync(
        self, tenant_id: str | None, error: str
    ) -> int:
        now_iso = _iso(_utcnow())
        params: list[Any] = [
            DocumentStatus.FAILED.value,
            error,
            now_iso,
            DocumentStatus.PROCESSING.value,
        ]
        clause = "status = ?"
        if tenant_id is not None:
            clause += " AND tenant_id = ?"
            params.append(tenant_id)

        with self._connection() as conn:
            cursor = conn.execute(
                f"UPDATE documents SET status = ?, error = ?, updated_at = ? "
                f"WHERE {clause}",
                tuple(params),
            )
        return cursor.rowcount

    async def fail_all_processing(
        self, error: str, *, tenant_id: str | None = None
    ) -> int:
        return await self._call(
            self._fail_all_processing_sync, tenant_id, error
        )

    def _fail_stale_processing_sync(
        self,
        tenant_id: str | None,
        max_age_seconds: int,
        error: str,
    ) -> int:
        now = _utcnow()
        threshold = _iso(now - timedelta(seconds=max(0, max_age_seconds)))
        params: list[Any] = [
            DocumentStatus.FAILED.value,
            error,
            _iso(now),
            DocumentStatus.PROCESSING.value,
            threshold,
        ]
        clause = "status = ? AND updated_at <= ?"
        if tenant_id is not None:
            clause += " AND tenant_id = ?"
            params.append(tenant_id)

        with self._connection() as conn:
            cursor = conn.execute(
                f"UPDATE documents SET status = ?, error = ?, updated_at = ? "
                f"WHERE {clause}",
                tuple(params),
            )
        return cursor.rowcount

    async def fail_stale_processing(
        self,
        max_age_seconds: int,
        error: str,
        *,
        tenant_id: str | None = None,
    ) -> int:
        return await self._call(
            self._fail_stale_processing_sync,
            tenant_id,
            max_age_seconds,
            error,
        )
