from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from app.services.cache import AnswerCache, SingleFlight


def _cache(redis, *, model: str = "model-a", prompt_version: str = "prompt-a") -> AnswerCache:
    return AnswerCache(
        redis,
        SingleFlight(),
        model=model,
        prompt_version=prompt_version,
    )


@pytest.mark.asyncio
async def test_answer_cache_round_trip(fake_redis):
    cache = _cache(fake_redis)

    await cache.set("tenant-1", "question", "answer")

    assert await cache.get("tenant-1", "question") == "answer"


@pytest.mark.asyncio
async def test_cache_is_separated_by_tenant(fake_redis):
    cache = _cache(fake_redis)

    await cache.set("tenant-a", "question", "answer-a")

    assert await cache.get("tenant-b", "question") is None


@pytest.mark.asyncio
async def test_tenant_and_question_delimiters_do_not_collide(fake_redis):
    cache = _cache(fake_redis)

    await cache.set("tenant:a", "question", "answer-a")

    assert await cache.get("tenant", "a:question") is None
    assert await cache.get("tenant:a", "question") == "answer-a"
    assert await cache.get("tenant:a", "other-question") is None


@pytest.mark.asyncio
async def test_cache_key_includes_model_and_prompt_version(fake_redis):
    cache_a = _cache(fake_redis, model="model-a", prompt_version="prompt-a")
    cache_b = _cache(fake_redis, model="model-b", prompt_version="prompt-a")
    cache_c = _cache(fake_redis, model="model-a", prompt_version="prompt-b")

    await cache_a.set("tenant-1", "question", "answer")

    assert await cache_a.get("tenant-1", "question") == "answer"
    assert await cache_b.get("tenant-1", "question") is None
    assert await cache_c.get("tenant-1", "question") is None


@pytest.mark.asyncio
async def test_invalidate_rotates_corpus_version(fake_redis):
    cache = _cache(fake_redis)
    await cache.set("tenant-1", "question", "answer")
    assert await cache.get("tenant-1", "question") == "answer"

    await cache.invalidate("tenant-1")

    assert await cache.get("tenant-1", "question") is None


@pytest.mark.asyncio
async def test_set_skips_when_corpus_changes_during_generation(fake_redis):
    cache = _cache(fake_redis)

    lookup = await cache.lookup("tenant-1", "question")
    assert lookup.answer is None
    assert lookup.corpus_version is not None

    await cache.invalidate("tenant-1")
    await cache.set(
        "tenant-1",
        "question",
        "answer generated against the old corpus",
        corpus_version=lookup.corpus_version,
    )

    assert await cache.get("tenant-1", "question") is None


@pytest.mark.asyncio
async def test_read_failure_is_a_cache_miss():
    redis = AsyncMock()
    redis.get.side_effect = RuntimeError("redis down")
    redis.set.side_effect = RuntimeError("redis down")
    cache = _cache(redis)

    assert await cache.get("tenant-1", "question") is None


@pytest.mark.asyncio
async def test_write_failure_does_not_raise():
    redis = AsyncMock()
    redis.get.return_value = "version-1"
    redis.set.return_value = True
    redis.setex.side_effect = RuntimeError("redis down")
    cache = _cache(redis)

    await cache.set("tenant-1", "question", "answer")


@pytest.mark.asyncio
async def test_invalidate_failure_does_not_raise():
    redis = AsyncMock()
    redis.set.side_effect = RuntimeError("redis down")
    cache = _cache(redis)

    await cache.invalidate("tenant-1")
