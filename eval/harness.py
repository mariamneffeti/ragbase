"""Core evaluation runner and report helpers (no network dependencies)."""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eval.metrics import (
    compare_summaries,
    context_precision_at_k,
    flatten_summary,
    mean,
    ndcg_at_k,
    percentile,
    recall_at_k,
    reciprocal_rank,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CORPUS_PATH = PROJECT_ROOT / "eval" / "corpus.jsonl"
DEFAULT_DATASET_PATH = PROJECT_ROOT / "eval" / "dataset.jsonl"
DATASET_VERSION = "v1"
FALLBACK_ANSWER = (
    "I cannot find sufficient documentation in the workspace "
    "knowledge base to answer your request."
)


@dataclass(frozen=True)
class CorpusDocument:
    id: str
    title: str
    text: str


@dataclass(frozen=True)
class EvalQuestion:
    id: str
    tenant: str
    question: str
    answer: str
    relevant_doc_ids: tuple[str, ...]
    relevant_chunk_ids: tuple[str, ...]
    answerable: bool
    tags: tuple[str, ...]


@dataclass(frozen=True)
class JudgeOutcome:
    refused: bool
    faithfulness: float | None
    answer_relevance: float | None
    reason: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: float = 0.0
    error: str | None = None


JudgeCallable = Callable[[str, str, str], Awaitable[JudgeOutcome]]


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line_number, raw_line in enumerate(handle, start=1):
            line = raw_line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"{path}:{line_number}: invalid JSON: {exc.msg}"
                ) from exc
            if not isinstance(record, dict):
                raise ValueError(f"{path}:{line_number}: expected a JSON object")
            records.append(record)
    return records


def _require_string(value: Any, field: str, context: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise ValueError(f"{context}: '{field}' must be a non-empty string")
    return value.strip() if not allow_empty else value


def _require_string_list(value: Any, field: str, context: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{context}: '{field}' must be a list of strings")
    return tuple(item.strip() for item in value)


def load_corpus(path: str | Path = DEFAULT_CORPUS_PATH) -> list[CorpusDocument]:
    corpus_path = Path(path)
    documents: list[CorpusDocument] = []
    for index, record in enumerate(_read_jsonl(corpus_path), start=1):
        context = f"{corpus_path} record {index}"
        documents.append(
            CorpusDocument(
                id=_require_string(record.get("id"), "id", context),
                title=_require_string(record.get("title"), "title", context),
                text=_require_string(record.get("text"), "text", context),
            )
        )
    return documents


def load_dataset(path: str | Path = DEFAULT_DATASET_PATH) -> list[EvalQuestion]:
    dataset_path = Path(path)
    questions: list[EvalQuestion] = []
    for index, record in enumerate(_read_jsonl(dataset_path), start=1):
        context = f"{dataset_path} record {index}"
        answerable = record.get("answerable")
        if not isinstance(answerable, bool):
            raise ValueError(f"{context}: 'answerable' must be a boolean")
        questions.append(
            EvalQuestion(
                id=_require_string(record.get("id"), "id", context),
                tenant=_require_string(record.get("tenant"), "tenant", context),
                question=_require_string(record.get("question"), "question", context),
                answer=_require_string(
                    record.get("answer"), "answer", context, allow_empty=True
                ),
                relevant_doc_ids=_require_string_list(
                    record.get("relevant_doc_ids", []),
                    "relevant_doc_ids",
                    context,
                ),
                relevant_chunk_ids=_require_string_list(
                    record.get("relevant_chunk_ids", []),
                    "relevant_chunk_ids",
                    context,
                ),
                answerable=answerable,
                tags=_require_string_list(record.get("tags", []), "tags", context),
            )
        )
    return questions


def validate_eval_data(
    corpus: Sequence[CorpusDocument],
    questions: Sequence[EvalQuestion],
    *,
    max_chunk_words: int = 250,
) -> None:
    """Validate dataset/corpus invariants before any provider calls are made."""
    if not corpus:
        raise ValueError("Evaluation corpus is empty.")
    if not questions:
        raise ValueError("Evaluation dataset is empty.")

    document_ids: set[str] = set()
    for document in corpus:
        if document.id in document_ids:
            raise ValueError(f"Duplicate corpus document id: {document.id!r}")
        document_ids.add(document.id)
        word_count = len(document.text.split())
        if word_count == 0:
            raise ValueError(f"Corpus document {document.id!r} has no text.")
        if word_count > max_chunk_words:
            raise ValueError(
                f"Corpus document {document.id!r} has {word_count} words; it must "
                f"fit in one {max_chunk_words}-word chunk so its label "
                f"'{document.id}#chunk_0' is stable."
            )

    question_ids: set[str] = set()
    tenants: set[str] = set()
    for item in questions:
        if item.id in question_ids:
            raise ValueError(f"Duplicate question id: {item.id!r}")
        question_ids.add(item.id)
        tenants.add(item.tenant)
        if item.answerable:
            if not item.relevant_doc_ids or not item.relevant_chunk_ids:
                raise ValueError(
                    f"Question {item.id!r} is answerable but has no relevant "
                    "document/chunk labels."
                )
            unknown_docs = set(item.relevant_doc_ids) - document_ids
            if unknown_docs:
                raise ValueError(
                    f"Question {item.id!r} references unknown documents: "
                    f"{sorted(unknown_docs)}"
                )
            expected_chunks = {f"{doc_id}#chunk_0" for doc_id in item.relevant_doc_ids}
            if set(item.relevant_chunk_ids) != expected_chunks:
                raise ValueError(
                    f"Question {item.id!r} relevant_chunk_ids must match "
                    f"{sorted(expected_chunks)}."
                )
        elif item.relevant_doc_ids or item.relevant_chunk_ids:
            raise ValueError(
                f"Unanswerable question {item.id!r} must not have relevant labels."
            )

    if len(tenants) != 1:
        raise ValueError(
            f"Evaluation dataset must use a single tenant namespace; found {sorted(tenants)}."
        )


def _match_field(match: Any, field: str, default: Any = None) -> Any:
    if isinstance(match, Mapping):
        return match.get(field, default)
    return getattr(match, field, default)


def format_context_matches(
    matches: Sequence[Any],
    *,
    max_matches: int = 5,
) -> str:
    blocks: list[str] = []
    for index, match in enumerate(matches[:max_matches], start=1):
        metadata = _match_field(match, "metadata", {}) or {}
        if isinstance(metadata, Mapping):
            title = metadata.get("title") or "Untitled Context"
            text = metadata.get("text") or ""
        else:
            title = getattr(metadata, "title", None) or "Untitled Context"
            text = getattr(metadata, "text", "") or ""
        if not str(text).strip():
            continue
        blocks.append(f"[{index}] {title}\n{str(text).strip()}")
    return "\n\n".join(blocks)


def _is_fallback(answer: str, fallback_answer: str) -> bool:
    return answer.strip() == fallback_answer.strip()


async def run_evaluation(
    questions: Sequence[EvalQuestion],
    *,
    vector_store: Any,
    generator: Any,
    judge: JudgeCallable | None = None,
    top_k_retrieval: int = 10,
    top_k_generation: int = 5,
    input_price_per_million: float = 0.0,
    output_price_per_million: float = 0.0,
    judge_input_price_per_million: float = 0.0,
    judge_output_price_per_million: float = 0.0,
    fallback_answer: str = FALLBACK_ANSWER,
    metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run retrieval + generation + optional judge evaluation over a dataset."""
    if top_k_retrieval <= 0:
        raise ValueError("top_k_retrieval must be positive.")
    if top_k_generation <= 0:
        raise ValueError("top_k_generation must be positive.")

    results: list[dict[str, Any]] = []

    for item in questions:
        item_start = time.perf_counter()

        embed_start = time.perf_counter()
        query_vector = await vector_store.embed_query_async(item.question)
        embed_ms = (time.perf_counter() - embed_start) * 1000.0

        query_start = time.perf_counter()
        matches = await vector_store.query_context_async(
            query_vector, top_k=top_k_retrieval
        )
        vector_query_ms = (time.perf_counter() - query_start) * 1000.0

        matches = list(matches or [])
        retrieved_ids = [str(_match_field(match, "id", "")) for match in matches]
        retrieved_ids = [chunk_id for chunk_id in retrieved_ids if chunk_id]

        context_matches = matches[:top_k_generation]
        generation_start = time.perf_counter()
        generation_result = await generator.generate_rag_response_with_usage(
            query=item.question,
            context_matches=context_matches,
        )
        generation_ms = (time.perf_counter() - generation_start) * 1000.0
        e2e_ms = (time.perf_counter() - item_start) * 1000.0

        answer = str(getattr(generation_result, "answer", generation_result))
        prompt_tokens = int(getattr(generation_result, "prompt_tokens", 0) or 0)
        completion_tokens = int(
            getattr(generation_result, "completion_tokens", 0) or 0
        )
        total_tokens = int(getattr(generation_result, "total_tokens", 0) or 0)
        if total_tokens == 0:
            total_tokens = prompt_tokens + completion_tokens

        fallback = _is_fallback(answer, fallback_answer)
        judge_outcome: JudgeOutcome | None = None
        judge_payload: dict[str, Any] | None = None
        judge_error: str | None = None

        if judge is not None:
            if fallback:
                judge_outcome = JudgeOutcome(
                    refused=True,
                    faithfulness=None,
                    answer_relevance=None,
                    reason="canonical insufficient-context fallback",
                )
            else:
                try:
                    judge_outcome = await judge(
                        item.question,
                        answer,
                        format_context_matches(
                            context_matches, max_matches=top_k_generation
                        ),
                    )
                except Exception as exc:  # noqa: BLE001 - record judge failures per item
                    judge_error = f"{type(exc).__name__}: {exc}"
                    judge_outcome = JudgeOutcome(
                        refused=False,
                        faithfulness=None,
                        answer_relevance=None,
                        error=judge_error,
                    )
            judge_payload = {
                "refused": judge_outcome.refused,
                "faithfulness": judge_outcome.faithfulness,
                "answer_relevance": judge_outcome.answer_relevance,
                "reason": judge_outcome.reason,
                "prompt_tokens": judge_outcome.prompt_tokens,
                "completion_tokens": judge_outcome.completion_tokens,
                "latency_ms": judge_outcome.latency_ms,
                "error": judge_outcome.error,
            }

        if judge_outcome is not None:
            refused: bool | None = bool(judge_outcome.refused)
        else:
            refused = fallback

        if item.answerable:
            retrieval_metrics: dict[str, float | None] = {
                "recall_at_5": recall_at_k(
                    retrieved_ids, item.relevant_chunk_ids, 5
                ),
                "recall_at_10": recall_at_k(
                    retrieved_ids, item.relevant_chunk_ids, 10
                ),
                "mrr_at_10": reciprocal_rank(
                    retrieved_ids, item.relevant_chunk_ids, 10
                ),
                "ndcg_at_10": ndcg_at_k(
                    retrieved_ids, item.relevant_chunk_ids, 10
                ),
                "context_precision_at_5": context_precision_at_k(
                    retrieved_ids, item.relevant_chunk_ids, 5
                ),
            }
        else:
            retrieval_metrics = {
                "recall_at_5": None,
                "recall_at_10": None,
                "mrr_at_10": None,
                "ndcg_at_10": None,
                "context_precision_at_5": None,
            }

        refusal_known = True
        if judge is not None and judge_error is not None:
            refusal_known = False
        if refusal_known and refused is not None:
            refusal_correct = bool(refused) == (not item.answerable)
        else:
            refusal_correct = None

        generation_cost = (
            prompt_tokens * input_price_per_million
            + completion_tokens * output_price_per_million
        ) / 1_000_000.0
        judge_cost = 0.0
        if judge_outcome is not None:
            judge_cost = (
                judge_outcome.prompt_tokens * judge_input_price_per_million
                + judge_outcome.completion_tokens * judge_output_price_per_million
            ) / 1_000_000.0

        results.append(
            {
                "id": item.id,
                "question": item.question,
                "reference_answer": item.answer,
                "answerable": item.answerable,
                "tags": list(item.tags),
                "relevant_chunk_ids": list(item.relevant_chunk_ids),
                "retrieval": {
                    "retrieved_chunk_ids": retrieved_ids,
                    "retrieved": [
                        {
                            "id": str(_match_field(match, "id", "")),
                            "score": _match_field(match, "score", None),
                        }
                        for match in matches
                    ],
                    **retrieval_metrics,
                },
                "generation": {
                    "answer": answer,
                    "is_fallback": fallback,
                    "refused": refused,
                    "refusal_known": refusal_known,
                    "refusal_correct": refusal_correct,
                    "judge": judge_payload,
                    "judge_error": judge_error,
                },
                "latency_ms": {
                    "embed": embed_ms,
                    "vector_query": vector_query_ms,
                    "generation": generation_ms,
                    "end_to_end": e2e_ms,
                    "judge": judge_outcome.latency_ms if judge_outcome else 0.0,
                },
                "tokens": {
                    "prompt": prompt_tokens,
                    "completion": completion_tokens,
                    "total": total_tokens,
                },
                "cost_usd": {
                    "generation": generation_cost,
                    "judge": judge_cost,
                    "total": generation_cost + judge_cost,
                },
            }
        )

    summary = summarize_results(results)
    return {
        "schema_version": 1,
        "metadata": dict(metadata or {}),
        "summary": summary,
        "results": results,
    }


def summarize_results(
    results: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    answerable_results = [result for result in results if result["answerable"]]
    unanswerable_results = [
        result for result in results if not result["answerable"]
    ]

    retrieval_summary = {
        metric: mean(
            [
                float(result["retrieval"][metric])
                for result in answerable_results
                if result["retrieval"].get(metric) is not None
            ]
        )
        for metric in (
            "recall_at_5",
            "recall_at_10",
            "mrr_at_10",
            "ndcg_at_10",
            "context_precision_at_5",
        )
    }

    judged_answers = [
        result["generation"]["judge"]
        for result in results
        if result["generation"].get("judge")
        and not result["generation"]["judge"].get("error")
        and not result["generation"]["judge"].get("refused")
    ]
    faithfulness = mean(
        [
            float(payload["faithfulness"])
            for payload in judged_answers
            if payload.get("faithfulness") is not None
        ]
    )
    answer_relevance = mean(
        [
            float(payload["answer_relevance"])
            for payload in judged_answers
            if payload.get("answer_relevance") is not None
        ]
    )

    refusal_known = [
        result
        for result in results
        if result["generation"].get("refusal_correct") is not None
    ]
    refusal_accuracy = mean(
        [
            1.0 if result["generation"]["refusal_correct"] else 0.0
            for result in refusal_known
        ]
    )

    answerable_known = [
        result
        for result in answerable_results
        if result["generation"].get("refusal_correct") is not None
    ]
    answerable_answer_rate = mean(
        [
            1.0 if not result["generation"]["refused"] else 0.0
            for result in answerable_known
        ]
    )

    unanswerable_known = [
        result
        for result in unanswerable_results
        if result["generation"].get("refusal_correct") is not None
    ]
    unanswerable_refusal_rate = mean(
        [
            1.0 if result["generation"]["refused"] else 0.0
            for result in unanswerable_known
        ]
    )

    judge_error_count = sum(
        1 for result in results if result["generation"].get("judge_error")
    )

    def latency_summary(key: str) -> tuple[float | None, float | None]:
        values = [float(result["latency_ms"][key]) for result in results]
        return percentile(values, 50), percentile(values, 95)

    embed_p50, embed_p95 = latency_summary("embed")
    query_p50, query_p95 = latency_summary("vector_query")
    generation_p50, generation_p95 = latency_summary("generation")
    e2e_p50, e2e_p95 = latency_summary("end_to_end")
    judge_p50, judge_p95 = latency_summary("judge")

    prompt_tokens = sum(int(result["tokens"]["prompt"]) for result in results)
    completion_tokens = sum(
        int(result["tokens"]["completion"]) for result in results
    )
    total_tokens = sum(int(result["tokens"]["total"]) for result in results)
    judge_prompt_tokens = sum(
        int((result["generation"].get("judge") or {}).get("prompt_tokens", 0))
        for result in results
    )
    judge_completion_tokens = sum(
        int((result["generation"].get("judge") or {}).get("completion_tokens", 0))
        for result in results
    )
    generation_cost = sum(
        float(result["cost_usd"]["generation"]) for result in results
    )
    judge_cost = sum(float(result["cost_usd"]["judge"]) for result in results)

    return {
        "retrieval": retrieval_summary,
        "generation": {
            "faithfulness": faithfulness,
            "answer_relevance": answer_relevance,
            "refusal_accuracy": refusal_accuracy,
            "answerable_answer_rate": answerable_answer_rate,
            "unanswerable_refusal_rate": unanswerable_refusal_rate,
        },
        "latency_ms": {
            "embed_p50": embed_p50,
            "embed_p95": embed_p95,
            "vector_query_p50": query_p50,
            "vector_query_p95": query_p95,
            "generation_p50": generation_p50,
            "generation_p95": generation_p95,
            "end_to_end_p50": e2e_p50,
            "end_to_end_p95": e2e_p95,
            "judge_p50": judge_p50,
            "judge_p95": judge_p95,
        },
        "tokens": {
            "prompt": prompt_tokens,
            "completion": completion_tokens,
            "total": total_tokens,
        },
        "judge_tokens": {
            "prompt": judge_prompt_tokens,
            "completion": judge_completion_tokens,
            "total": judge_prompt_tokens + judge_completion_tokens,
        },
        "cost_usd": {
            "generation": generation_cost,
            "judge": judge_cost,
            "total": generation_cost + judge_cost,
        },
        "counts": {
            "total_questions": len(results),
            "answerable": len(answerable_results),
            "unanswerable": len(unanswerable_results),
            "answered": sum(
                1
                for result in results
                if result["generation"].get("refusal_known")
                and not result["generation"]["refused"]
            ),
            "refused": sum(
                1
                for result in results
                if result["generation"].get("refusal_known")
                and result["generation"]["refused"]
            ),
            "judged_answers": len(judged_answers),
            "judge_errors": judge_error_count,
        },
    }


def _escape_markdown(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ").strip()


def _format_metric(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, bool):
        return "yes" if value else "no"
    numeric = float(value)
    if abs(numeric) >= 100:
        return f"{numeric:.2f}"
    if abs(numeric) <= 0.01 and numeric != 0:
        return f"{numeric:.6f}"
    return f"{numeric:.4f}"


def render_markdown_report(
    report: Mapping[str, Any],
    *,
    baseline: Mapping[str, Any] | None = None,
) -> str:
    metadata = report.get("metadata", {})
    summary = report.get("summary", {})
    lines = ["# RagBase RAG Evaluation Report", ""]

    lines.append("## Run Metadata")
    lines.append("")
    if metadata:
        lines.append("| Field | Value |")
        lines.append("| --- | --- |")
        for key, value in metadata.items():
            lines.append(
                f"| {_escape_markdown(key)} | {_escape_markdown(value)} |"
            )
    else:
        lines.append("No metadata supplied.")
    lines.append("")

    comparison: dict[str, dict[str, float | None]] = {}
    if baseline is not None:
        comparison = compare_summaries(summary, baseline.get("summary", {}))

    lines.append("## Aggregate Metrics")
    lines.append("")
    if baseline is not None:
        lines.append("| Metric | Current | Baseline | Delta |")
        lines.append("| --- | ---: | ---: | ---: |")
    else:
        lines.append("| Metric | Value |")
        lines.append("| --- | ---: |")
    for metric, value in flatten_summary(summary).items():
        if baseline is not None:
            baseline_value = comparison.get(metric, {}).get("baseline")
            delta = comparison.get(metric, {}).get("delta")
            delta_text = (
                f"{delta:+.4f}" if delta is not None else "n/a"
            )
            lines.append(
                f"| {_escape_markdown(metric)} | {_format_metric(value)} | "
                f"{_format_metric(baseline_value)} | {delta_text} |"
            )
        else:
            lines.append(
                f"| {_escape_markdown(metric)} | {_format_metric(value)} |"
            )
    lines.append("")

    lines.append("## Per-Question Results")
    lines.append("")
    lines.append(
        "| ID | Answerable | Tags | Recall@5 | nDCG@10 | Refused | "
        "Faithfulness | Relevance | E2E ms |"
    )
    lines.append("| --- | --- | --- | ---: | ---: | --- | ---: | ---: | ---: |")
    for result in report.get("results", []):
        retrieval = result.get("retrieval", {})
        generation = result.get("generation", {})
        judge = generation.get("judge") or {}
        refused = generation.get("refused")
        refused_text = "n/a" if refused is None else ("yes" if refused else "no")
        lines.append(
            "| "
            + " | ".join(
                [
                    _escape_markdown(result.get("id", "")),
                    "yes" if result.get("answerable") else "no",
                    _escape_markdown(", ".join(result.get("tags", []))),
                    _format_metric(retrieval.get("recall_at_5")),
                    _format_metric(retrieval.get("ndcg_at_10")),
                    refused_text,
                    _format_metric(judge.get("faithfulness")),
                    _format_metric(judge.get("answer_relevance")),
                    _format_metric(result.get("latency_ms", {}).get("end_to_end")),
                ]
            )
            + " |"
        )
    lines.append("")
    return "\n".join(lines)
