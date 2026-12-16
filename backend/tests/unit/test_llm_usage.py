from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.services.llm import LLMGenerationResult, LLMService


def _service() -> LLMService:
    service = LLMService.__new__(LLMService)
    service.model = "test-model"
    service.client = SimpleNamespace()
    service._count_tokens = lambda text: 1  # type: ignore[method-assign]
    return service


@pytest.mark.asyncio
async def test_generation_with_usage_returns_answer_and_token_counts():
    completion = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="  Grounded answer.  "))],
        usage=SimpleNamespace(
            prompt_tokens=120,
            completion_tokens=30,
            total_tokens=150,
        ),
    )
    service = _service()

    with patch.object(
        service, "_generate_with_retry", new=AsyncMock(return_value=completion)
    ):
        result = await service.generate_rag_response_with_usage(
            query="What is X?",
            context_matches=[
                {"metadata": {"title": "Doc", "text": "X is grounded."}}
            ],
        )

    assert isinstance(result, LLMGenerationResult)
    assert result.answer == "Grounded answer."
    assert result.prompt_tokens == 120
    assert result.completion_tokens == 30
    assert result.total_tokens == 150


@pytest.mark.asyncio
async def test_generate_rag_response_still_returns_plain_string():
    service = _service()
    with patch.object(
        service,
        "generate_rag_response_with_usage",
        new=AsyncMock(
            return_value=LLMGenerationResult(
                answer="Answer.", prompt_tokens=1, completion_tokens=1, total_tokens=2
            )
        ),
    ):
        answer = await service.generate_rag_response(
            query="What is X?", context_matches=[]
        )

    assert answer == "Answer."


@pytest.mark.asyncio
async def test_empty_context_returns_fallback_without_calling_provider():
    service = _service()
    service._generate_with_retry = AsyncMock()

    result = await service.generate_rag_response_with_usage(
        query="What is X?", context_matches=[]
    )

    assert result.answer.startswith("I cannot find sufficient documentation")
    assert result.total_tokens == 0
    service._generate_with_retry.assert_not_awaited()
