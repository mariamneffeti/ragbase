from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from eval.harness import (  # noqa: E402
    FALLBACK_ANSWER,
    CorpusDocument,
    EvalQuestion,
    JudgeOutcome,
    load_corpus,
    load_dataset,
    render_markdown_report,
    run_evaluation,
    validate_eval_data,
)
from eval.judge import GroqJudge, parse_judge_response  # noqa: E402
from eval.metrics import (  # noqa: E402
    compare_summaries,
    context_precision_at_k,
    ndcg_at_k,
    percentile,
    recall_at_k,
    reciprocal_rank,
)
from eval.run_eval import (  # noqa: E402
    _assert_eval_tenant,
    _evaluate_regressions,
    main as run_eval_main,
)


def test_checked_in_eval_data_validates():
    corpus = load_corpus()
    questions = load_dataset()

    validate_eval_data(corpus, questions)

    assert len(corpus) == 30
    assert len(questions) == 24
    assert sum(1 for item in questions if item.answerable) == 18
    assert sum(1 for item in questions if not item.answerable) == 6
    assert all(len(document.text.split()) <= 250 for document in corpus)


def test_validate_only_cli_does_not_need_provider_credentials(capsys):
    exit_code = run_eval_main(["--validate-only"])

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "Validated 24 questions" in output
    assert "30 corpus documents" in output


def test_eval_tenant_guard_blocks_non_eval_namespaces():
    with pytest.raises(SystemExit):
        _assert_eval_tenant("production", False)

    _assert_eval_tenant("eval-tenant", False)
    _assert_eval_tenant("production", True)


def test_evaluate_regressions_flags_metric_drop_beyond_tolerance():
    args = SimpleNamespace(fail_on_regression=True, regression_tolerance=0.02)
    summary = {"retrieval": {"recall_at_5": 0.70}}
    baseline = {"summary": {"retrieval": {"recall_at_5": 0.80}}}

    failures = _evaluate_regressions(args, summary, baseline)

    assert len(failures) == 1
    assert "retrieval.recall_at_5" in failures[0]


def test_evaluate_regressions_ignores_small_drops_within_tolerance():
    args = SimpleNamespace(fail_on_regression=True, regression_tolerance=0.02)
    summary = {"retrieval": {"recall_at_5": 0.79}}
    baseline = {"summary": {"retrieval": {"recall_at_5": 0.80}}}

    assert _evaluate_regressions(args, summary, baseline) == []


def _question(**overrides) -> EvalQuestion:
    values = {
        "id": "q1",
        "tenant": "eval-tenant",
        "question": "What is X?",
        "answer": "X is one.",
        "relevant_doc_ids": ("doc-a",),
        "relevant_chunk_ids": ("doc-a#chunk_0",),
        "answerable": True,
        "tags": ("test",),
    }
    values.update(overrides)
    return EvalQuestion(**values)


def test_validation_rejects_unknown_relevant_documents():
    corpus = [CorpusDocument(id="doc-a", title="A", text="short text")]
    with pytest.raises(ValueError, match="unknown documents"):
        validate_eval_data(
            corpus,
            [_question(relevant_doc_ids=("doc-missing",), relevant_chunk_ids=("doc-missing#chunk_0",))],
        )


def test_validation_rejects_unanswerable_questions_with_labels():
    corpus = [CorpusDocument(id="doc-a", title="A", text="short text")]
    with pytest.raises(ValueError, match="must not have relevant labels"):
        validate_eval_data(
            corpus,
            [_question(answerable=False)],
        )


def test_validation_rejects_multiple_dataset_tenants():
    corpus = [CorpusDocument(id="doc-a", title="A", text="short text")]
    with pytest.raises(ValueError, match="single tenant"):
        validate_eval_data(
            corpus,
            [
                _question(id="q1"),
                _question(
                    id="q2",
                    tenant="eval-other",
                    question="Other?",
                    relevant_doc_ids=("doc-a",),
                    relevant_chunk_ids=("doc-a#chunk_0",),
                ),
            ],
        )


def test_retrieval_metrics_on_known_ranking():
    ranked = ["a", "b", "c"]
    relevant = {"b"}

    assert recall_at_k(ranked, relevant, 1) == 0.0
    assert recall_at_k(ranked, relevant, 2) == 1.0
    assert reciprocal_rank(ranked, relevant, 10) == pytest.approx(0.5)
    assert ndcg_at_k(ranked, relevant, 10) == pytest.approx(0.6309297536)
    assert context_precision_at_k(ranked, relevant, 3) == pytest.approx(1 / 3)
    assert recall_at_k(ranked, set(), 5) == 0.0


def test_percentile_interpolates():
    values = [10.0, 20.0, 30.0, 40.0]

    assert percentile(values, 50) == pytest.approx(25.0)
    assert percentile(values, 95) == pytest.approx(38.5)
    assert percentile(values, 0) == pytest.approx(10.0)
    assert percentile(values, 100) == pytest.approx(40.0)
    assert percentile([], 50) is None


def test_compare_summaries_flattens_nested_metrics():
    current = {"retrieval": {"recall_at_5": 0.8}, "counts": {"total": 4}}
    baseline = {"retrieval": {"recall_at_5": 0.7}, "counts": {"total": 4}}

    comparison = compare_summaries(current, baseline)

    assert comparison["retrieval.recall_at_5"]["delta"] == pytest.approx(0.1)
    assert comparison["counts.total"]["delta"] == pytest.approx(0.0)


class _FakeVectorStore:
    def __init__(self, rankings: dict[str, list[str]]) -> None:
        self.rankings = rankings

    async def embed_query_async(self, text: str) -> str:
        return text

    async def query_context_async(self, query_vector: str, top_k: int = 10):
        return [
            {
                "id": chunk_id,
                "score": 1.0 - index * 0.01,
                "metadata": {"title": chunk_id, "text": f"Context for {chunk_id}"},
            }
            for index, chunk_id in enumerate(self.rankings.get(query_vector, [])[:top_k])
        ]


class _FakeGenerator:
    model = "fake-model"

    def __init__(self, answers: dict[str, str]) -> None:
        self.answers = answers

    async def generate_rag_response_with_usage(self, query: str, context_matches):
        return SimpleNamespace(
            answer=self.answers[query],
            prompt_tokens=10,
            completion_tokens=5,
            total_tokens=15,
        )


@pytest.mark.asyncio
async def test_run_evaluation_computes_retrieval_generation_and_cost():
    questions = [
        _question(
            id="q1",
            question="Question one",
            answer="One.",
            relevant_doc_ids=("doc-a",),
            relevant_chunk_ids=("doc-a#chunk_0",),
        ),
        _question(
            id="q2",
            question="Question two",
            answer="Two.",
            relevant_doc_ids=("doc-b",),
            relevant_chunk_ids=("doc-b#chunk_0",),
        ),
        _question(
            id="q3",
            question="Unanswerable question",
            answer="Not in corpus.",
            relevant_doc_ids=(),
            relevant_chunk_ids=(),
            answerable=False,
            tags=("unanswerable",),
        ),
    ]
    vector_store = _FakeVectorStore(
        {
            "Question one": ["doc-a#chunk_0", "doc-b#chunk_0"],
            "Question two": ["doc-b#chunk_0"],
            "Unanswerable question": [],
        }
    )
    generator = _FakeGenerator(
        {
            "Question one": "One answer.",
            "Question two": "Two answer.",
            "Unanswerable question": FALLBACK_ANSWER,
        }
    )
    judge_calls: list[tuple[str, str, str]] = []

    async def fake_judge(question: str, answer: str, context: str) -> JudgeOutcome:
        judge_calls.append((question, answer, context))
        return JudgeOutcome(
            refused=False,
            faithfulness=1.0,
            answer_relevance=0.8,
            reason="supported",
            prompt_tokens=20,
            completion_tokens=10,
            latency_ms=5.0,
        )

    report = await run_evaluation(
        questions,
        vector_store=vector_store,
        generator=generator,
        judge=fake_judge,
        input_price_per_million=1.0,
        output_price_per_million=2.0,
        judge_input_price_per_million=3.0,
        judge_output_price_per_million=4.0,
        metadata={"dataset_version": "test"},
    )

    summary = report["summary"]
    assert summary["counts"] == {
        "total_questions": 3,
        "answerable": 2,
        "unanswerable": 1,
        "answered": 2,
        "refused": 1,
        "judged_answers": 2,
        "judge_errors": 0,
    }
    assert summary["retrieval"]["recall_at_5"] == pytest.approx(1.0)
    assert summary["retrieval"]["context_precision_at_5"] == pytest.approx(0.75)
    assert summary["generation"]["faithfulness"] == pytest.approx(1.0)
    assert summary["generation"]["answer_relevance"] == pytest.approx(0.8)
    assert summary["generation"]["refusal_accuracy"] == pytest.approx(1.0)
    assert summary["generation"]["answerable_answer_rate"] == pytest.approx(1.0)
    assert summary["generation"]["unanswerable_refusal_rate"] == pytest.approx(1.0)
    assert summary["tokens"] == {"prompt": 30, "completion": 15, "total": 45}
    assert summary["judge_tokens"] == {"prompt": 40, "completion": 20, "total": 60}
    # Generation: 30 prompt tokens * $1/M + 15 completion * $2/M.
    # Judge: 2 calls * (20 prompt * $3/M + 10 completion * $4/M).
    assert summary["cost_usd"]["generation"] == pytest.approx(0.00006)
    assert summary["cost_usd"]["judge"] == pytest.approx(0.0002)
    assert summary["cost_usd"]["total"] == pytest.approx(0.00026)
    assert len(judge_calls) == 2
    assert report["results"][2]["generation"]["judge"]["reason"] == (
        "canonical insufficient-context fallback"
    )
    assert all(
        result["latency_ms"]["end_to_end"] >= 0 for result in report["results"]
    )


@pytest.mark.asyncio
async def test_judge_failure_is_recorded_without_crashing_run():
    question = _question(question="Question one")
    vector_store = _FakeVectorStore({"Question one": ["doc-a#chunk_0"]})
    generator = _FakeGenerator({"Question one": "One answer."})

    async def broken_judge(question: str, answer: str, context: str) -> JudgeOutcome:
        raise RuntimeError("judge unavailable")

    report = await run_evaluation(
        [question],
        vector_store=vector_store,
        generator=generator,
        judge=broken_judge,
    )

    assert report["summary"]["counts"]["judge_errors"] == 1
    result = report["results"][0]
    assert result["generation"]["judge_error"] == (
        "RuntimeError: judge unavailable"
    )
    assert result["generation"]["refusal_known"] is False
    assert result["generation"]["refusal_correct"] is None
    assert report["summary"]["generation"]["faithfulness"] is None


def test_render_markdown_report_includes_baseline_delta():
    report = {
        "metadata": {"dataset_version": "v1", "git_commit": "abc123"},
        "summary": {
            "retrieval": {"recall_at_5": 0.8},
            "counts": {"total_questions": 2},
        },
        "results": [
            {
                "id": "q1",
                "answerable": True,
                "tags": ["test"],
                "retrieval": {"recall_at_5": 1.0, "ndcg_at_10": 1.0},
                "generation": {
                    "refused": False,
                    "judge": {"faithfulness": 1.0, "answer_relevance": 0.9},
                },
                "latency_ms": {"end_to_end": 12.5},
            }
        ],
    }
    baseline = {
        "summary": {
            "retrieval": {"recall_at_5": 0.7},
            "counts": {"total_questions": 2},
        }
    }

    markdown = render_markdown_report(report, baseline=baseline)

    assert "# RagBase RAG Evaluation Report" in markdown
    assert "retrieval.recall_at_5" in markdown
    assert "+0.1000" in markdown
    assert "q1" in markdown


def test_parse_judge_response_accepts_fenced_json_and_clamps_reason():
    parsed = parse_judge_response(
        '```json\n{"refused": false, "faithfulness": 0.75, '
        '"answer_relevance": 1, "reason": "ok"}\n```'
    )

    assert parsed == {
        "refused": False,
        "faithfulness": 0.75,
        "answer_relevance": 1.0,
        "reason": "ok",
    }


@pytest.mark.parametrize(
    "payload",
    [
        "not json",
        '{"refused": "no", "faithfulness": 1, "answer_relevance": 1}',
        '{"refused": false, "faithfulness": 1.5, "answer_relevance": 1}',
        '{"refused": false, "faithfulness": true, "answer_relevance": 1}',
        '{"refused": false, "answer_relevance": 1}',
    ],
)
def test_parse_judge_response_rejects_invalid_payloads(payload):
    with pytest.raises(ValueError):
        parse_judge_response(payload)


@pytest.mark.asyncio
async def test_groq_judge_returns_scores_and_usage():
    completion = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({
            "refused": False,
            "faithfulness": 0.9,
            "answer_relevance": 0.7,
            "reason": "mostly supported",
        })))],
        usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20),
    )

    class FakeCompletions:
        async def create(self, **kwargs):
            return completion

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=FakeCompletions())
    )
    judge = GroqJudge(client, "judge-model", max_retries=1)

    outcome = await judge("Question?", "Answer.", "Context.")

    assert outcome.refused is False
    assert outcome.faithfulness == pytest.approx(0.9)
    assert outcome.answer_relevance == pytest.approx(0.7)
    assert outcome.prompt_tokens == 100
    assert outcome.completion_tokens == 20
    assert outcome.latency_ms >= 0
