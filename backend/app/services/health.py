from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.core.config import settings
from app.services import vector_store

logger = logging.getLogger(__name__)


async def check_redis(redis_client: Any) -> str:
    try:
        await asyncio.wait_for(
            redis_client.ping(),
            timeout=settings.HEALTH_CHECK_TIMEOUT_SECONDS,
        )
        return "ok"
    except Exception as exc:
        logger.error("Readiness check failed: Redis unreachable: %s", exc)
        return "unreachable"


def _probe_pinecone() -> None:
    service = vector_store.VectorStoreService(tenant_id="readiness-probe")
    service._index.describe_index_stats()


async def check_pinecone() -> str:
    api_key = settings.PINECONE_API_KEY.get_secret_value().strip()
    if not api_key:
        logger.error("Readiness check failed: Pinecone API key is not configured.")
        return "misconfigured"
    try:
        await asyncio.wait_for(
            asyncio.to_thread(_probe_pinecone),
            timeout=settings.HEALTH_CHECK_TIMEOUT_SECONDS,
        )
        return "ok"
    except Exception as exc:
        logger.error("Readiness check failed: Pinecone unavailable: %s", exc)
        return "unavailable"


def check_groq() -> str:
    api_key = settings.GROQ_API_KEY.get_secret_value().strip()
    if not api_key:
        logger.error("Readiness check failed: Groq API key is not configured.")
        return "misconfigured"
    return "ok"


async def collect_readiness(redis_client: Any) -> dict[str, str]:
    redis_status, pinecone_status = await asyncio.gather(
        check_redis(redis_client),
        check_pinecone(),
    )
    groq_status = check_groq()
    healthy = (
        redis_status == "ok"
        and pinecone_status == "ok"
        and groq_status == "ok"
    )
    return {
        "status": "ok" if healthy else "degraded",
        "redis": redis_status,
        "pinecone": pinecone_status,
        "groq": groq_status,
    }
