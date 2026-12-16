# RagBase RAG Evaluation Harness

This directory contains an offline-testable evaluation harness plus a small
synthetic dataset and measured baseline for RagBase. It measures retrieval
quality separately from generation quality so changes can be compared instead
of judged by intuition.

## Files

| File | Purpose |
| --- | --- |
| `corpus.jsonl` | 30 synthetic knowledge-base documents about the fictional Asteria Cloud. Each document fits in one 250-word chunk so its vector ID (`<doc-id>#chunk_0`) is stable. |
| `dataset.jsonl` | 24 labeled questions: 18 answerable (single-doc and multi-doc) and 6 unanswerable. |
| `run_eval.py` | CLI runner: validates data, optionally ingests the corpus into Pinecone, runs retrieval/generation/judge evaluation, writes JSON + Markdown reports. |
| `harness.py` | Pure evaluation loop, metric aggregation, and Markdown rendering. It has no network dependencies and is unit tested. |
| `metrics.py` | Pure Recall@K, MRR, binary nDCG@K, context precision, percentile, and comparison helpers. |
| `judge.py` | Groq LLM-as-judge prompt, strict JSON parser, and retry wrapper. |
| `results/baseline-v1.json` | Full per-question baseline results with dataset/corpus hashes, model/prompt versions, and commit metadata. |
| `results/baseline-v1.md` | Human-readable baseline report with per-question metrics. |

## Metrics

Retrieval metrics are computed over the 18 answerable questions against the
top-10 retrieved vector IDs (generation uses the top-5 matches, matching the
chat endpoint):

- **Recall@5 / Recall@10:** fraction of answerable questions with at least one
  relevant chunk in the top K.
- **MRR@10:** mean reciprocal rank of the first relevant chunk.
- **nDCG@10:** binary-relevance normalized discounted cumulative gain.
- **Context precision@5:** fraction of the five context chunks that are
  relevant.

Generation metrics are computed from the generated answer and the retrieved
context, using `openai/gpt-oss-120b` as an LLM judge with a versioned prompt:

- **Faithfulness:** mean judge score for how fully the answer's claims are
  supported by retrieved context (computed over answered, judged questions).
- **Answer relevance:** mean judge score for how directly the answer addresses
  the question.
- **Refusal accuracy:** fraction of all questions where the system answers an
  answerable question and refuses an unanswerable one. The canonical
  insufficient-context fallback is counted as a refusal without a judge call.
- **Answerable answer rate / unanswerable refusal rate:** the two halves of
  refusal accuracy.

Operational metrics are measured per question: embedding latency, vector query
latency, generation latency, end-to-end latency (p50/p95), judge latency,
generation/judge input and output tokens, and estimated USD cost using the
prices recorded in the report metadata. Prices default to the published
GroqCloud list rates for the configured models (checked 2026-12-16: GPT-OSS
20B $0.17 input / $0.36 output and GPT-OSS 120B $0.33 input / $0.71 output per
million tokens) and can be overridden with the `--*-price-per-million` flags.
Verify current pricing before quoting cost. Summary `tokens` covers generation;
summary `judge_tokens` covers judge calls; both are included in estimated cost.

## Running

Always validate the checked-in dataset without provider credentials:

```bash
python eval/run_eval.py --validate-only
```

Run a fresh baseline from the repository root using `backend/.env` provider
credentials (the CLI loads that file if present):

```bash
python eval/run_eval.py \
  --reset --ingest --cleanup \
  --tenant eval-tenant \
  --output eval/results/baseline-v1.json
```

What the flags do:

- `--reset` clears vectors in the isolated eval namespace before ingestion.
- `--ingest` embeds and upserts all 30 corpus documents into the namespace.
- `--cleanup` deletes the eval namespace after the run (even if evaluation fails).
- `--tenant` must start with `eval-` for destructive operations unless
  `--allow-non-eval-tenant` is explicitly passed.
- `--skip-judge` runs retrieval/generation without judge metrics (and skips
  judge cost); the report has `faithfulness`/`answer_relevance` as `n/a`.
- `--baseline PATH` adds baseline/delta columns to the report.
- `--fail-on-regression` exits non-zero when a core metric drops below the
  baseline by more than `--regression-tolerance` (default `0.02`).
- Optional thresholds: `--min-recall-at-5`, `--min-ndcg-at-10`,
  `--min-faithfulness`, `--min-refusal-accuracy`, `--max-p95-latency-ms`.

Reports are written as JSON plus a matching `.md` file. Without `--output`, the
path is `eval/results/<UTC timestamp>-<short-commit>.json`. Metadata includes
dataset version and SHA-256, corpus SHA-256, git commit/dirty state, embedding
model, generation model/prompt version, judge model/prompt version, top-K, and
pricing inputs.

`.github/workflows/rag-eval.yml` runs this live evaluation nightly and on
demand, compares against `baseline-v1.json` in the report, and uploads the
artifacts. It skips provider calls with a notice when `PINECONE_API_KEY` or
`GROQ_API_KEY` is not configured as a repository secret.

## Measured Baseline (2026-12-16)

Measured with dataset `v1` (SHA-256 `693fc05d...`), corpus SHA-256
`abacd119...`, `multilingual-e5-large` embeddings, `openai/gpt-oss-20b`
generation, and `openai/gpt-oss-120b` judge. The baseline was run from a dirty
working tree based on commit `183a93c` (the P1.5 harness changes were not yet
committed), so the full JSON records `git_dirty: true` and exact hashes.

| Metric | Baseline |
| --- | ---: |
| Recall@5 | 1.000 |
| Recall@10 | 1.000 |
| MRR@10 | 1.000 |
| nDCG@10 | 1.000 |
| Context precision@5 | 0.211 |
| Faithfulness (judge) | 1.000 |
| Answer relevance (judge) | 1.000 |
| Refusal accuracy | 1.000 |
| Embedding latency p50 / p95 | 1019 / 1252 ms |
| Vector query latency p50 / p95 | 207 / 230 ms |
| Generation latency p50 / p95 | 6411 / 6633 ms |
| End-to-end latency p50 / p95 | 7487 / 8003 ms |
| Generation tokens (prompt / completion) | 17,515 / 3,100 |
| Judge tokens (prompt / completion) | 16,930 / 4,615 |
| Generation cost (24 questions) | $0.00409 |
| Judge cost (24 questions) | $0.00886 |
| Total estimated cost | $0.01296 |

### Honest interpretation and limitations

- The corpus and questions are synthetic and intentionally small (24
  questions; the audit recommends 50-150 questions for a fuller benchmark).
  Exact retrieval and judge scores are saturated at 1.0, so this baseline
  validates the pipeline and gives a regression anchor, not evidence of
  real-world customer quality.
- **Context precision@5 is 0.211**: on average only about one of the five
  chunks sent to the model is relevant. This is the clearest headroom signal
  for the next retrieval improvements (similarity threshold, reranking,
  filtering).
- The judge is an uncalibrated LLM judge (not human-labeled) and uses the same
  provider family as generation. Human-labeled calibration and multiple runs
  are needed before treating generation scores as absolute quality.
- Cost covers generation and judge tokens for the 24 questions; it excludes
  corpus embedding/ingestion costs and infrastructure. Latency is measured
  directly against the service layer (no API gateway, cache, or rate limiter),
  sequentially, and is sensitive to provider variance (hence high p95).
- The default generation model was changed from the retired
  `llama-3.1-8b-instant` to configurable `LLM_MODEL_NAME` defaulting to
  `openai/gpt-oss-20b` after live Groq calls returned `model_not_found` for
  the previous model. The judge defaults to `openai/gpt-oss-120b`.
- Default prices in `run_eval.py` follow GroqCloud's published model list as
  of 2026-12-16 and are recorded in metadata; verify current provider pricing
  before quoting cost.
