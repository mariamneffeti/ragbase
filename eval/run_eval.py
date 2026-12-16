"""Run a retrieval and generation evaluation against a live RagBase stack.

Usage examples:
    python eval/run_eval.py --validate-only
    python eval/run_eval.py --ingest --reset --tenant eval-tenant \
        --output eval/results/baseline-v1.json
    python eval/run_eval.py --baseline eval/results/baseline-v1.json \
        --fail-on-regression
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eval.harness import (  # noqa: E402
    DATASET_VERSION,
    DEFAULT_CORPUS_PATH,
    DEFAULT_DATASET_PATH,
    EvalQuestion,
    load_corpus,
    load_dataset,
    render_markdown_report,
    run_evaluation,
    validate_eval_data,
)
from eval.judge import GroqJudge, JUDGE_PROMPT_VERSION  # noqa: E402

# Published Groq list prices used only when explicit flags are not supplied.
# Prices are per million tokens and must be verified before citing costs.
DEFAULT_MODEL_PRICING: dict[str, tuple[float, float]] = {
    "openai/gpt-oss-20b": (0.17, 0.36),
    "openai/gpt-oss-120b": (0.33, 0.71),
    "qwen/qwen3.8-27b": (0.80, 4.00),
    # Retired Groq models are kept so archived result metadata stays comparable.
    "llama-3.1-8b-instant": (0.05, 0.08),
    "llama-3.3-70b-versatile": (0.59, 0.79),
}

REGRESSION_METRICS: tuple[tuple[str, str], ...] = (
    ("retrieval", "recall_at_5"),
    ("retrieval", "recall_at_10"),
    ("retrieval", "mrr_at_10"),
    ("retrieval", "ndcg_at_10"),
    ("retrieval", "context_precision_at_5"),
    ("generation", "faithfulness"),
    ("generation", "answer_relevance"),
    ("generation", "refusal_accuracy"),
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _git_commit() -> str:
    try:
        completed = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        return completed.stdout.strip() or "unknown"
    except Exception:  # noqa: BLE001 - metadata is best effort
        return "unknown"


def _git_dirty() -> bool | None:
    try:
        completed = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "status", "--porcelain"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        return bool(completed.stdout.strip())
    except Exception:  # noqa: BLE001 - metadata is best effort
        return None


def _display_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return str(path.resolve())


def _load_backend_environment() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    env_path = BACKEND_DIR / ".env"
    if env_path.exists():
        load_dotenv(env_path, override=False)


def _import_backend() -> tuple[Any, ...]:
    _load_backend_environment()
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))

    from groq import AsyncGroq

    from app.core.config import settings
    from app.services.llm import LLM_PROMPT_VERSION, LLMService
    from app.services.vector_store import EMBED_MODEL, VectorStoreService
    from app.tasks.ingestion import DocumentIngestionService

    return (
        AsyncGroq,
        settings,
        LLM_PROMPT_VERSION,
        LLMService,
        EMBED_MODEL,
        VectorStoreService,
        DocumentIngestionService,
    )


def _assert_eval_tenant(tenant: str, allow_non_eval_tenant: bool) -> None:
    if allow_non_eval_tenant:
        return
    if not (tenant.startswith("eval-") or tenant.startswith("eval_")):
        raise SystemExit(
            f"Refusing to ingest/reset tenant {tenant!r}: evaluation tenants must "
            "start with 'eval-' or 'eval_'. Pass --allow-non-eval-tenant to override."
        )


def _resolve_price(
    explicit: float | None,
    model: str,
    index: int,
) -> float:
    if explicit is not None:
        return explicit
    pricing = DEFAULT_MODEL_PRICING.get(model)
    if pricing is None:
        return 0.0
    return pricing[index]


async def _ingest_corpus(
    corpus: list[Any],
    tenant: str,
    *,
    reset: bool,
    vector_store_cls: Any,
    ingestion_cls: Any,
) -> None:
    vector_store = vector_store_cls(tenant_id=tenant)
    if reset:
        await vector_store.delete_all_user_data_async()
        print(f"Cleared existing vectors for tenant '{tenant}'.")
    ingestion = ingestion_cls(vector_store=vector_store)
    for document in corpus:
        result = await ingestion.ingest_text(
            document_id=document.id,
            title=document.title,
            content=document.text,
        )
        if int(result.get("total_chunks", 0)) != 1:
            raise RuntimeError(
                f"Expected one chunk for {document.id!r}, got "
                f"{result.get('total_chunks')!r}."
            )
        print(f"Ingested {document.id} into tenant '{tenant}'.")


async def _cleanup_tenant(tenant: str, *, vector_store_cls: Any) -> None:
    vector_store = vector_store_cls(tenant_id=tenant)
    await vector_store.delete_all_user_data_async()
    print(f"Cleaned up vectors for tenant '{tenant}'.")


def _default_output_path(commit: str) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    short_commit = commit[:7] if commit != "unknown" else "unknown"
    return REPO_ROOT / "eval" / "results" / f"{stamp}-{short_commit}.json"


def _metric_value(summary: dict[str, Any], section: str, metric: str) -> float | None:
    section_values = summary.get(section, {})
    value = section_values.get(metric)
    if value is None:
        return None
    return float(value)


def _evaluate_thresholds(
    args: argparse.Namespace,
    summary: dict[str, Any],
) -> list[str]:
    failures: list[str] = []

    def require_min(
        section: str, metric: str, threshold: float | None, label: str
    ) -> None:
        if threshold is None:
            return
        value = _metric_value(summary, section, metric)
        if value is None or value < threshold:
            failures.append(
                f"{label}: expected >= {threshold:.4f}, got "
                f"{'n/a' if value is None else f'{value:.4f}'}"
            )

    require_min(
        "retrieval",
        "recall_at_5",
        args.min_recall_at_5,
        "Recall@5",
    )
    require_min(
        "retrieval",
        "ndcg_at_10",
        args.min_ndcg_at_10,
        "nDCG@10",
    )
    require_min(
        "generation",
        "faithfulness",
        args.min_faithfulness,
        "Faithfulness",
    )
    require_min(
        "generation",
        "refusal_accuracy",
        args.min_refusal_accuracy,
        "Refusal accuracy",
    )
    if args.max_p95_latency_ms is not None:
        latency = summary.get("latency_ms", {}).get("end_to_end_p95")
        if latency is None or float(latency) > args.max_p95_latency_ms:
            failures.append(
                f"p95 end-to-end latency: expected <= "
                f"{args.max_p95_latency_ms:.2f} ms, got "
                f"{'n/a' if latency is None else f'{float(latency):.2f} ms'}"
            )
    return failures


def _evaluate_regressions(
    args: argparse.Namespace,
    summary: dict[str, Any],
    baseline: dict[str, Any],
) -> list[str]:
    if not args.fail_on_regression:
        return []
    baseline_summary = baseline.get("summary", {})
    failures: list[str] = []
    for section, metric in REGRESSION_METRICS:
        current_value = _metric_value(summary, section, metric)
        baseline_value = _metric_value(baseline_summary, section, metric)
        if current_value is None or baseline_value is None:
            continue
        if current_value < baseline_value - args.regression_tolerance:
            failures.append(
                f"Regression in {section}.{metric}: baseline "
                f"{baseline_value:.4f}, current {current_value:.4f} "
                f"(tolerance {args.regression_tolerance:.4f})"
            )
    return failures


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET_PATH)
    parser.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS_PATH)
    parser.add_argument(
        "--tenant",
        default=None,
        help="Pinecone namespace to use (defaults to the dataset tenant).",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Validate dataset/corpus schema and exit without provider calls.",
    )
    parser.add_argument(
        "--ingest",
        action="store_true",
        help="Embed and upsert the evaluation corpus before running.",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Delete all vectors in the evaluation tenant before ingesting.",
    )
    parser.add_argument(
        "--cleanup",
        action="store_true",
        help="Delete all vectors in the evaluation tenant after running.",
    )
    parser.add_argument(
        "--allow-non-eval-tenant",
        action="store_true",
        help="Allow ingest/reset/cleanup on a namespace not prefixed eval-.",
    )
    parser.add_argument("--top-k-retrieval", type=int, default=10)
    parser.add_argument("--top-k-generation", type=int, default=5)
    parser.add_argument(
        "--judge-model",
        default="openai/gpt-oss-120b",
        help="Groq model used for faithfulness/relevance judging.",
    )
    parser.add_argument(
        "--skip-judge",
        action="store_true",
        help="Run retrieval and generation without LLM-judge metrics.",
    )
    parser.add_argument(
        "--allow-judge-errors",
        action="store_true",
        help="Write results and exit zero even if some judge calls fail.",
    )
    parser.add_argument(
        "--dataset-version",
        default=DATASET_VERSION,
        help="Human-readable dataset version recorded in the report.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="JSON output path (a matching .md report is written alongside).",
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        default=None,
        help="Previous result JSON to compare against.",
    )
    parser.add_argument(
        "--fail-on-regression",
        action="store_true",
        help="Exit 1 when a core metric drops below the baseline beyond tolerance.",
    )
    parser.add_argument("--regression-tolerance", type=float, default=0.02)
    parser.add_argument("--min-recall-at-5", type=float, default=None)
    parser.add_argument("--min-ndcg-at-10", type=float, default=None)
    parser.add_argument("--min-faithfulness", type=float, default=None)
    parser.add_argument("--min-refusal-accuracy", type=float, default=None)
    parser.add_argument("--max-p95-latency-ms", type=float, default=None)
    parser.add_argument("--input-price-per-million", type=float, default=None)
    parser.add_argument("--output-price-per-million", type=float, default=None)
    parser.add_argument(
        "--judge-input-price-per-million", type=float, default=None
    )
    parser.add_argument(
        "--judge-output-price-per-million", type=float, default=None
    )
    return parser


async def _run_live(
    args: argparse.Namespace,
    corpus: list[Any],
    questions: list[EvalQuestion],
    dataset_tenant: str,
) -> int:
    (
        AsyncGroq,
        settings,
        prompt_version,
        LLMService,
        embed_model,
        VectorStoreService,
        DocumentIngestionService,
    ) = _import_backend()

    tenant = args.tenant or dataset_tenant
    if args.ingest or args.reset or args.cleanup:
        _assert_eval_tenant(tenant, args.allow_non_eval_tenant)

    if args.ingest or args.reset:
        await _ingest_corpus(
            corpus,
            tenant,
            reset=args.reset,
            vector_store_cls=VectorStoreService,
            ingestion_cls=DocumentIngestionService,
        )

    vector_store = VectorStoreService(tenant_id=tenant)
    llm_service = LLMService()
    judge = None
    if not args.skip_judge:
        judge_client = AsyncGroq(
            api_key=settings.GROQ_API_KEY.get_secret_value()
        )
        judge = GroqJudge(judge_client, args.judge_model)

    input_price = _resolve_price(
        args.input_price_per_million, llm_service.model, 0
    )
    output_price = _resolve_price(
        args.output_price_per_million, llm_service.model, 1
    )
    judge_input_price = _resolve_price(
        args.judge_input_price_per_million, args.judge_model, 0
    )
    judge_output_price = _resolve_price(
        args.judge_output_price_per_million, args.judge_model, 1
    )

    dataset_path = Path(args.dataset).resolve()
    corpus_path = Path(args.corpus).resolve()
    commit = _git_commit()
    metadata = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "dataset_version": args.dataset_version,
        "dataset_file": _display_path(dataset_path),
        "dataset_sha256": _sha256_file(dataset_path),
        "corpus_file": _display_path(corpus_path),
        "corpus_sha256": _sha256_file(corpus_path),
        "question_count": len(questions),
        "corpus_document_count": len(corpus),
        "tenant": tenant,
        "git_commit": commit,
        "git_dirty": _git_dirty(),
        "embedding_model": embed_model,
        "llm_model": llm_service.model,
        "llm_prompt_version": prompt_version,
        "judge_model": None if args.skip_judge else args.judge_model,
        "judge_prompt_version": (
            None if args.skip_judge else JUDGE_PROMPT_VERSION
        ),
        "top_k_retrieval": args.top_k_retrieval,
        "top_k_generation": args.top_k_generation,
        "input_price_per_million": input_price,
        "output_price_per_million": output_price,
        "judge_input_price_per_million": (
            None if args.skip_judge else judge_input_price
        ),
        "judge_output_price_per_million": (
            None if args.skip_judge else judge_output_price
        ),
    }

    try:
        report = await run_evaluation(
            questions,
            vector_store=vector_store,
            generator=llm_service,
            judge=judge,
            top_k_retrieval=args.top_k_retrieval,
            top_k_generation=args.top_k_generation,
            input_price_per_million=input_price,
            output_price_per_million=output_price,
            judge_input_price_per_million=judge_input_price,
            judge_output_price_per_million=judge_output_price,
            metadata=metadata,
        )
    finally:
        if args.cleanup:
            try:
                await _cleanup_tenant(tenant, vector_store_cls=VectorStoreService)
            except Exception as exc:  # noqa: BLE001 - cleanup is best effort
                print(
                    f"Warning: cleanup for tenant '{tenant}' failed: {exc}",
                    file=sys.stderr,
                )

    baseline: dict[str, Any] | None = None
    if args.baseline is not None:
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))

    output_path = args.output or _default_output_path(commit)
    output_path = output_path.resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    report["metadata"]["run_status"] = (
        "complete"
        if report["summary"]["counts"]["judge_errors"] == 0
        else "degraded"
    )
    report["metadata"]["baseline_file"] = (
        _display_path(args.baseline) if args.baseline is not None else None
    )

    output_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    markdown_path = output_path.with_suffix(".md")
    markdown_path.write_text(
        render_markdown_report(report, baseline=baseline),
        encoding="utf-8",
    )

    summary = report["summary"]
    print(f"Results written to {output_path}")
    print(f"Markdown report written to {markdown_path}")
    print(
        "Summary: "
        f"Recall@5={summary['retrieval']['recall_at_5']}, "
        f"nDCG@10={summary['retrieval']['ndcg_at_10']}, "
        f"faithfulness={summary['generation']['faithfulness']}, "
        f"answer_relevance={summary['generation']['answer_relevance']}, "
        f"refusal_accuracy={summary['generation']['refusal_accuracy']}, "
        f"p95_e2e_ms={summary['latency_ms']['end_to_end_p95']}, "
        f"cost_usd={summary['cost_usd']['total']}"
    )

    failures = _evaluate_thresholds(args, summary)
    if baseline is not None:
        failures.extend(_evaluate_regressions(args, summary, baseline))

    judge_errors = int(summary["counts"]["judge_errors"])
    if judge_errors and not args.allow_judge_errors:
        failures.append(
            f"{judge_errors} judge call(s) failed; pass --allow-judge-errors "
            "to accept a degraded report."
        )

    if failures:
        print("Evaluation checks failed:", file=sys.stderr)
        for failure in failures:
            print(f"  - {failure}", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    corpus = load_corpus(args.corpus)
    questions = load_dataset(args.dataset)
    validate_eval_data(corpus, questions)

    dataset_tenants = {item.tenant for item in questions}
    dataset_tenant = next(iter(dataset_tenants))
    answerable_count = sum(1 for item in questions if item.answerable)

    if args.validate_only:
        print(
            f"Validated {len(questions)} questions "
            f"({answerable_count} answerable, "
            f"{len(questions) - answerable_count} unanswerable) "
            f"against {len(corpus)} corpus documents "
            f"(tenant={dataset_tenant!r})."
        )
        return 0

    return asyncio.run(_run_live(args, corpus, questions, dataset_tenant))


if __name__ == "__main__":
    raise SystemExit(main())
