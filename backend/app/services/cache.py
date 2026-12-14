from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import Final

from redis.asyncio import Redis

logger = logging.getLogger(__name__)

ANSWER_CACHE_TTL_SECONDS: Final[int] = 3600
# The corpus version only has to outlive any answer cache entry. Keeping it
# longer avoids resetting the version (and accidentally re-enabling old keys)
# during quiet periods.
CORPUS_VERSION_TTL_SECONDS: Final[int] = 30 * 24 * 60 * 60

_CACHE_PREFIX: Final[str] = "chat"
_CORPUS_VERSION_PREFIX: Final[str] = "corpus_version"


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class SingleFlight:
    """Collapse concurrent identical requests inside one API process.

    The first caller for a key does the expensive work (embedding, retrieval,
    generation). Other callers wait for it to finish, then re-check the cache.
    This is intentionally process-local: a multi-instance deployment needs a
    distributed lock or an in-flight marker for cross-instance deduplication.
    """

    def __init__(self) -> None:
        self._guard = asyncio.Lock()
        self._locks: dict[str, asyncio.Lock] = {}
        self._refcounts: dict[str, int] = {}

    @asynccontextmanager
    async def acquire(self, key: str) -> AsyncIterator[None]:
        async with self._guard:
            lock = self._locks.get(key)
            if lock is None:
                lock = asyncio.Lock()
                self._locks[key] = lock
            self._refcounts[key] = self._refcounts.get(key, 0) + 1

        try:
            async with lock:
                yield
        finally:
            async with self._guard:
                remaining = self._refcounts.get(key, 1) - 1
                if remaining <= 0:
                    self._refcounts.pop(key, None)
                    self._locks.pop(key, None)
                else:
                    self._refcounts[key] = remaining


@dataclass(frozen=True)
class CacheLookup:
    """Result of a cache lookup.

    ``corpus_version`` is returned even on a miss so the caller can write the
    generated answer back under the version it actually retrieved against.
    """

    answer: str | None
    corpus_version: str | None


class AnswerCache:
    """Tenant-scoped answer cache with corpus/model/prompt versioning.

    Key shape:
        chat:{sha256(tenant)}:{corpus_version}:{model}:{prompt_version}:{sha256(question)}

    The corpus version is rotated on every successful (or partially successful)
    document mutation. Old entries become unreachable immediately and expire
    naturally, so no SCAN/KEYS invalidation is required.

    All Redis failures are treated as cache misses/no-ops. Cache availability
    must never turn a successful generation into a 5xx response.
    """

    def __init__(
        self,
        redis: Redis,
        single_flight: SingleFlight,
        *,
        model: str,
        prompt_version: str,
    ) -> None:
        self._redis = redis
        self._single_flight = single_flight
        self._model = model
        self._prompt_version = prompt_version

    @staticmethod
    def _tenant_digest(tenant_id: str) -> str:
        return _digest(tenant_id)

    @classmethod
    def _corpus_version_key(cls, tenant_id: str) -> str:
        return f"{_CORPUS_VERSION_PREFIX}:{cls._tenant_digest(tenant_id)}"

    def _answer_key(self, tenant_id: str, corpus_version: str, question: str) -> str:
        return (
            f"{_CACHE_PREFIX}:{self._tenant_digest(tenant_id)}:"
            f"{corpus_version}:{self._model}:{self._prompt_version}:"
            f"{_digest(question)}"
        )

    @staticmethod
    def _decode(value: str | bytes) -> str:
        return value.decode("utf-8") if isinstance(value, bytes) else value

    async def _get_corpus_version(self, tenant_id: str) -> str | None:
        key = self._corpus_version_key(tenant_id)
        try:
            version = await self._redis.get(key)
            if version:
                return self._decode(version)

            candidate = uuid.uuid4().hex
            created = await self._redis.set(
                key, candidate, nx=True, ex=CORPUS_VERSION_TTL_SECONDS
            )
            if created:
                return candidate

            # Another request won the initialisation race.
            version = await self._redis.get(key)
            return self._decode(version) if version else None
        except Exception:
            logger.warning(
                "Redis unavailable while resolving corpus version for tenant '%s'; "
                "answer cache is bypassed for this request.",
                tenant_id,
                exc_info=True,
            )
            return None

    async def lookup(self, tenant_id: str, question: str) -> CacheLookup:
        version = await self._get_corpus_version(tenant_id)
        if version is None:
            return CacheLookup(answer=None, corpus_version=None)

        key = self._answer_key(tenant_id, version, question)
        try:
            value = await self._redis.get(key)
        except Exception:
            logger.warning(
                "Redis read failed for tenant '%s'; treating answer cache as a miss.",
                tenant_id,
                exc_info=True,
            )
            return CacheLookup(answer=None, corpus_version=version)

        return CacheLookup(
            answer=self._decode(value) if value is not None else None,
            corpus_version=version,
        )

    async def get(self, tenant_id: str, question: str) -> str | None:
        return (await self.lookup(tenant_id, question)).answer

    async def set(
        self,
        tenant_id: str,
        question: str,
        answer: str,
        *,
        corpus_version: str | None = None,
    ) -> None:
        if corpus_version is None:
            corpus_version = await self._get_corpus_version(tenant_id)
            if corpus_version is None:
                return
        else:
            # Do not attach an answer generated against corpus V1 to corpus V2
            # when a document mutation happened while generation was running.
            current_version = await self._get_corpus_version(tenant_id)
            if current_version is None:
                logger.warning(
                    "Skipping answer cache write for tenant '%s': corpus version "
                    "is unavailable.",
                    tenant_id,
                )
                return
            if current_version != corpus_version:
                logger.info(
                    "Skipping answer cache write for tenant '%s': corpus version "
                    "changed during generation.",
                    tenant_id,
                )
                return

        key = self._answer_key(tenant_id, corpus_version, question)
        try:
            await self._redis.setex(key, ANSWER_CACHE_TTL_SECONDS, answer)
        except Exception:
            logger.warning(
                "Redis write failed for tenant '%s'; returning the generated "
                "answer without caching it.",
                tenant_id,
                exc_info=True,
            )

    async def invalidate(self, tenant_id: str) -> None:
        """Move a tenant to a new corpus version.

        Best-effort: a document mutation must not fail because Redis is down.
        If invalidation fails, stale entries remain until their TTL expires;
        the error is logged so it can be alerted on.
        """
        key = self._corpus_version_key(tenant_id)
        try:
            await self._redis.set(
                key, uuid.uuid4().hex, ex=CORPUS_VERSION_TTL_SECONDS
            )
        except Exception:
            logger.error(
                "Failed to invalidate answer cache for tenant '%s'; stale "
                "answers may be served until the answer cache TTL expires.",
                tenant_id,
                exc_info=True,
            )

    def single_flight(
        self, tenant_id: str, question: str
    ) -> AbstractAsyncContextManager[None]:
        key = (
            f"{_CACHE_PREFIX}:singleflight:{self._tenant_digest(tenant_id)}:"
            f"{_digest(question)}"
        )
        return self._single_flight.acquire(key)
