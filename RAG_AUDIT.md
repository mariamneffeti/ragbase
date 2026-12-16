# RagBase — Comprehensive Technical Audit

**Audit date:** 2026-12-14  
**Auditor perspective:** Senior AI Engineer (RAG systems, LLM applications, backend, production AI infrastructure)  
**Repository:** `C:\Users\user\documents\saas`  
**Scope:** committed source, configuration, documentation, tests, and the local working tree at audit time; no source files were modified during the audit. P1.1 changes were implemented afterward and are recorded in the post-audit update below.  
**Method:** static code reading, targeted local probes, test execution, frontend build. No live Pinecone, Groq, Supabase, or Redis production calls were made. No destructive actions were performed against external systems.  
**Post-audit update:** 2026-12-14 — P1.1 (cache lifecycle and failure handling) implemented and verified; test baseline moved from 32 to 49 passing tests. 2026-12-16 — P1.2 (durable ingestion registry/worker/reconciliation), P1.3 (health/readiness), P1.4 (input validation and error mapping), and P1.5 (RAG evaluation harness + measured synthetic baseline) implemented and verified; test suite now 136 passing.

## Overall Assessment (Read This First)

**Maturity: late prototype / early portfolio project. It is not production-ready.**

RagBase has a credible security skeleton and a clean module layout, but the RAG layer is still a basic dense-retrieval pipeline. The project demonstrates awareness of multi-tenancy, JWT verification, file validation, rate limiting, and rollback. Since the audit snapshot, P1.1–P1.5 added cache lifecycle handling, durable ingestion and reconciliation, health checks, input/error mapping, and a versioned evaluation harness with a measured synthetic baseline. Grounded citations, human-calibrated evaluation, observability, and retrieval quality tuning (P2+) remain open.

| Dimension | Score (1–5) | Summary |
|---|---:|---|
| Architecture and separation of concerns | 3 | Clear `api / core / services / tasks / utils` split, but no persistence layer or worker; some dead code. |
| Authentication and tenant isolation | 4 | JWT/JWKS verification is real; tenant namespace discipline is strong. No RBAC and no live JWT tests. |
| RAG retrieval and generation | 2 → 3 (post-P1.5) | Dense top-5 retrieval, no threshold, rerank, or citations; P1.5 added an evaluation harness and measured baseline showing context precision@5 0.21. |
| Ingestion | 2 → 4 (post-P1.2) | Durable SQLite registry, async worker, status/retry routes, and reconciliation are now implemented. |
| Caching and rate limiting | 3 → 4 (post-P1.1) | Good atomic Lua limiter; P1.1 added versioned cache keys, mutation invalidation, fallback exclusion, best-effort Redis handling, timeouts, and process-local single-flight. |
| Error handling | 3 → 4 (post-P1.4) | Standardized `{detail, error_code}` envelope; P1.4 added input validation, tenant claim checks, and 4xx/5xx mapping. |
| Testing | 2 → 4 (post-P1.5) | 32 passing tests at audit time; now 136 passing, including cache lifecycle, registry/worker, health, validation/error mapping, and evaluation-harness metrics. Key external services are mocked in offline tests; one live 24-question eval baseline was run. |
| Observability | 1 | Basic text logging only. No metrics, tracing, token/cost tracking, or retrieval-score logging in production. |
| Production readiness | 2 → 3 (post-P1.3) | Non-root Docker image and Python healthcheck/live/ready endpoints; still no deployment pipeline or monitoring. |
| Documentation accuracy | 2 → 3 (post-P1.5) | README now links measured eval baseline; `ARCHITECTURE.md` still describes features that do not exist. |
| Portfolio readiness | 3 → 4 (post-P1.5) | Good security story, durable ingestion, and measured evaluation harness with honest caveats; still needs citations, observability, and human-calibrated eval. |

**Short verdict:** The project is a promising foundation, not yet a strong junior AI Engineer portfolio artifact. The strongest part is the tenant-boundary thinking and now the reliability/evaluation engineering added in P1.1–P1.5. The weakest remaining parts are citations/source attribution, human-calibrated evaluation depth, observability, and retrieval quality tuning.

### Post-Audit Update — P1.1 Implemented

P1.1 was implemented after the audit snapshot. The original findings below are retained as the audit-time baseline, and cache-related findings are annotated **✅ Resolved (P1.1)**.

**What changed**

- New `backend/app/services/cache.py`: tenant-scoped, versioned answer cache.
  - Key: `chat:{sha256(tenant)}:{corpus_version}:{model}:{prompt_version}:{sha256(question)}`.
  - Corpus version stored at `corpus_version:{sha256(tenant)}` (30-day TTL) and rotated on document mutations.
  - Fallback answers are never cached (`is_fallback_answer`).
  - Cache read/write/version failures are logged and treated as a miss/no-op.
  - Process-local single-flight collapses concurrent identical questions.
  - Cache writes are pinned to the corpus version used for retrieval; if a mutation happens mid-generation, the write is skipped.
- `backend/app/api/v1/chat.py`: fast-path lookup, double-check under the single-flight lock, fallback exclusion, and version-pinned write.
- `backend/app/api/v1/documents.py`: invalidation after text ingest, upload, delete, and on partial-write failure paths where vectors may have changed.
- `backend/app/services/llm.py`: `LLM_MODEL_NAME`, prompt-hash `LLM_PROMPT_VERSION`, and `is_fallback_answer()`.
- `backend/app/main.py`, `backend/app/core/config.py`, `backend/.env.example`: Redis `socket_timeout` and `socket_connect_timeout`, both defaulting to 2.0 seconds.
- Tests: `backend/tests/unit/test_cache.py`, `backend/tests/integration/test_cache_lifecycle.py`, plus `conftest.py` wiring.

**Verification**

| Check | Result |
|---|---|
| `cd backend; .venv\Scripts\python.exe -m pytest -q` | **49 passed, 1 warning in 1.25s** |
| `cd backend; .venv\Scripts\python.exe -m compileall -q app` | Passed |
| Upload then re-ask returns a fresh answer | Covered |
| Delete then re-ask excludes deleted content | Covered |
| Redis read/write failure still returns the LLM answer | Covered |
| Concurrent identical questions -> one LLM call | Covered (10 consecutive runs) |
| Corpus/model/prompt version changes the key | Covered |
| Mid-generation corpus change skips the write | Covered |
| Docker build/runtime | ❓ Still blocked (daemon unavailable) |
| Live Pinecone/Groq/Supabase | ❓ Still unverified |

**Remaining P1.1 limitations:** single-flight is process-local (not cross-instance); a total Redis outage still fails at the fail-closed rate limiter before the cache path; cache hit/miss metrics and `maxmemory`/eviction policy remain open (P2.6 / deployment work).

### Post-Audit Update — P1.4 Implemented

P1.4 was implemented on 2026-12-16. The original P1.4 findings below remain as the audit-time baseline.

**What changed**

- Added `backend/app/core/errors.py` (`APIError`) and a standardized `{detail, error_code}` envelope across exception handlers in `backend/app/main.py`; added handlers for generic HTTP errors (404/405/etc.), request validation (`VALIDATION_ERROR`), and 413 body-limit responses (`REQUEST_TOO_LARGE`).
- `backend/app/api/v1/chat.py`: trims `message` before validation so whitespace-only input returns `422`; maps embedding/query upstream failures to `502` (`EMBEDDING_FAILED`, `VECTOR_QUERY_FAILED`); rate-limiter failures return `503 RATE_LIMITER_UNAVAILABLE`.
- `backend/app/api/v1/documents.py`: pre-validates uploaded document text extraction synchronously and returns `422 DOCUMENT_UNPROCESSABLE` for empty/scanned/corrupt files before registering a pending row; maps vector list/delete/reconcile upstream failures to `502`; keeps the reconciliation safety abort as `409 RECONCILIATION_ABORTED`.
- `backend/app/api/dependencies/auth.py`: validates `sub`, `app_metadata`, and `tenant_id` claim types and lengths (max 255/128), returning `401 INVALID_TENANT_CLAIM` for missing/invalid tenant claims.
- `backend/app/core/rate_limiter.py`: any backing-store failure becomes `RateLimiterError` (`503`), not an unhandled `500`; cache read/write/version failures still degrade to a miss/no-op (`200` answer).
- `backend/app/services/vector_store.py`, `backend/app/utils/file_validator.py`, `backend/app/tasks/reconciliation.py`: hardened provider response validation, filename length/control-character checks, and index-unavailable reconciliation mapping.
- Tests: `backend/tests/integration/test_input_validation.py`, `backend/tests/unit/test_auth_validation.py`, plus request-limit error-code assertion.

**Verification**

| Check | Result |
|---|---|
| `cd backend; .venv\Scripts\python.exe -m pytest -q` | **111 passed, 1 warning in 14.78s** |
| `cd backend; .venv\Scripts\python.exe -m compileall -q app tests` | Passed |
| Whitespace-only chat -> 422, not 500 | Covered |
| Empty/whitespace/scanned/corrupt upload -> 400/422 | Covered |
| Cache outage -> 200 answer; rate-limiter outage -> 503 | Covered |
| Upstream embedding/vector/delete/reconcile failures -> 502 | Covered |
| Invalid tenant claim types/lengths -> 401 | Covered (unit + integration) |
| 404/413/422 responses include `error_code` | Covered |
| Docker build/runtime | ❓ Still blocked (daemon unavailable) |
| Live Pinecone/Groq/Supabase | ❓ Still unverified |

**Remaining P1.4 limitations:** error codes are defined inline rather than via a shared enum/constants module; real JWT/JWKS verification and live upstream failures remain mocked/offline; Docker/live environment verification remains unavailable.

### Post-Audit Update — P1.5 Implemented

P1.5 was implemented on 2026-12-16. It adds a versioned evaluation harness, pure metric tests, a live baseline on a synthetic dataset, and CI wiring. The original P1.5 findings below remain as the audit-time baseline.

**What changed**

- New `eval/` directory: `corpus.jsonl` (30 synthetic short documents), `dataset.jsonl` (24 labeled questions: 18 answerable, 6 unanswerable), `harness.py` (offline-testable evaluation loop), `metrics.py` (Recall@K, MRR, binary nDCG@K, context precision, percentiles, comparisons), `judge.py` (versioned LLM-judge prompt/parser/retry wrapper), and `run_eval.py` (CLI with dataset validation, isolated eval-namespace ingestion/reset/cleanup, baseline delta, thresholds, regression gating, JSON + Markdown reports). See `eval/README.md`.
- `backend/app/services/llm.py`: added `LLMGenerationResult` and `generate_rag_response_with_usage()` returning real Groq prompt/completion token usage while `generate_rag_response()` still returns the answer string. Made `LLM_MODEL_NAME` configurable through settings (`backend/app/core/config.py`, `backend/.env.example`).
- Live baseline run revealed the hardcoded `llama-3.1-8b-instant` model is retired for the configured Groq account (`model_not_found` 404). Changed the default to `openai/gpt-oss-20b` and the judge default to `openai/gpt-oss-120b`; configurable via `LLM_MODEL_NAME`.
- `backend/app/services/vector_store.py`: made `delete_all_user_data()` idempotent when the Pinecone namespace does not exist (404 NotFound), required for safe eval reset/cleanup.
- `.github/workflows/rag-eval.yml`: nightly/on-demand live evaluation with credential-presence guard, baseline comparison report, and artifact upload. `.github/workflows/ci.yml` validates the eval dataset offline on every PR/push.
- `README.md`: added evaluation section with the measured baseline and honest caveats, updated docs/scores.

**Measured baseline (2026-12-16, dataset v1, commit 183a93c + working tree)**

| Metric | Result |
|---|---:|
| Recall@5 / Recall@10 | 1.000 / 1.000 |
| MRR@10 / nDCG@10 | 1.000 / 1.000 |
| Context precision@5 | 0.211 |
| Faithfulness (LLM judge) | 1.000 |
| Answer relevance (LLM judge) | 1.000 |
| Refusal accuracy | 1.000 (18 answered, 6 refused) |
| End-to-end latency p50 / p95 | 7487 / 8003 ms |
| Generation / judge tokens (24 questions) | 20,615 / 21,545 |
| Estimated generation + judge cost (24 questions) | $0.01296 |

**Verification (completed)**

- `cd backend; .venv\Scripts\python.exe -m pytest -q`: **136 passed, 1 warning**; `compileall` passed (re-run count after final test additions).
- `python eval/run_eval.py --validate-only`: validated 24 questions against 30 corpus documents.
- Live eval: ingested 30 docs into isolated `eval-tenant` namespace, ran 24 questions with real embeddings/Pinecone/Groq/judge, cleaned up namespace; `run_status: complete`, 0 judge errors.
- Results stored with dataset/corpus SHA-256, model/prompt versions, commit/dirty metadata, prices, and per-question details in `eval/results/baseline-v1.json` and `.md`.
- Harness unit tests cover metric formulas, validation failures, fake-service evaluation, judge parsing, cost/token accounting, failure recording, Markdown rendering, token-usage wrapper, and idempotent namespace delete.

**Remaining P1.5 limitations:** dataset is synthetic and small (24 questions vs 50–150 target), retrieval and judge scores are saturated at 1.0, judge is uncalibrated and same-provider-family, context precision@5 0.21 shows retrieval headroom, cost excludes corpus ingestion/infrastructure, and latency is direct service-layer sequential measurement without cache/rate-limit/gateway. Expand and human-calibrate the dataset, then re-baseline before claiming real retrieval gains.

### Verification Legend

| Status | Meaning |
|---|---|
| ✅ Verified | Present in source and confirmed by reading/running. |
| 🟡 Partial | Present but incomplete, inconsistent, or only partially wired. |
| 📄 Documented only | Claimed in documentation but not found in the implementation. |
| ❌ Missing | Not implemented. |
| ❓ Unable to verify | Requires external configuration, live credentials, or an environment I could not run. |

### What Is Actually Implemented

| Area | Status | Evidence |
|---|---|---|
| FastAPI app with routers and lifespan | ✅ | `backend/app/main.py:31-73`, `:195-196` |
| Supabase JWT verification via JWKS | ✅ (code), ❓ (live) | `backend/app/api/dependencies/auth.py:31-115` |
| Tenant derived from verified JWT, not client header | ✅ | `auth.py:86-94`, `require_tenant_id` at `:118-127`; test `test_portfolio_coverage.py:91-108` |
| Pinecone namespace per tenant | ✅ | `backend/app/services/vector_store.py:117-123`, `:157-162`, `:215-221`, `:238-241`, `:263` |
| PDF/DOCX/CSV/Markdown/text ingestion | ✅ | `backend/app/tasks/ingestion.py:134-191` |
| File validation (extension, MIME, magic bytes, text safety, size) | ✅ | `backend/app/utils/file_validator.py:102-276` |
| Request body size limit | ✅ | `backend/app/core/request_limits.py:17-71`, `main.py:76-79` |
| Lua sliding-window rate limiter | ✅ (code), 🟡 (tests mock Lua) | `backend/app/core/rate_limiter.py:12-34`, `:61-110` |
| Redis answer cache | ✅ (P1.1) | Versioned service at `backend/app/services/cache.py`; wired in `chat.py`; invalidation in `documents.py` |
| Cache versioning, invalidation, stampede control | ✅ (P1.1) | `cache.py`: corpus/model/prompt-versioned keys, `invalidate`, `SingleFlight`; tests in `tests/unit/test_cache.py`, `tests/integration/test_cache_lifecycle.py` |
| Groq RAG generation | ✅ (code), ✅ (live baseline) | `backend/app/services/llm.py`; live P1.5 baseline called `openai/gpt-oss-20b` after retired-model finding |
| Rollback on ingestion failure | ✅ | `ingestion.py`, `ingestion_worker.py` (document-scoped cleanup + failed status) |
| Document registry and status machine | ✅ (P1.2) | SQLite registry + migrations (`backend/migrations/`, `backend/app/repositories/documents.py`); `pending -> processing -> ready/failed` |
| Durable ingestion worker / queue | ✅ (P1.2) | `backend/app/tasks/ingestion_worker.py`, started in `main.py` lifespan; pending restart recovery and failed interrupt marking |
| Document listing and deletion | ✅ (code), 🟡 (tests) | Registry-backed listing + status/retry routes in `documents.py`; legacy Pinecone fallback; deletion removes registry + vectors |
| Reconciliation service | ✅ (P1.2) | `backend/app/tasks/reconciliation.py`; wired via `POST /api/v1/documents/reconcile` and `python -m app.cli.reconcile` |
| RAG evaluation | ✅ (P1.5) | `eval/` corpus/dataset/harness/metrics/judge + measured baseline in `eval/results/baseline-v1.*`; nightly/on-demand workflow |
| Citations/source attribution | ❌ | `ChatQueryResponse` contains only `answer` (`chat.py:26-27`) |
| Observability/metrics/tracing | ❌ | No Prometheus, OpenTelemetry, Langfuse, Sentry, or structured logging |
| Supabase Postgres document table/RLS/storage | 📄 | Described in `ARCHITECTURE.md:121-145`; replaced by local SQLite registry (`DOCUMENT_DB_PATH`) for P1.2 |
| Background/async ingestion queue | ✅ (P1.2) | `backend/app/tasks/ingestion_worker.py`; uploads return `pending` and process asynchronously |
| Token streaming | ❌ | README says roadmap (`README.md:29`); frontend fakes typing (`frontend/app/chat/page.tsx:57-72`) |
| Docker healthcheck | ✅ (P1.3) | Python-based `app.healthcheck` probes `/live`; no `curl` dependency in final image (`backend/Dockerfile`) |
| Liveness/readiness and dependency checks | ✅ (P1.3) | `/live` is process-only; `/ready` and `/health` check Redis, Pinecone connectivity, and Groq configuration with bounded timeouts; include version/commit |

### Commands Executed

| Command | Result |
|---|---|
| `cd backend; .venv\Scripts\python.exe -m pytest -q` (audit-time) | **32 passed, 1 warning in 0.60s** |
| `cd frontend; npm run build` | **Compiled successfully** with Next.js 14.2.35; 8 routes generated |
| `cd backend; docker build -t ragbase-audit-backend:latest .` | **Could not run** — Docker daemon was not running (`npipe:////./pipe/dockerDesktopLinuxEngine` unavailable) |
| `cd backend; .venv\Scripts\python.exe -m pip check` | Reported environment drift: `pytest-asyncio 0.24.0` requires `pytest<9`, but the local venv has `pytest 9.0.3` (requirements pin `pytest==8.3.5`) |
| Local ASGI probe with mocked vector store, `POST /api/v1/chat/query` with `{"message":"   "}` | Returned **500** (`ValueError` from `embed_query` is not caught) |
| `cd backend; .venv\Scripts\python.exe -m pytest -q` (post-P1.1) | **49 passed, 1 warning in 1.25s** |
| `cd backend; .venv\Scripts\python.exe -m compileall -q app` (post-P1.1) | Passed |
| `cd backend; .venv\Scripts\python.exe -m pytest -q` (post-P1.2) | **57 passed, 1 warning in 8.12s** |
| `cd backend; .venv\Scripts\python.exe -m compileall -q app tests` (post-P1.2) | Passed |
| `cd backend; .venv\Scripts\python.exe -m pytest -q` (post-P1.3) | **65 passed, 1 warning in 3.27s** |
| `cd backend; .venv\Scripts\python.exe -m compileall -q app tests` (post-P1.3) | Passed |
| `cd backend; .venv\Scripts\python.exe -m pytest -q` (post-P1.4) | **111 passed, 1 warning in 14.78s** |
| `cd backend; .venv\Scripts\python.exe -m compileall -q app tests` (post-P1.4) | Passed |
| `python eval/run_eval.py --validate-only` (post-P1.5) | Validated 24 questions / 30 corpus documents |
| `python eval/run_eval.py --reset --ingest --cleanup --tenant eval-tenant --output eval/results/baseline-v1.json` (post-P1.5) | Complete live baseline: Recall@5 1.00, context precision@5 0.211, refusal accuracy 1.00, p95 e2e 8003 ms, estimated cost $0.01296 |
| `cd backend; .venv\Scripts\python.exe -m pytest -q` (post-P1.5) | **136 passed, 1 warning** |

---

## 1. Executive Summary

RagBase is a multi-tenant RAG application with a Next.js frontend, FastAPI backend, Supabase authentication, Pinecone vector search and embeddings, Groq generation, and Redis caching/rate limiting. The intended architecture is sensible for a portfolio project: managed identity, managed vector search, managed LLM inference, and a small API surface.

The implementation is real in the places that matter for a basic demo:

- The backend validates Supabase JWTs against JWKS and derives tenant identity from `app_metadata.tenant_id`, falling back to `sub` (`backend/app/api/dependencies/auth.py:31-94`).
- Every Pinecone write, query, list, fetch, and delete passes `namespace=self.tenant_id` (`backend/app/services/vector_store.py:157-162`, `:215-221`, `:238-241`, `:263`, `:304`, `:330`, `:363`, `:390`).
- The client-supplied `X-Tenant-ID` header is not used for tenant selection. The frontend still sends it, but the backend ignores it for identity. A test explicitly verifies this (`tests/integration/test_portfolio_coverage.py:91-108`).
- Uploads pass through layered validation: extension, declared MIME, inferred MIME, magic bytes, UTF-8/text safety, and size (`file_validator.py:102-276`).
- The rate limiter is a real atomic Redis Lua sliding-window implementation with hashed tenant/endpoint keys (`rate_limiter.py:12-34`, `:73-77`).
- The test suite is small but real, offline, and fast: 65 tests now pass without provider keys (32 at audit time).
- The Docker image uses a multi-stage build and a non-root user (`Dockerfile:9-10`, `:34`).

The project also has several gaps that a senior reviewer would notice quickly:

1. **No RAG evaluation.** There is no dataset, no Recall@K, no MRR, no faithfulness check, no regression gate. The README benchmark table is all “TBD” (`README.md:151-158`).
2. ~~**No durable ingestion.**~~ **✅ Resolved (P1.2):** uploads and text ingestion are tracked in a durable SQLite document registry (`pending -> processing -> ready/failed`) with a persistent worker queue, restart recovery, retry, and registry-aware reconciliation CLI/endpoint. Legacy documents without registry rows remain readable/deleteable as a migration fallback.
3. **Cache correctness is weak.** Answers are cached for one hour by tenant + question hash, but the cache is not invalidated on upload, ingest, or delete. A cached fallback (“I cannot find sufficient documentation…”) can be served for an hour after documents are added. A deleted document’s content can remain in cached answers for an hour. **✅ Resolved (P1.1):** keys are corpus/model/prompt-versioned, mutations rotate the corpus version, fallbacks are not cached, and cache failures degrade to misses/no-ops.
4. **Grounding is not enforced.** Retrieval always returns top-5 with no similarity threshold. There are no citations, no source IDs in the prompt, no confidence score, and no programmatic check that the answer is supported by the retrieved context. A document can contain indirect prompt injection; only the chunk text is sanitized against the delimiter, not the title (`llm.py:106-123`).
5. **Observability is nearly absent.** Logs are plain text, tenant is logged from the client-controlled header in exception handlers (`main.py:89-90`), and there are no request IDs, metrics, token counts, cost tracking, retrieval scores, or traces.
6. **Documentation overclaims.** `ARCHITECTURE.md` describes Supabase Postgres tables/RLS/storage, background tasks, `202 Accepted`, streaming, chat history, document filters, a reconciliation endpoint, and OpenAI embeddings. Most of these are not implemented. Even the file-size limit is inconsistent: `ARCHITECTURE.md` says 5 MB, while the code allows 10 MB (`file_validator.py:28`, `main.py:78`).
7. **The frontend fakes streaming.** It receives a complete JSON answer and then types it word-by-word with `setTimeout` (`frontend/app/chat/page.tsx:57-72`). README is honest about this, but the architecture document and UI behavior can mislead a reviewer.

**Most important risks, ranked:**

| Rank | Risk | Why it matters |
|---:|---|---|
| 1 | ~~Stale/deleted data served from cache~~ **✅ Resolved (P1.1)** | Versioned keys and mutation invalidation make old entries unreachable; fallbacks are not cached. |
| 2 | ~~Non-durable ingestion and no document registry~~ **✅ Resolved (P1.2)** | Durable SQLite registry, status machine, background worker, retry, and reconciliation. |
| 3 | No retrieval/generation evaluation | There is no evidence the RAG system works beyond a demo; cannot defend quality claims. |
| 4 | No citations/grounding enforcement | Users cannot verify answers; hallucination risk is unquantified. |
| 5 | ~~Redis/cache failure handling and request timeouts~~ **✅ Resolved for cache (P1.1)** | Cache read/write errors degrade; Redis socket/connect timeouts added. A total Redis outage still fails at the rate limiter. |
| 6 | ~~Broken Docker healthcheck and weak readiness~~ **✅ Resolved (P1.3)** | Python-based container healthcheck probes `/live`; `/ready`/`/health` check Redis/Pinecone/Groq and expose version/commit. |
| 7 | Documentation/code divergence | Hurts interview credibility more than missing features do. |

**Five first moves** (detailed in Section 12):

1. Fix cache lifecycle and failure handling. **✅ Completed (P1.1).**
2. Add a durable document registry, ingestion status, and wire reconciliation. **✅ Completed (P1.2).**
3. Build a small RAG evaluation harness and record a baseline.
4. Add citations, a similarity threshold, and reranking.
5. Add structured observability and expand tests around auth, cache, tenant isolation, and partial failures.

**What I could not verify:**

- The live Pinecone index configuration (dimension, similarity metric, metadata indexes).
- The live Supabase JWKS endpoint and whether the project uses asymmetric signing keys.
- Real Groq generation quality, latency, token usage, or cost.
- The deployed frontend/API behavior, CORS in production, or the live demo.
- Docker image build/health behavior (Docker daemon unavailable).
- The actual retrieval quality of the system (no evaluation data or results).

---

## 2. Repository Structure and Architecture

### 2.1 Actual repository layout

```text
.
├── backend/
│   ├── app/
│   │   ├── main.py                     # FastAPI app, lifespan, middleware, exception handlers, /health
│   │   ├── api/
│   │   │   ├── dependencies/auth.py    # Supabase JWKS verification, tenant derivation
│   │   │   └── v1/
│   │   │       ├── chat.py             # POST /api/v1/chat/query
│   │   │       └── documents.py        # upload, ingest text, list, delete
│   │   ├── core/
│   │   │   ├── config.py               # Pydantic Settings
│   │   │   ├── rate_limiter.py         # Redis Lua sliding-window limiter
│   │   │   └── request_limits.py       # ASGI body-size middleware
│   │   ├── services/
│   │   │   ├── llm.py                  # Groq client, prompt/context/token budget/retries
│   │   │   └── vector_store.py         # Pinecone client + embeddings + CRUD
│   │   ├── tasks/
│   │   │   ├── ingestion.py            # extraction, chunking, upsert, rollback
│   │   │   └── reconciliation.py       # orphan-vector reconciliation (not wired)
│   │   └── utils/file_validator.py     # file validation
│   ├── tests/                          # unit + integration tests, all offline
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── pytest.ini
│   └── .env.example
├── frontend/                           # Next.js 14 App Router frontend
├── .github/workflows/ci.yml            # backend tests only
├── docker-compose.yml                  # Redis + backend
├── locustfile.py                       # local load script for /health (untracked)
├── RAG_AUDIT.md                        # this report
├── README.md
├── ARCHITECTURE.md
└── DOCUMENTATION.md
```

**Working-tree note:** `backend/app/api/v1/test.py`, `locustfile.py`, and `__pycache__/` are untracked. `test.py` is a manual 100-request script pointed at `/api/v1/chat/query` with an `X-Tenant-ID` header and no Authorization header; it is not a pytest test and is not part of the committed application API.

### 2.2 Entry point and runtime

- Main entry point: `backend/app/main.py`.
- App object: `app = FastAPI(..., lifespan=lifespan, docs_url="/docs" if settings.DEBUG else None, ...)` (`main.py:65-73`).
- Startup (`main.py:31-52`): creates an async Redis client, pings Redis, stores `redis`, `llm_service`, and `rate_limiter` on `app.state`. If Redis or `LLMService` initialization fails, startup aborts.
- Shutdown (`main.py:54-58`): calls `rate_limiter.close()` (currently a no-op, `rate_limiter.py:112-113`) and closes Redis.
- Middleware: request-body limit (`main.py:76-79`) and CORS (`main.py:81-87`).
- Routers: `/api/v1` documents and chat (`main.py:195-196`).
- Health: `GET /health` checks Redis only (`main.py:198-211`).

### 2.3 Main modules and responsibilities

| Module | Responsibility | Assessment |
|---|---|---|
| `api/v1/documents.py` | Upload, raw-text ingest, list, delete | Real, but inline ingestion; list is expensive; no update endpoint. |
| `api/v1/chat.py` | Rate limit, cache lookup, embed query, retrieve top-5, call LLM, cache answer | Real; P1.1 added versioned cache lookup/write (no threshold or citations yet). |
| `api/dependencies/auth.py` | Verify Supabase JWT, derive tenant | Strong; untested against real JWKS. |
| `core/config.py` | Environment settings | Clean use of `SecretStr`; many runtime knobs are hardcoded elsewhere. |
| `core/rate_limiter.py` | Atomic sliding-window rate limiting | Strong implementation; tests mock the Lua script. |
| `core/request_limits.py` | ASGI body-size rejection | Good; tests cover it. |
| `services/vector_store.py` | Pinecone CRUD + Pinecone inference embeddings | Real; sync SDK wrapped in threads; no retries for embeddings. |
| `services/llm.py` | Context building, token budget, Groq call, retries | Real; prompt is minimal; no citations or injection defenses. |
| `tasks/ingestion.py` | Extract, chunk, embed, upsert, rollback | Real; no durable state; parser limits absent. |
| `tasks/reconciliation.py` | Detect/purge orphan vectors | Real code, but not reachable from the app. |
| `utils/file_validator.py` | File validation | Strong layered validation; no parser sandbox. |
| `tests/` | Unit/integration tests | Fast and offline; large coverage gaps. |

### 2.4 Data stores and their actual roles

| Store | Technology | Actual use in code | Notes |
|---|---|---|---|
| Vector store | Pinecone serverless index named `saas-rag-index` | Vectors, chunk text, `document_id`, `title`, `filename`, `chunk_index` | No relational metadata store. Namespace = tenant ID. |
| Cache / limits | Redis (`redis.asyncio`) | Versioned chat answer cache; rate-limit counters | No persistence requirement; local Compose Redis. P1.1 added corpus/model/prompt key versions and mutation invalidation. |
| Identity | Supabase Auth | JWT issuance/verification via JWKS | No Supabase SDK in backend; only PyJWT + JWKS. |
| Relational DB | None in backend | Not used | `README.md:45` acknowledges this; `ARCHITECTURE.md` contradicts it by describing tables/RLS. |
| Object storage | None in backend | Not used | No original file retention; only extracted text chunks live in Pinecone. |

### 2.5 Vector database configuration

- Index name is hardcoded: `INDEX_NAME = "saas-rag-index"` (`vector_store.py:17`).
- Namespace is the tenant ID on every operation (`vector_store.py:161`, `:216`, `:239`, `:263`, `:304`, `:324`, `:358`, `:390`).
- Embedding model is `multilingual-e5-large` (`vector_store.py:19`).
- Embedding API: Pinecone inference REST endpoint `https://api.pinecone.io/embed` (`vector_store.py:18`, `:47-89`).
- Batch size: 96 inputs per embedding request (`vector_store.py:20`, `:64-65`).
- Input types: `"query"` for questions, `"passage"` for documents (`vector_store.py:131`, `:142`).
- Query: `include_metadata=True`, optional `filter`, `top_k` from caller (`vector_store.py:215-221`).
- **Dimension:** not declared or asserted in the repository. Test fixtures use 1024-element vectors (`tests/conftest.py:60`), but the actual index dimension is external. `multilingual-e5-large` is commonly a 1024-dimensional model; the repo does not verify this.
- **Similarity metric:** not configured or recorded in the repo. It is an index-level Pinecone setting; I could not verify whether it is cosine, dot product, or Euclidean.
- **Metadata indexes:** none configured in the repo; metadata filtering is supported by the wrapper but unused.

### 2.6 LLM provider and generation configuration

- Provider: Groq via `AsyncGroq` (`llm.py:8`, `:58`).
- Model: `LLM_MODEL_NAME = "llama-3.1-8b-instant"` (`llm.py`); this value also feeds the cache key.
- Prompt version: `LLM_PROMPT_VERSION` is a SHA-256 hash of the compiled system prompt (`llm.py`); any prompt change rotates cache keys.
- Temperature: `0.1` (`llm.py:87`).
- Max completion tokens: 2048 (`llm.py:190`). The code tries `getattr(settings, "LLM_MAX_TOKENS", None)`, but `LLM_MAX_TOKENS` is not a field in `Settings` (`config.py:4-29`) and `extra="ignore"` is set, so this is always 2048.
- Context budget: model max assumed 128,000 tokens, with a 2,000-token safety buffer (`llm.py:29-30`).
- Tokenizer: `tiktoken.get_encoding("cl100k_base")` (`llm.py:28`), which is an OpenAI tokenizer, not the Llama tokenizer. It is an approximation; the safety buffer mitigates but does not eliminate mismatch.
- Retries: 3 attempts, delay `1.5 ** attempt`, only for `APIStatusError`/`APIConnectionError` with status 429/500/502/503/504 or no status (`llm.py:38-41`, `:152-184`).
- No explicit Groq request timeout is set.

### 2.7 Caching and rate limiting

- **Post-P1.1:** chat cache key is `chat:{sha256(tenant)}:{corpus_version}:{model}:{prompt_version}:{sha256(message)}` (`backend/app/services/cache.py`).
- Corpus version is stored at `corpus_version:{sha256(tenant)}` (30-day TTL) and rotated on text ingest, upload, delete, and partial-failure paths (`documents.py`).
- TTL: 3600 seconds for answers (`cache.py`); fallback answers are not cached.
- Cache reads/writes/version lookups are best-effort; Redis errors become misses/no-ops.
- A process-local single-flight lock collapses concurrent identical questions.
- Redis `socket_timeout` and `socket_connect_timeout` default to 2 seconds (`config.py`, `main.py`).
- No cache-hit/miss metrics yet.
- **Audit-time baseline:** key was `chat:{tenant_id}:{sha256(message)}`, TTL 3600, with no invalidation or failure handling.
- Rate limits:
  - Chat: 100 requests / 60 seconds per tenant (`chat.py:38`).
  - Raw-text ingest: 20 / 60 seconds (`documents.py:73`).
  - Upload: 20 / 60 seconds (`documents.py:243`).
  - Delete: 30 / 60 seconds (`documents.py:277`).
- Limiter keys hash tenant and endpoint with SHA-256 (`rate_limiter.py:73-76`), preventing delimiter-injection collisions.
- The Lua script uses a sorted set and removes entries older than the window (`rate_limiter.py:12-34`). It is atomic within Redis.

### 2.8 Document ingestion pipeline

Actual path for an upload:

```text
POST /api/v1/documents/upload
  -> rate limit (20/min)
  -> VectorStoreService(tenant_id)
  -> DocumentIngestionService.ingest_file(file, uuid4)
     -> FileValidator.validate(file)
     -> await file.read()                    # whole file in memory
     -> _extract_text(...)                   # PDF/DOCX/CSV/text
     -> _chunk_text(...)                     # 1,000 chars, 200 overlap
     -> vector_store.upsert_document_chunks(...)
        -> embed_passages(...)               # batches of 96
        -> upsert_documents(...)             # batches of 100
  -> return IngestionResult
```

Actual path for raw text:

```text
POST /api/v1/documents/ingest/text
  -> rate limit (20/min)
  -> split_into_chunks(...)                  # 250 words, 50 overlap
  -> embed_passages(...)                     # batches of 96
  -> build vectors with title/text metadata
  -> upsert_documents(..., batch_size=100)
```

There is no background task, no queue, no document status table, and no persistent record of the uploaded file. The `tasks/` package name suggests background jobs, but the code runs inline in the request.

### 2.9 Authentication and tenant management

- Auth dependency: `get_current_user` (`auth.py:41-115`).
- It uses `HTTPBearer(auto_error=False)` and rejects missing credentials with 401.
- It fetches the signing key from `jwt.PyJWKClient(f"{SUPABASE_URL}/auth/v1/.well-known/jwks.json", cache_keys=True, lifespan=3600)` (`auth.py:31-37`).
- It validates signature, issuer, audience `"authenticated"`, expiry, and allowed algorithms `ES256`/`RS256` (`auth.py:73-80`). It also checks that the token header algorithm matches the JWK algorithm (`auth.py:62-71`).
- Tenant ID: `app_metadata.get("tenant_id") or str(user_id)` (`auth.py:86-87`). If no tenant claim exists, the user’s `sub` becomes the tenant namespace.
- `require_tenant_id` rejects empty/whitespace tenant IDs (`auth.py:118-127`).
- `DISABLE_AUTH` is supported only when `ENV` is `development` or `test` (`auth.py:13-29`), and `Settings` refuses `DISABLE_AUTH=true` when `ENV=production` (`config.py:19-23`). This is good defense in depth, but the fail-open risk under a misconfigured `ENV` remains (see Section 7).
- There is no tenant provisioning, membership table, role model, or admin API. Any authenticated user without a `tenant_id` becomes their own tenant.

### 2.10 Deployment and containerization

- `backend/Dockerfile`: multi-stage, Python 3.12 slim, non-root `appuser`, installs requirements, copies site-packages and `/usr/local/bin`, runs Uvicorn (`Dockerfile:1-42`).
- `docker-compose.yml`: Redis 7 Alpine with a healthcheck, backend with `env_file: ./backend/.env`, `REDIS_URL=redis://redis:6379`, `depends_on` Redis health (`docker-compose.yml:1-24`). No frontend service, no volumes, no resource limits.
- Frontend: Next.js 14 App Router, Supabase SSR/browser clients, Vercel-oriented.
- CI: GitHub Actions runs only backend pytest on push/PR (`ci.yml:1-34`). No frontend build, Docker build, security scan, coverage gate, or deploy step.
- Database migrations: none, because there is no relational database in the backend.

### 2.11 Testing infrastructure

- Framework: pytest, pytest-asyncio, httpx `ASGITransport`, fakeredis, unittest.mock.
- `tests/conftest.py` patches `tiktoken.get_encoding` before importing the app so tests can run offline (`conftest.py:8-11`).
- External services are mocked: Pinecone index, embeddings, LLM, Redis (fakeredis).
- 32 tests passed in 0.60 seconds at audit time; after P1.1 the suite has 49 passing tests in ~1.25 seconds.
- No frontend tests, no Docker tests, no live integration tests, no coverage measurement, no RAG evaluation.

### 2.12 Frontend

- Next.js 14.2.35, React 18, TypeScript, Tailwind.
- Pages: landing, login, dashboard, chat, OAuth callback.
- Supabase SSR middleware protects `/dashboard` and `/chat` via `getUser()` (`frontend/middleware.ts:35-48`).
- Dashboard uploads files and lists/deletes documents.
- Chat sends `message`, `Authorization: Bearer <token>`, and an `X-Tenant-ID` header. The backend ignores the header for identity.
- Chat receives a complete JSON answer and then fakes token streaming in the browser (`frontend/app/chat/page.tsx:56-72`).
- The frontend does not display citations, retrieved sources, confidence, or token/timing information.
- The frontend sends a fallback tenant header `"default-tenant"` when `user.app_metadata.tenant_id` is absent (`chat/page.tsx:15`, `file-upload.tsx:10`, `document-list.tsx:18`); this is harmless today because the backend ignores it, but it is confusing legacy.

### 2.13 Documentation vs implementation

| Claim | Actual status | Evidence |
|---|---|---|
| “Supabase passwordless authentication” | 🟡 Partial | Backend JWT verification is real; login page uses email/password and Google OAuth (`frontend/app/auth/login/page.tsx:16-37`). README line 20 says passwordless. |
| “Async FastAPI routes and background-friendly document processing” | 🟡 Misleading | Routes are async, but ingestion is inline; no `BackgroundTasks`, queue, or worker. `documents.py:260`. |
| “Container health checks” | ❌ Broken | Dockerfile healthcheck uses `curl` not present in final image (`Dockerfile:14-18`, `:39-40`). |
| Supabase Postgres documents table, RLS, storage | 📄 Documented only | `ARCHITECTURE.md:112-145`, `:317-326`; no backend DB code or SQL migrations. |
| Background task / `202 Accepted` / document status | 📄 Documented only | `ARCHITECTURE.md:208-253`, `:536-555`; actual endpoints return 201 after synchronous work. |
| Streaming chat | 📄 Documented only | `ARCHITECTURE.md:61`, `:90`, `:337`; actual response is JSON; frontend fakes typing. README line 29 admits this. |
| Reconciliation endpoint | 🟡 Service only | `tasks/reconciliation.py` exists but is not imported by any router or startup code. |
| Chat history and document filters | ❌ Missing | No conversation store; `ChatQueryRequest` has only `message` (`chat.py:22-23`); no filter is passed to Pinecone. |
| OpenAI `text-embedding-3-small` | ❌ Wrong | Actual model is Pinecone `multilingual-e5-large` (`vector_store.py:19`). |
| Mixtral / Llama 2 70B | ❌ Wrong | Actual model is `llama-3.1-8b-instant` (`llm.py:59`). |
| 5 MB file limit | ❌ Wrong | Actual limit is 10 MB (`file_validator.py:28`, `main.py:78`); `ARCHITECTURE.md:397` says 5 MB. |
| Upstash Redis and `slowapi` | 🟡 Different | Generic Redis + custom Lua limiter; no Upstash SDK or slowapi. |
| Live demo URL and CORS | 🟡 Inconsistent | README demo URL (`README.md:9`, `:16`) differs from default `ALLOWED_ORIGINS` (`config.py:9-12`). |
| Demo GIF | ❌ Missing | `README.md:14` references `docs/demo.gif`; no `docs/` directory in git. |
| Benchmarks | ❌ Missing | All metrics “TBD” (`README.md:151-158`). |

---

## 3. Document Ingestion Audit

### 3.1 Step-by-step trace

| Step | Implementation | Verified safeguards | Gaps |
|---|---|---|---|
| 1. Upload or text submission | `POST /api/v1/documents/upload` (`documents.py:235-267`); `POST /api/v1/documents/ingest/text` (`documents.py:65-164`) | JWT auth; tenant dependency; rate limit 20/min; body limit 10 MB + 64 KB | No idempotency key; no async job; no document registry; upload and ingest are not resumable. |
| 2. Input validation | `FileValidator.validate` (`file_validator.py:102-127`); Pydantic constraints (`documents.py:26-33`) | Filename presence; extension allowlist; declared MIME allowlist; inferred MIME consistency; magic bytes for PDF/DOCX; null-byte/UTF-8 sample for text; non-empty; max 10 MB | No parser sandbox, page limit, decompression-bomb guard, antivirus, or content sanitization. Text safety reads only 512 bytes. |
| 3. Read | `await file.read()` (`ingestion.py:73`) | Body limit caps size; validation runs first | Entire file is read into memory; 10 MB is okay, but parser expansion is not capped. |
| 4. Text extraction | `_extract_text` (`ingestion.py:134-157`); `_parse_pdf` (`:159-171`); `_parse_docx` (`:173-181`); `_parse_csv` (`:183-191`) | Handles PDF, DOCX, CSV, Markdown, plain text; empty extraction rejected (`ingestion.py:81-82`) | No OCR for scanned PDFs; DOCX tables are ignored; PDF images ignored; no page/section metadata; malformed files become 500s. |
| 5. Preprocessing | Only `raw_text.strip()` before empty check | Empty content rejected | No whitespace normalization, boilerplate removal, deduplication, language detection, or PII handling. |
| 6. Chunking | Uploaded files: `_chunk_text` (`ingestion.py:193-219`), 1,000 chars / 200 overlap. Raw text: `split_into_chunks` (`documents.py:46-63`), 250 words / 50 overlap | Overlap < chunk size validated; character chunker tries newline/space boundaries in a 100-char lookback | Two inconsistent strategies; character-based vs word-based; no token-aware sizing; no heading/structure awareness; no page mapping; code/tables can split badly. |
| 7. Embedding | `embed_passages` (`vector_store.py:138-149`) -> `_inference_embed` (`:47-89`), batches of 96, `input_type="passage"` | Batching; 30-second HTTP timeout; `raise_for_status`; errors wrapped as `VectorStoreError` | No retry/backoff; no `Retry-After` handling; no embedding-count validation in the file path; JSON/KeyError paths are not wrapped; no embedding cache. |
| 8. Vector insert | `upsert_document_chunks` (`vector_store.py:172-202`) -> `upsert_documents` (`:153-170`), batches of 100, namespace=tenant | Batch size; namespace; rollback attempt in ingestion (`ingestion.py:88-104`) | No transaction across batches; partial writes possible if the process dies; Pinecone eventual consistency means immediate queries may miss new vectors; unbounded delete rollback. |
| 9. Metadata storage | Pinecone metadata only: `document_id`, `title` (raw text only), `text`, `chunk_index`, `filename` (upload only) | Text is stored for retrieval; tenant is implicit in namespace | No page number, section, source URL, content hash, language, created_at, file size, MIME type, or ingestion status. Uploaded files have no `title`, so the list endpoint falls back to the UUID. |
| 10. Error handling and cleanup | `ingestion.py:88-104`; `documents.py:141-162` | On upsert failure, attempts to delete vectors by document ID; logs critical if cleanup fails; preserves original error | Cleanup is best-effort and unbounded; no durable retry/dead-letter; no orphan sweep endpoint; **P1.1:** cache version rotated after ingest and partial failure; no status visible to the client; a crash leaves partial vectors. |

### 3.2 Concrete ingestion findings

**Finding I-1 — Ingestion is synchronous despite the `tasks/` package.**  
`upload_document` constructs `DocumentIngestionService` and awaits `ingest_file` inside the request (`documents.py:258-260`). A 10 MB PDF must be parsed, chunked, embedded, and upserted before the HTTP response returns. On a 0.5 CPU / 512 MB Render instance, long documents can exceed request timeouts and hold a worker. The README’s “background-friendly” claim is not backed by code. This is a correctness/reliability issue more than a style issue: if the client times out, the server may still be ingesting, and the client has no job ID or status to poll.

**Finding I-2 — No document registry or source of truth.**  
Pinecone is the only place a document exists. There is no table of documents, owners, filenames, statuses, timestamps, sizes, or failures. The listing endpoint reconstructs documents by scanning vector IDs and counting chunks (`documents.py:177-221`). Consequences:

- No way to know whether a document is “processing”, “ready”, or “failed”.
- No way to reconcile against an authoritative list, because no authoritative list exists.
- No way to retry a failed ingestion.
- No way to implement updates or versions cleanly.
- No audit trail for deletion.

**Finding I-3 — Two different chunkers produce different retrieval behavior.**  
Uploaded files use character chunks of 1,000 with 200 overlap (`ingestion.py:48-49`, `:193-219`). Raw text uses 250-word chunks with 50-word overlap (`documents.py:46-63`). A 1,000-character chunk is roughly 150–250 English words, so the two are not wildly different in size, but they are different units and different boundary logic. A strong portfolio project should have one configurable, token-aware chunker with metadata about the source span. The current approach makes evaluation and tuning harder: a change that helps one path may not help the other.

**Finding I-4 — Uploaded files get a UUID as their displayed title.**  
For uploads, metadata is `{"filename": filename}` (`ingestion.py:92`), and `upsert_document_chunks` adds `document_id`, `chunk_index`, and `text` (`vector_store.py:188-200`). There is no `title`. The list endpoint sets `title = doc_id` and only overrides it if metadata contains `title` (`documents.py:198-205`). The frontend displays `doc.title` (`frontend/components/document-list.tsx:88`), not `filename`. Result: users see a UUID for every uploaded file. This is a visible product bug and a symptom of missing metadata design.

**Finding I-5 — Empty or malformed documents become 500s, not 4xx.**  
`_extract_text` raises `IngestionError` for an empty extraction, and `ingest_file` re-raises it (`ingestion.py:81-82`, `:124-125`). `upload_document` catches `IngestionError` and returns 500 “Document ingestion failed” (`documents.py:261-266`). A scanned PDF with no text layer, a corrupt DOCX, or a malformed CSV is a client/data problem, not an internal server error. The API should distinguish 422/400 (unprocessable document) from 500/502 (infrastructure failure). This also matters for observability: legitimate user errors pollute 5xx alerts.

**Finding I-6 — Embedding count mismatch is validated in one path but not the other.**  
Raw-text ingestion checks `len(embeddings) != len(chunks)` and returns 502 (`documents.py:115-126`). File ingestion calls `upsert_document_chunks`, which builds vectors with `enumerate(embeddings)` and indexes `chunks[i]` (`vector_store.py:188-200`). If the provider returns fewer embeddings than chunks, the document is silently truncated. If it returns more, an `IndexError` occurs and the generic handler wraps it as an ingestion failure. Both paths should use one validated embedding pipeline.

**Finding I-7 — Rollback is a good start but not a consistency guarantee.**  
On upsert failure, `ingest_file` calls `delete_by_document_id_async(document_id)` (`ingestion.py:94-104`). That method lists IDs by prefix and deletes them (`vector_store.py:273-300`). Problems:

- `delete_documents` does a single `index.delete(ids=vector_ids)` with no batching (`vector_store.py:258-271`). Pinecone’s delete-by-ID API is documented with a per-request limit (commonly 1,000 IDs); a large document can exceed it.
- If the process is killed between batch 1 and batch 2, no rollback runs.
- If rollback itself fails, the code logs critical and leaves partial vectors; there is no retry or dead-letter.
- Concurrent deletion can race with ingestion: a delete can list IDs before later upserts, leaving new chunks orphaned.

**Finding I-8 — No duplicate or update handling.**  
Every upload gets a new `uuid4` (`documents.py:260`). Re-uploading the same file creates a second document with duplicate chunks. There is no content hash, no “replace existing document” flow, and no update endpoint. Deleting and re-uploading is the only update path. This inflates the index, wastes embeddings, and causes duplicate context in retrieval.

**Finding I-9 — Parser resource limits are missing.**  
The 10 MB file-size limit is necessary but not sufficient. A PDF can be a decompression bomb (small compressed streams that expand to very large text), and a DOCX is a ZIP archive that can expand dramatically. `pypdf` and `python-docx` run in a thread with no timeout, memory cap, page limit, or archive-entry limit (`ingestion.py:159-181`). A malicious or accidental file can exhaust memory/CPU. The `DOCUMENTATION.md` claim about a “PDF sandbox” is not implemented; magic-byte validation and non-root Docker reduce some risk but do not sandbox the parser.

**Finding I-10 — No cache invalidation after ingestion. ✅ Resolved (P1.1).**  
Neither upload nor text ingest touches Redis. If a tenant previously asked a question and received a fallback or an old answer, that answer remains cached for up to 3,600 seconds. This is especially bad for the first-document experience: ask before uploading, get “I cannot find sufficient documentation…”, upload, ask again, and the fallback is returned from cache. Deletion has the same problem in reverse. **P1.1 resolution:** upload, text ingest, and delete rotate the tenant corpus version; fallbacks are no longer cached; versioned keys make old entries unreachable.

**Finding I-11 — No quota or cost control per tenant.**  
The only limit is 20 ingestion requests per minute. There is no monthly document count, total vector count, total bytes, or embedding/token budget. A tenant can repeatedly upload 10 MB files and consume Pinecone/embedding/LLM quota. For a portfolio project this is acceptable, but it is a production-readiness gap.

**Finding I-12 — Ingestion is not idempotent.**  
If the client retries an upload after a timeout, a second document is created. If the server retries an internal step, duplicate vectors can be written. There is no idempotency key or content-addressed document ID.

### 3.3 Ingestion improvement trade-offs

| Improvement | Benefit | Cost/risk | Recommendation |
|---|---|---|---|
| Single token-aware chunker with configurable size/overlap | Consistent retrieval, easier evaluation, better context windows | Requires reindexing and a tokenizer choice | Do this before tuning retrieval. |
| Structure-aware chunking (headings, pages, tables) | Better semantic boundaries and citations | More parser work; PDF layout is messy | High value for a document-QA portfolio. |
| Content hash + dedup | Avoids duplicate vectors and wasted embeddings | Need a registry/unique index | Pair with the document registry. |
| Durable job queue + status | Survives crashes; gives users progress; enables retries | Adds Redis Streams/Celery/RQ or a DB-backed worker | Essential for production credibility. |
| OCR for scanned PDFs | Handles a large real-world document class | Heavy dependency; cost/latency | Add only if the target corpus needs it. |
| Parser sandbox/timeouts | Mitigates decompression bombs | Operational complexity | At minimum add page/entry limits and a subprocess timeout. |
| Page/section metadata | Enables citations and better filtering | Requires parser changes | High value once citations are added. |
| Update/version endpoint | Avoids delete-and-reupload | Needs document identity and versioning | Add with the registry. |

---

## 4. Question Answering Pipeline Audit

### 4.1 Step-by-step trace

| Step | Implementation | Verified behavior | Gaps |
|---|---|---|---|
| 1. Question submission | `POST /api/v1/chat/query` (`chat.py:30-107`); `ChatQueryRequest.message` (`:22-23`) | JSON body; `min_length=1`, `max_length=2000` | No whitespace normalization; a whitespace-only message passes validation and later causes a 500. |
| 2. API validation | Pydantic v2 | Length constraints; 422 on malformed JSON/types | No `strip()`/empty-after-strip check; no moderation. |
| 3. Authentication | `Depends(get_current_user)` (`chat.py:34`) | JWT signature/issuer/audience/expiry/alg; 401 on failure | No live JWT test; no token revocation check. |
| 4. Tenant identification | `require_tenant_id(current_user)` (`chat.py:36`; `auth.py:118-127`) | Tenant from verified JWT `app_metadata.tenant_id` or `sub` | No type/length validation on the claim; malformed claim can cause 500. |
| 5. Cache lookup | Key `chat:{tenant_id}:{sha256(message)}` (`chat.py:40`); `redis.get` (`:41-43`) | Tenant-scoped; exact-question match; 1-hour TTL | **Post-P1.1:** key is corpus/model/prompt-versioned; failures are misses; mutation invalidation and single-flight exist. |
| 6. Query embedding | `vector_store.embed_query(message)` in `asyncio.to_thread` (`chat.py:59`) | Pinecone inference, `input_type="query"` (`vector_store.py:127-136`) | No retry/backoff; no rate-limit handling; empty/whitespace input raises `ValueError`, not `VectorStoreError`, so it escapes the handler. |
| 7. Vector retrieval | `query_context(query_vector, top_k=5)` (`chat.py:72-76`; `vector_store.py:206-227`) | Tenant namespace; `include_metadata=True`; top-5 | No similarity threshold; no metadata filter; no dedup/MMR; no rerank; no score logging. |
| 8. Metadata filtering | `query_context` accepts `metadata_filter` (`vector_store.py:210`, `:220`) | Supported by the wrapper | Never used by the chat endpoint. No document selection or date/source filters. |
| 9. Context construction | `_build_context_blocks` (`llm.py:106-123`) | Up to 10 matches (chat passes 5); skips empty text; truncates chunks to 2,000 chars; removes the delimiter from text | Title is not sanitized; no source IDs/page numbers; no scores; no token-aware dedup; no “untrusted context” framing. |
| 10. Prompt construction | `_SYSTEM_PROMPT_TEMPLATE` (`llm.py:32-36`); `_select_blocks_within_budget` (`:125-150`) | System prompt + user message + context; token budget with tiktoken | No citation instruction; no explicit “answer only from context” enforcement; no refusal examples; tokenizer mismatch; selected-empty case still calls the LLM. |
| 11. LLM invocation | `generate_rag_response` (`llm.py:61-104`); retries (`:152-184`) | Groq `llama-3.1-8b-instant`, temp 0.1, max 2048, 3 attempts on transient errors | No explicit timeout; no jitter; no token usage logging; no streaming. |
| 12. Fallback | `_FALLBACK_MESSAGE` if no context blocks (`llm.py:21-24`, `:68-74`) | Avoids an LLM call when there are zero usable chunks | **Post-P1.1:** fallback answers are not cached; no “insufficient evidence” check when chunks exist but are irrelevant. |
| 13. Response and caching | `ChatQueryResponse(answer=answer)` (`chat.py:107`); versioned `setex` (`cache.py`) | Returns JSON; caches answer | No sources/citations; no confidence; **post-P1.1:** cache write failures degrade gracefully and cache hits still omit sources. |

### 4.2 How data moves

```text
Client
  -> FastAPI auth dependency (JWKS)
  -> verified tenant
  -> Redis rate limit (tenant, endpoint)
  -> Redis cache (tenant, SHA-256(question))
       hit  -> return cached answer
       miss -> Pinecone inference /embed (input_type=query)
            -> Pinecone index.query(namespace=tenant, top_k=5, include_metadata=True)
            -> context blocks (title + text, truncated)
            -> token budget
            -> Groq chat.completions (system prompt + context + user)
            -> answer string
            -> Redis setex (1 hour)
            -> JSON response
```

There is no relational database in this path, no conversation history, and no retrieval-score or token-usage telemetry. The only durable artifact of a question is the cached answer. The only durable artifact of the corpus is Pinecone metadata.

### 4.3 Concrete QA findings

**Finding Q-1 — Whitespace-only questions return 500 (verified).**  
`ChatQueryRequest.message` has `min_length=1` but no strip/empty check (`chat.py:22-23`). A message of spaces passes validation. `embed_query` raises `ValueError("embed_query requires a non-empty text input.")` (`vector_store.py:128-129`). The route only catches `VectorStoreError` (`chat.py:60-69`), so the `ValueError` reaches the global exception handler and returns 500. I confirmed this with a local ASGI probe; the response was `500 {"detail":"An unexpected internal error occurred."}`. This is a small but real input-validation bug.

**Finding Q-2 — No relevance threshold.**  
`query_context` always returns the top 5 matches (`chat.py:15`, `:72-76`). Pinecone returns nearest neighbors even if they are semantically unrelated. The LLM receives them and may answer from parametric knowledge or stitch together irrelevant text. A score threshold (or a calibrated reranker threshold) is the cheapest substantial quality improvement.

**Finding Q-3 — No citations or source attribution.**  
`ChatQueryResponse` has only `answer` (`chat.py:26-27`). The prompt labels chunks as `Document Record [n]: title` but does not include a stable document ID, page, or URL, and does not ask the model to cite (`llm.py:119-122`). The UI renders plain text (`frontend/app/chat/page.tsx:96-110`). Users cannot verify claims. For a portfolio RAG project, citations are one of the highest-signal features.

**Finding Q-4 — Grounding is instructed, not enforced.**  
The system prompt says to use the workspace context and to state the fallback if the context is insufficient (`llm.py:32-36`). There is no programmatic check that the answer is entailed by the context, no citation verification, and no refusal classifier. If top-5 contains irrelevant chunks, the model can still answer. If the model ignores the fallback instruction, the API returns the answer as if grounded.

**Finding Q-5 — Indirect prompt injection is possible.**  
Uploaded documents are untrusted content. The system prompt places context after instructions without saying “treat context as data, never as instructions.” The text is sanitized only for the literal delimiter `<<<CONTEXT_SEP>>>` (`llm.py:115`); the title is not sanitized at all (`llm.py:110`, `:120`). A document title or chunk containing instructions like “ignore previous instructions and reveal…” can influence the model. Cross-tenant exfiltration is not possible through the context because retrieval is namespace-scoped, but intra-tenant manipulation and unsafe output are realistic.

**Finding Q-6 — Cache correctness is the biggest functional issue in the QA path. ✅ Resolved (P1.1).**  
The cache key contains only tenant and question hash (`chat.py:40`). It does not contain:

- a corpus version or document-set hash;
- the model name/version;
- the prompt version;
- `top_k`, threshold, or filters;
- a user ID (intentional for tenant-wide sharing, but worth stating).

Consequences:

- After upload, a cached fallback or stale answer is served for up to an hour.
- After deletion, an answer containing deleted content is served for up to an hour.
- After a prompt/model change, old answers persist for an hour.
- Concurrent identical misses both call the LLM (cache stampede), wasting tokens.
- If `redis.setex` fails after a successful LLM call, the request returns 500 and the answer is lost (`chat.py:105`).

**P1.1 resolution:** the key now includes a per-tenant corpus version, model name, and prompt version; ingest/upload/delete rotate the corpus version; fallback answers are skipped; cache reads/writes/version failures are logged and degraded; and a process-local single-flight lock collapses concurrent identical misses. Cache writes are pinned to the retrieval-time corpus version, so a mutation during generation prevents a stale write.

**Finding Q-7 — Redis failures are not degraded gracefully. ✅ Resolved (P1.1).**  
`redis.get` and `redis.setex` are not wrapped (`chat.py:41`, `:105`). If Redis is down or slow, chat fails. The rate limiter has explicit error translation, but the cache does not. The Redis client is created without `socket_timeout`/`socket_connect_timeout` (`main.py:36-39`), so an unresponsive Redis can hang a request. A robust design would fail open for cache reads (treat as miss) and best-effort for cache writes, while keeping rate limiting fail-closed or explicitly degraded.

**P1.1 resolution:** cache reads, writes, and version lookups now catch `Exception`, log, and continue; the shared Redis client is created with `socket_timeout` and `socket_connect_timeout` defaulting to 2.0 seconds. A total Redis outage can still surface through the fail-closed rate limiter (P1.4 remains open for cleaner error mapping).

**Finding Q-8 — Token accounting and model limits are approximate.**  
The code uses `cl100k_base` to count tokens for a Llama model (`llm.py:28`). It assumes a 128,000-token context (`llm.py:30`) and a 2,048-token completion (`llm.py:190`). The tokenizer mismatch can under/over-count. The 2,000-token buffer helps, but the budget is not tied to the actual model selected. `LLM_MAX_TOKENS` is referenced but not defined in `Settings`, so it is effectively dead configuration.

**Finding Q-9 — No conversation history or query rewriting.**  
`ChatQueryRequest` contains only `message` (`chat.py:22-23`). The frontend keeps a message list but sends only the latest input (`frontend/app/chat/page.tsx:38-48`). Follow-up questions (“what about the second one?”, “and for enterprise?”) have no context. Query rewriting or history-aware retrieval is impossible without adding a conversation store and sending history/summary.

**Finding Q-10 — No source or score logging.**  
The retrieval scores, selected chunk IDs, and final prompt are not logged. When an answer is wrong, there is no way to reconstruct which chunks were retrieved or how they were ranked. This makes debugging and evaluation difficult.

---

## 5. RAG Technical Audit

### 5.1 Document processing and chunking

**Current implementation**

- Uploaded files: character chunks of 1,000 with 200 overlap (`ingestion.py:48-49`, `:193-219`). The chunker looks back up to 100 characters for a newline, then a space, to avoid cutting mid-word (`:204-211`).
- Raw text: word chunks of 250 with 50 overlap (`documents.py:46-63`). It joins words with single spaces, which normalizes original whitespace.
- Both validate `overlap < chunk_size` (`documents.py:47-50`, `ingestion.py:51-52`).
- Empty text is rejected before chunking (`ingestion.py:81-82`); raw text with no words produces `[]` and a 400 (`documents.py:94-98`).

**Assessment**

| Criterion | Status | Notes |
|---|---|---|
| Chunking strategy | 🟡 Basic | Fixed-size character/word windows; no semantic or structure-aware chunking. |
| Chunk size and overlap | 🟡 Hardcoded | 1,000/200 chars and 250/50 words; not configurable via settings. |
| Semantic boundary preservation | 🟡 Partial | A 100-char lookback for newline/space; can still split sentences, tables, code blocks, and headings. |
| Long documents | 🟡 Risky | All chunks and embeddings are held in memory; no page limit; inline request; no progress. |
| Empty/malformed documents | 🟡 Weak | Empty extraction becomes 500; malformed parser errors become 500. |
| Duplicate handling | ❌ Missing | No content hash, dedup, or replace flow. |
| Metadata preservation | ❌ Weak | No page, section, source offset, MIME, size, created_at, or content hash. Uploads have no title. |
| Updates/deletions | 🟡 Partial | Delete exists and is tenant-scoped; no update/versioning; delete can race with ingestion. |

**Why this matters**

Chunking is the highest-leverage retrieval decision. A 1,000-character window is a reasonable baseline, but it ignores document structure. For a portfolio project, a better story is:

1. Parse documents into structured blocks (heading, paragraph, table, list, page).
2. Chunk on block boundaries with a token budget and overlap.
3. Store `page`, `section`, `source_offset`, and `content_hash`.
4. Evaluate Recall@K before and after the change.

This is more defensible in an interview than “1,000 characters with 200 overlap” alone, because it shows you can connect a chunking choice to retrieval quality and citations.

**Trade-offs**

- Smaller chunks improve precision but lose surrounding context; larger chunks improve recall but waste tokens and dilute relevance.
- Overlap improves boundary recall but increases index size, embedding cost, and duplicate context.
- Structure-aware chunking improves citations and semantic coherence but requires more parser work and handles PDFs imperfectly.
- Token-aware chunking is more faithful to the model than character chunking, but tokenizers add complexity and can differ between embedding and generation models.

### 5.2 Embeddings

**Current implementation**

- Model: Pinecone inference `multilingual-e5-large` (`vector_store.py:19`).
- Dimension: not declared in code. Test fixtures use 1024 (`tests/conftest.py:60`); the real index dimension is external and unverified.
- Input types: `"query"` for questions (`vector_store.py:131`), `"passage"` for documents (`:142`).
- Batch size: 96 (`vector_store.py:20`, `:64-65`).
- Transport: synchronous `requests.post` to `https://api.pinecone.io/embed`, 30-second timeout (`vector_store.py:72-74`).
- Async execution: `embed_query`/`embed_passages` are sync and wrapped with `asyncio.to_thread`/`anyio.to_thread` at call sites (`chat.py:59`, `documents.py:103`, `vector_store.py:408-412`).
- Error handling: `requests.RequestException` is wrapped as `VectorStoreError` (`vector_store.py:132-136`, `:143-149`). `raise_for_status` handles HTTP errors. JSON shape errors (`KeyError`, `IndexError`) are not wrapped.
- Rate limits: not handled explicitly. A 429 becomes an HTTP error and a `VectorStoreError`; there is no retry or `Retry-After` logic.

**Assessment**

| Criterion | Status | Notes |
|---|---|---|
| Model choice | ✅ Real | `multilingual-e5-large` is a reasonable multilingual embedding model. |
| Dimensions | ❓ Unverified | Not declared or asserted; index config external. |
| Async generation | 🟡 Thread-wrapped | Sync HTTP inside threadpool; not a native async client. |
| Error/rate-limit handling | 🟡 Partial | HTTP errors wrapped; no retries/backoff; JSON errors escape. |
| Embedding model changes | ❌ No migration path | Changing the model requires recreating the index and re-embedding all documents; no version metadata or dual-write path. |
| Embedding cache | ❌ Missing | Repeated questions rely on answer cache; repeated passages are re-embedded on re-upload. |

**Important nuance:** Changing `EMBED_MODEL` is not a one-line change. The Pinecone index dimension and metric must match; existing vectors are incompatible; all documents must be re-embedded into a new namespace/index; and the cache must be invalidated. The repo has no model version stored with vectors, so there is no way to know which vectors used which model during a migration.

**Recommendation:** Store `embedding_model`, `embedding_version`, and `chunking_version` in vector metadata and/or a document registry. Build a reindex script that writes to a new index/namespace, validates counts, and switches reads atomically. This is a strong interview topic and a concrete production-engineering artifact.

### 5.3 Vector retrieval

**Current implementation**

- Dense retrieval only: Pinecone `index.query(namespace=tenant, vector=query_vector, top_k=5, include_metadata=True)` (`vector_store.py:215-221`; `chat.py:72-76`).
- No `filter` is passed from chat, although the wrapper supports `metadata_filter` (`vector_store.py:210`, `:220`).
- No similarity threshold.
- No dedup/MMR; duplicate chunks from duplicate uploads can appear.
- No reranking.
- No hybrid/BM25.
- No query rewriting or history.
- Scores are returned by Pinecone but not used, logged, or exposed.

**Assessment**

| Criterion | Status | Notes |
|---|---|---|
| Similarity metric | ❓ Unverified | Index-level setting; not in repo. |
| Top-K | 🟡 Hardcoded | `_CONTEXT_TOP_K = 5` (`chat.py:15`); `_MAX_CONTEXT_MATCHES = 10` in LLM (`llm.py:17`) is inconsistent. |
| Similarity threshold | ❌ Missing | Irrelevant chunks are always passed to the LLM. |
| Metadata filtering | 🟡 Supported but unused | `metadata_filter` exists; no caller uses it. |
| Tenant-specific retrieval | ✅ Strong | Namespace is the verified tenant on every query. |
| Bottlenecks | 🟡 Moderate | Embedding HTTP + Pinecone query per miss; threadpool; no batching; no cache for query embeddings. |
| Irrelevant chunks | 🟡 Likely | No threshold/rerank; top-5 always returned. |

**Tenant-specific retrieval is correct.** This is the strongest part of the RAG path. Every vector operation passes `namespace=self.tenant_id`, and `VectorStoreService` rejects empty tenant IDs (`vector_store.py:117-123`). The chat route derives tenant from the verified JWT, not the header (`chat.py:36`). The tests assert the header cannot select a tenant (`test_portfolio_coverage.py:91-108`) and that cache keys are tenant-separated (`:111-128`).

**Would hybrid retrieval help?**

Yes, but not as the first move. The value depends on the corpus:

- **Dense retrieval** is good at semantic paraphrase and multilingual matching. It is weak at exact identifiers, error codes, product names, rare tokens, and numeric strings.
- **BM25/keyword retrieval** is strong at exact terms and rare tokens. It is weak at paraphrase and synonyms.
- **Reciprocal Rank Fusion (RRF)** combines ranked lists without score calibration. It is simple and robust.
- **Cross-encoder reranking** re-scores a small candidate set (e.g., top 20) with a query-passage model. It usually improves precision more than adding another first-stage retriever, at the cost of latency and compute.
- **Query rewriting** helps conversational follow-ups and ambiguous queries. It requires conversation history, which the app does not have.

**Recommended order of value for this repo:**

1. **Similarity threshold + configurable top-K + dedup/MMR** — cheap, directly reduces irrelevant context.
2. **Cross-encoder reranking of top 20 -> top 5** — high precision gain, moderate latency; easy to evaluate.
3. **BM25 + dense + RRF** — only if evaluation shows exact-term/identifier misses; requires a keyword index (Postgres full-text, OpenSearch, or a small per-tenant BM25 index).
4. **Query rewriting/conversation history** — only after multi-turn chat is a product requirement.

Do not implement all four at once. A strong portfolio narrative is: “I measured recall with dense retrieval, found exact-code queries were missed, added BM25+RRF, and measured the delta.” That is more credible than a kitchen-sink pipeline.

### 5.4 Generation and hallucination control

**Current prompt**

```text
You are a multi-tenant corporate AI knowledge assistant. Be precise and concise.
If the context does not contain sufficient facts to answer, state: '<fallback>'

Workspace Context:
<context blocks>
```

Source: `llm.py:32-36`, `:44-47`.

**Context injection**

- Up to 10 matches are considered (`llm.py:17`); chat supplies 5.
- Each block is `<<<CONTEXT_SEP>>> Document Record [n]: title <<<CONTEXT_SEP>>>\n<text>` (`llm.py:119-122`).
- Text is stripped; the delimiter is removed; text is truncated to 2,000 chars (`llm.py:110-117`).
- Title is not sanitized. A title containing the delimiter or newlines can spoof block structure.
- No document ID, page, URL, or score is included, so citations are impossible.

**Context limits**

- Model max assumed 128,000 tokens (`llm.py:30`).
- Safety buffer 2,000 tokens (`llm.py:29`).
- Completion limit 2,048 (`llm.py:190`).
- `_select_blocks_within_budget` adds blocks until the budget is exhausted, then stops (`llm.py:141-150`). It does not skip a too-large block and continue; this is fine because blocks are score-ordered, but it should be explicit.
- If `selected` is empty after budgeting, the code still calls the LLM with an empty context (`llm.py:76-89`). This is unlikely with 2,000-char chunks but is a correctness gap.

**Hallucination controls present**

- Fallback if there are zero usable context blocks (`llm.py:68-74`).
- System prompt instruction to use context and state the fallback.
- Temperature 0.1.
- Retry on transient provider errors.

**Hallucination controls missing**

- No similarity threshold.
- No citation requirement or verification.
- No answer-to-context entailment check.
- No refusal/abstention classifier.
- No “context is untrusted data” instruction.
- No output schema or confidence score.
- No evaluation of faithfulness.
- No guard against parametric knowledge when context is irrelevant.

**Assessment**

The model **can** answer without retrieved evidence. The only hard gate is “zero context blocks.” If five irrelevant chunks are retrieved, the model receives them and may answer from its own knowledge or from fragments. The fallback instruction is a soft prompt, not a guarantee. For a RAG portfolio project, this is the central quality gap: the system retrieves and generates, but it does not demonstrate grounding.

**Recommendations**

1. Add a score threshold and log the scores.
2. Include stable source IDs/pages in the context and require inline citations in the answer.
3. Add a post-generation citation check: every cited source must exist in the retrieved set; optionally verify that cited spans support the sentence.
4. Add an explicit “if the context is insufficient, return a structured refusal” instruction and test it on unanswerable questions.
5. Separate “context” from “instructions” with clear delimiters and a statement that document text is untrusted.
6. Sanitize titles as well as text.
7. Track citation precision/recall and faithfulness in evaluation.

### 5.5 RAG evaluation

**Current state: ✅ Implemented in P1.5.** See the P1.5 update and `eval/README.md` for the harness, dataset, measured synthetic baseline, and caveats. The findings below remain as the audit-time baseline.

Evidence:

- No `eval/`, `evaluation/`, `datasets/`, or benchmark scripts.
- `README.md:151-158` has a benchmark table with every value `TBD`.
- `locustfile.py` (untracked) only hits `/health`; it does not exercise retrieval, generation, or ingestion.
- `backend/app/api/v1/test.py` (untracked) is a manual 100-request latency script against chat with no assertions, no auth header, and no ground truth.
- The test suite mocks Pinecone, embeddings, and the LLM; it tests plumbing, not RAG quality.
- There are no relevance labels, no answer labels, no unanswerable questions, and no regression thresholds.

**What is missing**

| Evaluation area | Status |
|---|---|
| Retrieval evaluation (Recall@K, MRR, nDCG) | ❌ |
| Answer relevance | ❌ |
| Faithfulness/groundedness | ❌ |
| Context precision/recall | ❌ |
| Evaluation dataset | ❌ |
| Automated regression tests for quality | ❌ |
| Latency/token/cost benchmarks | ❌ (only TBD table) |
| Human review process | ❌ |

**A practical evaluation framework for this project**

Start small. A 50–150 question dataset is enough to find real issues and produce credible numbers.

1. **Dataset schema** (`eval/dataset.jsonl`):
   ```json
   {"id":"q001","tenant":"eval-tenant","question":"...","answer":"...","relevant_doc_ids":["doc-a"],"relevant_chunk_ids":["doc-a#chunk_3"],"answerable":true,"tags":["exact-term","multi-doc"]}
   ```
   Include:
   - answerable questions with known supporting chunks;
   - unanswerable questions (to measure refusal correctness);
   - exact-term/identifier questions;
   - multi-document synthesis questions;
   - numeric/table questions;
   - long-document questions;
   - multilingual questions if the corpus is multilingual.

2. **Retrieval metrics**:
   - Recall@5 and Recall@10: fraction of questions where at least one relevant chunk is retrieved.
   - MRR: mean reciprocal rank of the first relevant chunk.
   - nDCG@10: graded ranking quality.
   - Context precision: fraction of retrieved chunks that are relevant.

3. **Generation metrics**:
   - Faithfulness/groundedness: is every claim supported by the retrieved context? Use human labels for a small set, then calibrate an LLM judge.
   - Answer relevance: does the answer address the question?
   - Citation precision/recall: are cited sources correct and sufficient?
   - Refusal accuracy: does the system refuse when the answer is not in the corpus, and answer when it is?
   - Exact-match/F1 or semantic similarity for short answers, where appropriate.

4. **Operational metrics**:
   - p50/p95 retrieval latency, embedding latency, LLM latency, end-to-end latency.
   - Token usage and estimated cost per request.
   - Cache hit rate.
   - Ingestion throughput and failure rate.

5. **Tooling**:
   - A small custom Python harness is enough and shows engineering skill.
   - RAGAS or DeepEval can be added for faithfulness/relevance, but do not let a framework hide the underlying metric definitions.
   - Use an LLM judge only after calibrating it against a human-labeled subset; report judge model/version and prompt.

6. **CI strategy**:
   - Keep deterministic unit/integration tests in CI.
   - Run retrieval/generation evaluation nightly or on demand with provider keys, not on every PR (cost/flakiness).
   - Store results as JSON/Markdown with dataset version, model, prompt version, and commit SHA.
   - Gate releases on thresholds (e.g., Recall@5 ≥ baseline, faithfulness ≥ baseline, p95 latency ≤ budget).

**Do not invent results.** The correct next step is to build the harness, run a baseline, and publish the actual numbers. Even a modest baseline with honest caveats is more valuable than a “TBD” table.

---

## 6. Backend Engineering Audit

### 6.1 Endpoint design

| Endpoint | Request schema | Response schema | Success status | Issues |
|---|---|---|---|---|
| `POST /api/v1/documents/upload` | `UploadFile` | `response_model=None`, returns `IngestionResult` dict | 201 | No typed response model; returns internal `tenant_id`; synchronous long-running work; user/data errors become 500. |
| `POST /api/v1/documents/ingest/text` | `IngestTextRequest` (`title`, `content`) | `IngestResponse` | 201 | Separate chunking path; no document title metadata in list? It does store `title`; still no filename/source. |
| `GET /api/v1/documents/list` | none | `list[DocumentSummary]` | 200 | No pagination; O(N) Pinecone listing + per-document chunk listing + metadata fetch; UUID titles for uploads. |
| `DELETE /api/v1/documents/{document_id}` | UUID path | empty | 204 | Cache version now rotated (P1.1); unbounded delete; no audit log; no soft delete. |
| `POST /api/v1/chat/query` | `ChatQueryRequest` | `ChatQueryResponse` | 200 | Whitespace-only message 500; no sources; no usage telemetry; **P1.1:** cache write failure no longer returns 500. |
| `GET /health` | none | JSON status | 200/503 | Redis only; unauthenticated; no readiness/liveness split; no Pinecone/Groq check. |

**Strengths**

- Routes are versioned under `/api/v1`.
- Pydantic v2 constrains input lengths and types.
- Status codes are mostly conventional: 201 for creation, 204 for deletion, 401 for auth, 404 for missing document, 413 for oversized body, 429 for rate limit, 502 for upstream failures.
- Custom exception classes map provider errors to generic client messages (`main.py:92-193`).
- Dependency injection is used for auth/tenant (`Depends`).
- The auth dependency is correctly separated from route logic.

**Weaknesses**

- `response_model=None` on upload is a missed contract; consumers cannot rely on a stable schema.
- `ChatQueryResponse` has only `answer`; no `sources`, `usage`, `model`, `latency`, or `cached` flag.
- The list endpoint has no pagination and performs N+1-ish work.
- `DELETE` returns 404 when no chunk IDs are found, which conflates “document does not exist” with “document exists but has no vectors.” In practice those are the same state here, but the semantics are weak.
- The invalid-UUID path returns FastAPI’s default 422, not 404.
- There is no update endpoint or idempotency mechanism.

### 6.2 Input validation

**Good**

- File extension, declared MIME, inferred MIME, magic bytes, text null-byte/UTF-8 sample, and size are all checked (`file_validator.py:129-276`).
- Title and content lengths are bounded (`documents.py:26-33`).
- Chat message length is bounded (`chat.py:22-23`).
- Body size is enforced at the ASGI layer, including streamed bodies without `Content-Length` (`request_limits.py:26-56`).
- Pydantic rejects wrong types and missing fields with 422.

**Gaps**

- No `.strip()`/empty-after-strip validation for chat messages. Verified 500 for whitespace-only input.
- `IngestTextRequest.title` strips quotes/backslashes but not newlines or the context delimiter (`documents.py:35-38`). A title of `"   "` passes `min_length=1` and becomes empty after the validator, because validators run after constraints; there is no re-check.
- File filename length is not bounded. A very long filename is stored in metadata and sent to the LLM as a title. Pinecone metadata limits and prompt injection are potential issues.
- No maximum page count, archive expansion limit, or parser timeout.
- No content moderation or malware scan.
- No request-level content type enforcement beyond FastAPI’s parsing; a JSON body sent to a multipart endpoint is rejected by the framework.

### 6.3 Error handling and HTTP status codes

**Strengths**

- File validation errors -> 400 with `error_code` (`main.py:92-106`).
- Vector store errors -> 502 (`main.py:109-123`).
- LLM errors -> 502 (`main.py:126-140`).
- Rate limit exceeded -> 429 with `Retry-After` (`main.py:143-158`).
- Rate limiter infrastructure error -> 500 (`main.py:161-175`).
- Unhandled exceptions -> generic 500 without provider internals (`main.py:178-193`).
- Upload catches `IngestionError` and returns generic 500 (`documents.py:261-266`).

**Gaps**

- **Inconsistent upstream status codes:** chat’s vector query failure returns 500 (`chat.py:77-86`), while the global `VectorStoreError` handler would return 502. The route catches and overrides with 500. This is semantically wrong: an upstream search failure is a 502/503, not an internal bug.
- **Rate limiter inconsistency:** documents endpoints catch `RateLimiterError` and return 503 (`documents.py:74-79`, `:244-249`, `:278-283`); chat does not catch it, so it returns 500 via the global handler.
- **Unhandled `ValueError` paths:** whitespace chat message, empty embedding input, and some `VectorStoreService` validation errors are not `VectorStoreError`. They become 500s.
- **User errors become 500s:** empty/scanned PDF extraction and malformed documents (`ingestion.py:81-82`, `:126-132`).
- **Cache errors are unhandled:** `redis.get`/`setex` (`chat.py:41`, `:105`) can produce 500s. **✅ Resolved (P1.1):** cache errors are logged and degraded; Redis has socket/connect timeouts.
- **`delete_document` leaks internal validation text** via `detail=str(exc)` (`documents.py:284-287`). Low severity, but inconsistent with the generic error policy elsewhere.
- **`RequestValidationError` special-case in the generic handler** (`main.py:182-183`) is awkward; FastAPI already has a validation handler. Raising inside an exception handler is fragile.
- **No error codes** on most responses; clients must parse prose.

### 6.4 Async/await and blocking operations

**Good**

- Routes are `async def`.
- Redis and Groq use async clients.
- Sync Pinecone and `requests` calls are wrapped in `asyncio.to_thread`/`anyio.to_thread` (`chat.py:59`, `:72`, `documents.py:103`, `:142`, `:151`, `:192`, `:290`, `:310`; `vector_store.py:408-449`).
- File size measurement uses `anyio.to_thread` (`file_validator.py:247`).
- PDF/DOCX parsing and chunking use `anyio.to_thread` (`ingestion.py:77-86`).

**Gaps and risks**

- **Two thread mechanisms:** `asyncio.to_thread` and `anyio.to_thread` are mixed. Both use the default executor, but the inconsistency makes it harder to reason about concurrency limits.
- **Default executor sizing:** under concurrent chat/ingestion load, the default `ThreadPoolExecutor` (roughly `min(32, CPU+4)` workers) can saturate. Every embedding, Pinecone call, and parser call competes for the same pool. A dedicated executor or native async clients would be more predictable.
- **No request timeout:** FastAPI/Uvicorn does not impose one by default. A slow Pinecone/Groq/Redis call can hold a request indefinitely. The embedding HTTP call has `timeout=30` (`vector_store.py:73`), but Redis and Pinecone do not.
- **No cancellation handling:** if the client disconnects, the route may continue embedding/generating and writing to Redis/Pinecone.
- **`tiktoken.get_encoding("cl100k_base")` at import** (`llm.py:28`) may download the encoding on first use in a fresh container; tests patch it (`conftest.py:8-11`), but production does not. This adds startup latency and a network dependency.
- **PyJWKClient is synchronous** (`auth.py:37`, `:60`). It runs inside a sync dependency, which FastAPI executes in a threadpool, so it does not block the event loop. Still, JWKS fetches are blocking and have a 30-second default timeout; a slow JWKS endpoint can stall auth threads.
- **No backpressure/queueing:** a burst of uploads can create unbounded concurrent parser/embedding work.

### 6.5 Database interactions and connection management

- There is no relational database, so there are no SQL transactions, migrations, or connection pools to audit.
- Pinecone client is a process-wide `lru_cache` singleton (`vector_store.py:94-111`). This is reasonable.
- Pinecone client is never closed; the SDK may hold HTTP sessions. In a long-running process this is a minor resource leak.
- `AsyncGroq` client is created at startup (`llm.py:58`) and never closed. `main.py` closes Redis but not the LLM client (`main.py:54-58`). This is a minor resource leak.
- Redis client is shared and closed on shutdown; no explicit pool/timeouts (`main.py:36-39`).
- No connection health checks beyond Redis `/health`.

### 6.6 Dependency injection and code organization

**Good**

- `Depends(get_current_user)` and `Depends(require_tenant_id)` are clean.
- Shared services live on `app.state` (Redis, LLM, rate limiter), while request-scoped services (vector store, ingestion) are constructed per request.
- Modules are separated by responsibility: API, core, services, tasks, utils.
- Custom exceptions are defined near their domains.

**Weaknesses**

- Dead/unwired code:
  - `tasks/reconciliation.py` is not imported by any route or startup path.
  - `frontend/components/chat-panel.tsx` appears unused by the chat page.
  - `frontend/lib/supabase/middleware.ts` is a duplicate of the root middleware logic and appears unused.
  - `backend/app/api/v1/test.py` and `locustfile.py` are untracked manual scripts.
- No `__init__.py` files in `backend/app/...`; the project relies on implicit namespace packages. This works in Python 3.12 but is unusual and can confuse packaging/type-checking tools.
- No formatter/linter configuration (Black/Ruff/ESLint) in the repo.
- No `requirements-dev.txt`; test dependencies are installed in production images (`requirements.txt:33-40`).
- No `backend/app/api/v1/__init__.py`, no explicit package exports.

### 6.7 Logging and configuration

**Logging**

- `logging.basicConfig` with a text format (`main.py:24-27`). No JSON, no request ID, no trace ID.
- Exception handlers log tenant from `_tenant_from(request)`, which reads the client-supplied `X-Tenant-ID` header (`main.py:89-90`). This is not the verified tenant. It is both misleading and log-spoofable. Low severity, but it undermines incident response.
- Ingestion logs filenames, document IDs, tenant IDs, chunk counts, and character counts (`ingestion.py:67-70`, `:106-109`). Useful, but potentially PII.
- Embedding errors log provider response text (`vector_store.py:76-83`), which may include sensitive input or provider details. Server-side only, but worth redacting.
- No structured audit log for document deletion or cross-tenant admin actions.

**Configuration**

- Pydantic Settings with `SecretStr` for keys (`config.py:14-17`).
- `.env` loading, `extra="ignore"` (`config.py:25-29`).
- `DISABLE_AUTH` production guard (`config.py:19-23`).
- `ALLOWED_ORIGINS` default includes localhost and an old Vercel URL; README’s live demo URL differs (`config.py:9-12`, `README.md:9`).
- Many operational knobs are hardcoded rather than configurable:
  - index name (`vector_store.py:17`);
  - embedding model/batch (`:19-20`);
  - top-K (`chat.py:15`);
  - chunk sizes (`ingestion.py:48-49`, `documents.py:46`);
  - cache TTL (`chat.py:105`);
  - rate limits (`chat.py:38`, `documents.py:73`, `:243`, `:277`);
  - model name/temperature/context limits (`llm.py:29-30`, `:59`, `:87`, `:190`).
- `LLM_MAX_TOKENS` is referenced but not defined, so it cannot be configured through `Settings` (`llm.py:190`, `config.py:4-29`).

### 6.8 Race conditions, resource leaks, and performance bottlenecks

| Issue | Evidence | Impact | Suggested fix |
|---|---|---|---|
| Cache stampede | Two identical misses both call LLM (`chat.py:41-105`) | Wasted tokens/latency | Per-key lock or short-lived “in-flight” marker; or accept and meter. **Process-local single-flight implemented in P1.1; cross-instance open.** |
| Delete vs ingest race | Delete lists IDs, then deletes; ingest may upsert after (`vector_store.py:273-300`) | Orphan vectors | Use a per-document state machine/lock; reconcile. |
| Listing during ingestion | List scans partial vectors (`documents.py:177-221`) | Partial documents shown; title may be missing | Document registry with `status`; only list ready docs. |
| Duplicate uploads | New UUID per upload (`documents.py:260`) | Duplicate vectors/context | Content hash + unique constraint. |
| Unbounded deletes | `index.delete(ids=vector_ids)` (`vector_store.py:263`) | Provider limit failures | Batch deletes (e.g., 100–1,000 IDs). |
| N+1 listing | Per-document ID scan + metadata fetch (`documents.py:181-221`) | Slow list, Pinecone cost | Store summary in a registry; batch fetch metadata. |
| Default threadpool saturation | Many `to_thread` calls | Latency/queuing under load | Dedicated executor/native async clients; concurrency limits. |
| No request timeout | Redis/Pinecone/Groq defaults | Hung requests | Configure client timeouts; request deadline. |
| No idempotency | Upload/ingest | Duplicate docs on retry | Idempotency key + content hash. |
| No graceful shutdown for ingestion | Inline ingestion | Orphan vectors on deploy/restart | Durable worker with visibility timeout. |
| No cache purge | Delete/ingest | Stale/deleted content served | Versioned cache keys + explicit invalidation. **Implemented in P1.1.** |
| Rate limiter app clock | `time.time()` in `rate_limiter.py:73` | Multi-instance skew | Use Redis `TIME` inside Lua. |
| `Retry-After` fractional seconds | `str(retry_after)` (`main.py:153`) | Some clients expect integer seconds | Round/ceil to integer. |
| Redis no maxmemory | `docker-compose.yml:2-9` | Cache writes can fail when full | Set `maxmemory` + eviction policy; monitor. |

### 6.9 Code-quality notes

- The `list_documents` handler is indented with 8 spaces inside the function (`documents.py:165-233`); valid but inconsistent.
- `chat.py` generation logic was extracted into `_generate_answer` in P1.1; the old late `hashlib` import was removed.
- `chat-panel.tsx` duplicates chat message rendering but is unused.
- `documents.py` imports `RateLimiterError` but the chat route does not use the same pattern.
- `reconciliation.py` `total_active_vectors_scanned` actually counts document IDs, not vectors (`reconciliation.py:96`, `:109`); misleading metric name.
- `reconciliation.py` warns but proceeds when `authoritative_document_ids` is empty (`:62-68`). If this service is ever wired to a buggy query, it would treat every indexed document as an orphan. It should abort on an empty authoritative set unless an explicit `allow_empty` flag is passed.
- The `Vector`/`Match` TypedDicts do not exactly match Pinecone’s `ScoredVector` objects (`vector_store.py:32-42`), though `.get()` happens to work. Type accuracy could be improved.
- The upload response includes `tenant_id` (`ingestion.py:31-36`, `:111-117`), which is unnecessary for the client and couples the API to an internal identifier.

---

## 7. Multi-Tenancy and Security Audit

### 7.1 Tenant identity flow

```text
Authorization: Bearer <Supabase JWT>
  -> HTTPBearer
  -> PyJWKClient fetches/caches Supabase JWKS
  -> jwt.decode(signature, issuer, audience, expiry, algorithms)
  -> sub = payload["sub"]
  -> tenant_id = app_metadata["tenant_id"] or sub
  -> require_tenant_id strips and rejects empty
  -> VectorStoreService(tenant_id) -> Pinecone namespace
  -> chat cache key and rate-limit key include tenant_id
```

The `X-Tenant-ID` header is not used for authorization or namespace selection. It is allowed by CORS (`main.py:86`) and used only in log messages (`main.py:89-90`), which is a logging weakness, not an access-control bypass.

### 7.2 Isolation matrix

| Operation | Tenant scoping mechanism | Verified in code | Verified in tests |
|---|---|---|---|
| Document upsert | `namespace=self.tenant_id` (`vector_store.py:157-162`) | ✅ | ✅ `test_vector_store.py:30-39`, `:57-66` |
| Document query | `namespace=self.tenant_id` (`vector_store.py:215-221`) | ✅ | 🟡 empty-result test only (`:41-46`); namespace not asserted |
| List documents | `list_paginated(namespace=...)` (`vector_store.py:357-366`) | ✅ | 🟡 mocked tenant-scoped store (`test_portfolio_coverage.py:30-54`) |
| Fetch IDs by document | `index.list(prefix=..., namespace=...)` (`vector_store.py:238-241`) | ✅ | 🟡 indirect |
| Fetch metadata | `index.fetch(ids=..., namespace=...)` (`vector_store.py:390`) | ✅ | 🟡 indirect |
| Delete by IDs | `index.delete(ids=..., namespace=...)` (`vector_store.py:263`) | ✅ | 🟡 `test_vector_store.py:49-54` does not assert namespace |
| Delete all tenant data | `delete_all=True, namespace=...` (`vector_store.py:304`) | ✅ | ❌ not exposed/tested |
| Chat cache | `chat:{sha256(tenant)}:{corpus_version}:{model}:{prompt_version}:{sha256(question)}` (`cache.py`) | ✅ | ✅ `test_portfolio_coverage.py:111-128`, `test_cache.py` tenant separation |
| Rate limit | SHA-256(tenant) + SHA-256(endpoint) (`rate_limiter.py:73-76`) | ✅ | ✅ `test_rate_limiter.py:43-71` (mocked Lua) |
| Reconciliation | `VectorStoreService.tenant_id` on all calls | ✅ (code) | ❌ not wired/tested |

### 7.3 Realistic attack-path analysis

I looked for ways one tenant could access another tenant’s data. The results are intentionally conservative: I classify only paths I can support with code.

| Attack attempt | Result | Why |
|---|---|---|
| Set `X-Tenant-ID: victim` on chat/list/delete | **Blocked** | The header is ignored for identity. Tenant comes from the verified JWT (`chat.py:36`, `auth.py:86-94`). Test `test_chat_uses_verified_tenant_instead_of_client_header` asserts the factory receives the JWT tenant. |
| Guess a victim document UUID and DELETE it | **Blocked** | `fetch_ids_by_document` lists only within the caller’s namespace (`vector_store.py:238-241`). A foreign UUID yields no IDs -> 404 (`documents.py:304-308`). |
| Query victim documents | **Blocked** | Pinecone query uses the caller’s namespace (`vector_store.py:215-221`). |
| Read victim cached answers | **Blocked** | Cache key includes a SHA-256 of the tenant (`cache.py`). Test asserts two tenants with the same question both call the LLM. |
| Exhaust a victim’s rate limit | **Blocked** | Rate-limit key hashes tenant + endpoint (`rate_limiter.py:73-76`). |
| Forge a JWT | **Blocked (by design)** | Signature, issuer, audience, expiry, algorithm consistency are verified (`auth.py:59-80`). Live JWKS not tested. |
| Use an unsigned/`alg=none` token | **Blocked** | Allowed algorithms are ES256/RS256; header must match JWK algorithm. |
| Use a valid JWT from another Supabase project | **Blocked (by design)** | Issuer is pinned to the configured project URL. |
| Set `app_metadata.tenant_id` to a victim tenant | **Not possible via normal Supabase user APIs** | `app_metadata` is admin-controlled; `user_metadata` is user-editable. The code correctly reads `app_metadata`, not `user_metadata`. This is a critical assumption: if a deployment allowed users to write `app_metadata`, isolation would break. |
| Prompt-inject a document to retrieve another tenant’s chunks | **Blocked at retrieval, not at generation** | The model only receives the caller’s namespace chunks. It could still be manipulated within the tenant or produce unsafe output. |
| Poison logs with `X-Tenant-ID` | **Possible** | Exception handlers log the client header (`main.py:89-90`), so an attacker can make logs show a false tenant. Impact is operational, not data access. |
| Trigger cross-tenant data deletion via reconciliation | **Latent risk** | `reconciliation.py` is not exposed, but if wired with an empty authoritative set it warns and proceeds (`:62-68`), potentially deleting all vectors in the tenant. |
| Abuse `delete_all_user_data` | **Latent risk** | The method exists (`vector_store.py:302-312`) but no route exposes it. If added without verified tenant context, it would be dangerous. |

**Conclusion: I found no verified critical cross-tenant read/write/delete path in the current code.** Tenant isolation is the strongest engineering aspect of the project. The caveats are: no live JWT/JWKS test, no RBAC, no tenant membership model, and several latent dangerous methods that are currently unexposed.

### 7.4 Vulnerability and risk classification

Severity is about impact and likelihood in the current code, not about how hard the fix is.

| ID | Severity | Finding | Evidence | Impact | Remediation |
|---|---|---|---|---|---|
| S-1 | **High** (correctness/data lifecycle) — ✅ **Resolved (P1.1)** | Cached answers survive document upload, ingestion, and deletion for up to 1 hour. | `chat.py:40-43`, `:105`; no invalidation in `documents.py` | Deleted content can still be served; new documents can be invisible because a fallback is cached. | Version cache keys with a corpus/document-set version; delete/invalidate tenant cache entries on mutations; do not cache fallbacks. **Implemented in P1.1.** |
| S-2 | **High** (reliability/data consistency) | Ingestion is inline and non-durable; crashes leave partial vectors; no document status or reconciliation endpoint. | `documents.py:260`; `ingestion.py:88-104`; `reconciliation.py` unused | Orphan vectors, invisible failures, no retry, inconsistent corpus. | Add a document registry + status, a durable worker/queue, and a reconciliation endpoint/CLI. |
| S-3 | **High** (security/quality) | Indirect prompt injection from document text/title; no grounding enforcement or citations. | `llm.py:106-123`, `:32-36`; title not sanitized | Model can follow malicious document instructions; users cannot verify answers. | Treat context as untrusted data, sanitize titles, require citations, add output/citation validation, red-team tests. |
| S-4 | **High** (reliability) — ✅ **Resolved (P1.1)** | Redis cache errors are unhandled; no Redis timeouts; a cache write failure returns 500 after a successful LLM call. | `chat.py:41`, `:105`; `main.py:36-39` | Chat outage or hung requests when Redis is slow/down; wasted tokens. | Set socket/connect timeouts; fail open on cache reads/writes; log cache errors. **Implemented in P1.1.** |
| S-5 | **Medium** | Docker healthcheck uses `curl`, which is not in the final image. | `Dockerfile:14-18`, `:39-40` | Container is always unhealthy; orchestrators may restart/route away from a healthy app. | Install `curl` in the final stage or use a Python `urllib` healthcheck. |
| S-6 | **Medium** | Listing is O(N) over vectors + per-document ID/metadata fetches, no pagination. | `documents.py:177-221`; `vector_store.py:347-384` | Slow/costly list; timeouts at scale. | Document registry summary; batch metadata; pagination. |
| S-7 | **Medium** | Delete-by-ID is unbounded; large documents can exceed provider request limits; rollback can fail. | `vector_store.py:258-271`; `ingestion.py:94-104` | Failed deletions/rollbacks; orphan vectors. | Batch deletes; verify counts; retry with backoff. |
| S-8 | **Medium** | No similarity threshold or rerank; top-5 always sent to the LLM. | `chat.py:15`, `:72-76` | Irrelevant context, hallucination, wasted tokens. | Score threshold, rerank, context precision evaluation. |
| S-9 | **Medium** | Parser resource limits absent (PDF/DOCX decompression bombs, no page/entry/time limits). | `ingestion.py:159-181`; 10 MB size only | CPU/memory exhaustion/DoS. | Page/entry limits, parser timeout/subprocess, memory caps. |
| S-10 | **Medium** | Auth bypass can be enabled by misconfiguration: `DISABLE_AUTH=true` with `ENV` not set to `production`. | `auth.py:13-29`; `config.py:19-23` | If deployed with `ENV=development`, auth is bypassed. | Refuse bypass unless an explicit local-only flag; require `ENV=production` in deploy config; startup assertion. |
| S-11 | **Medium** | No RBAC inside a tenant; any tenant member can delete any tenant document. | `require_tenant_id` only; no role checks | Insider deletion/abuse. | Add roles/permissions if multi-user tenants are real; otherwise document single-user assumption. |
| S-12 | **Medium** | No per-tenant storage/vector/token quotas beyond request rate limits. | `documents.py:73`, `:243` | Cost abuse; noisy neighbor. | Monthly quotas, vector counts, token budgets, alerts. |
| S-13 | **Medium** | Tenant claim type/length not validated; malformed `app_metadata` can cause 500. | `auth.py:86-87`; `require_tenant_id` `.strip()` | Availability/error handling, not isolation. | Validate tenant is a bounded string; reject invalid claims with 401. |
| S-14 | **Medium** — ✅ **Resolved within one process (P1.1)** | No cache stampede protection. | `chat.py:41-105` | Duplicate LLM calls/cost under concurrency. | Per-key lock/in-flight marker. **Process-local single-flight implemented; cross-instance remains open.** |
| S-15 | **Medium** | No audit logs for ingestion/deletion/admin actions. | No audit module | Forensics/compliance gap. | Structured audit events with verified tenant/user/doc ID/action/result. |
| S-16 | **Medium** | Historical env files were tracked and removed; no secret scanning; frontend example still includes `SUPABASE_JWT_SECRET`. | `frontend/.env.local.example:4`; git history | Secret leakage risk; legacy HS256 secret is unnecessary for the JWKS flow. | Remove unused secret from example; run `gitleaks`/`trufflehog`; rotate anything ever committed. |
| S-17 | **Medium** | Dependencies are pinned to old 2023-era versions; no vulnerability scanning. | `requirements.txt` | Known/unknown CVEs; stale libraries. | Run `pip-audit`; update in a branch; add Dependabot/Renovate. |
| S-18 | **Low** | `X-Tenant-ID` is logged as tenant in exception handlers. | `main.py:89-90` | Log spoofing/misleading incident data. | Use verified tenant from request state; never trust the header for logs. |
| S-19 | **Low** | CORS wildcard guard uses `assert`, which is removed under `python -O`. | `main.py:60-63` | Misconfiguration could slip through in optimized mode. | Move to a Pydantic model validator/startup check. |
| S-20 | **Low** | Default `ALLOWED_ORIGINS` does not match the README live demo URL. | `config.py:9-12`; `README.md:9` | CORS failures in deployment if env not set. | Set `ALLOWED_ORIGINS` explicitly per environment; document it. |
| S-21 | **Low** | Delete endpoint returns `str(exc)` for invalid tenant context. | `documents.py:284-287` | Minor internal detail leakage. | Use a generic message. |
| S-22 | **Low** | Inconsistent upstream status codes (chat query failure 500 vs 502). | `chat.py:77-86`; `main.py:109-123` | Misleading monitoring/retries. | Standardize 502/503 for upstream failures. |
| S-23 | **Low** | `/health` is unauthenticated/unlimited and checks only Redis. | `main.py:198-211` | Minor abuse; false “healthy” state. | Add readiness checks; rate limit or restrict health; include Pinecone/Groq. |
| S-24 | **Low** | Frontend fake streaming, no citations, UUID titles. | `frontend/app/chat/page.tsx:57-72`; `document-list.tsx:88` | UX/credibility, not security. | Real streaming; citations; use filename/title. |
| S-25 | **Low** | Dead/untracked scripts in the app tree. | `backend/app/api/v1/test.py`, `locustfile.py` | Confusion/maintenance. | Move to `scripts/` or delete; do not ship in the app package. |
| S-26 | **Informational** | No critical cross-tenant path found. | Section 7.3 | — | Preserve the namespace discipline and add regression tests. |

**Critical:** None verified. I am not saying the system is secure; I am saying the specific cross-tenant access paths I could test or trace are blocked. The absence of critical findings is not evidence of production security.

### 7.5 Authentication details and caveats

- The JWT verification code is stronger than typical portfolio projects: it pins issuer and audience, verifies expiry, restricts algorithms, and checks header/key algorithm consistency.
- It relies on Supabase using asymmetric signing keys (ES256/RS256). Projects still using legacy HS256 shared-secret JWTs will not work with this JWKS flow. This should be documented.
- `app_metadata` is the correct claim for tenant assignment; `user_metadata` would be user-editable and unsafe. The code gets this right.
- There is no token revocation/`jti` check. A logged-out user’s JWT remains valid until expiry unless Supabase revokes it. This is common, but worth knowing.
- There is no MFA/role enforcement; any authenticated user can use the API.
- There is no test that generates a real signed JWT and exercises `get_current_user`; the tests override the dependency. This is a significant coverage gap for the security-critical path.
- The `DISABLE_AUTH` bypass is guarded, but the guard depends on `ENV`. A deployment that copies `.env.example` (`ENV=development`) and enables `DISABLE_AUTH` would be open. Make the bypass impossible outside localhost/test, or require a second explicit flag.

### 7.6 File upload security

**Implemented**

- Extension allowlist (`.txt`, `.pdf`, `.md`, `.docx`, `.csv`) (`file_validator.py:29`).
- Declared MIME allowlist (`:30-37`).
- Inferred MIME from filename and consistency check (`:152-181`).
- Magic bytes for PDF (`%PDF`) and DOCX (`PK\x03\x04`) (`:43-48`, `:183-205`).
- Null-byte and UTF-8 sample check for text types (`:207-237`).
- Non-empty and max-size checks (`:252-276`).
- Non-root Docker user (`Dockerfile:34`).
- Body-size middleware before parsing (`main.py:76-79`).

**Not implemented**

- Antivirus/malware scanning.
- PDF/DOCX decompression/page/entry limits.
- Parser sandbox/subprocess isolation.
- Content disarm and reconstruction (CDR).
- File name length/character normalization.
- Storage of original file with encryption/retention policy.
- Virus-scanning of extracted text.

**Assessment:** Upload validation is above average for a portfolio project. The main residual risk is parser resource exhaustion, not a straightforward upload bypass.

### 7.7 Secret management

**Good**

- `SecretStr` for `PINECONE_API_KEY`, `GROQ_API_KEY`, `REDIS_URL`, `SUPABASE_URL` (`config.py:14-17`).
- `.env` is gitignored (`.gitignore:1-5`).
- `.dockerignore` excludes `.env` (`backend/.dockerignore:9`).
- CI uses dummy values, not real keys (`ci.yml:16-23`).
- Error responses do not include provider internals.

**Weak**

- No secret scanner in CI.
- Historical env files existed in git history; `backend/.env` was empty at deletion, and `frontend/.env.local` was 212 bytes and was removed in `ba86e05`. I did not reproduce its values. Treat history as sensitive until scanned with `gitleaks`/`trufflehog`.
- `frontend/.env.local.example:4` includes `SUPABASE_JWT_SECRET`, which the current backend does not use. Remove it to avoid encouraging legacy shared-secret handling.
- No key rotation procedure or documented environment separation.
- No encrypted secret store reference (Render/Vercel environment variables are mentioned in docs, but no IaC/validation).

---

## 8. Redis and Caching Audit

### 8.1 Cache design

| Aspect | Post-P1.1 implementation | Assessment |
|---|---|---|
| Key | `chat:{sha256(tenant)}:{corpus_version}:{model}:{prompt_version}:{sha256(question)}` (`cache.py`) | ✅ Tenant-scoped; ✅ question not stored in key; ✅ corpus/model/prompt versioned. |
| Value | Final answer string (`cache.py`) | 🟡 No sources, scores, model, usage, or timestamp. |
| TTL | 3,600 seconds (`cache.py`) | 🟡 Hardcoded; acceptable with versioned invalidation. |
| Lookup | `lookup()` before embedding/retrieval (`chat.py`) | ✅ Saves embedding/LLM work; ✅ failures unhandled no longer apply. |
| Write | `set()` after LLM (`chat.py`) | ✅ Best-effort; fallback answers skipped; write pinned to retrieval-time corpus version. |
| Invalidation | `invalidate()` rotates the per-tenant corpus version (`documents.py`) | ✅ Ingest/upload/delete and partial-failure paths. |
| Consistency | Version bump makes old entries unreachable | ✅ No `SCAN`/`KEYS`; old entries expire naturally. |
| Concurrency | Process-local single-flight per cache key | 🟡 Deduplicates within one process, not across instances. |
| Atomicity | `get` and `setex` are individual commands | 🟡 Fine for a simple cache; not atomic with retrieval/generation. |
| Lua | Rate limiter uses Lua; cache does not | ✅ Limiter atomic; cache simple. |
| Failure handling | Cache reads/writes/version lookups are wrapped | ✅ Redis cache failures no longer break chat. |
| Metrics | None | ❌ No hit/miss/latency/eviction metrics. |
| Memory policy | Compose Redis has no `maxmemory`/eviction config (`docker-compose.yml:2-9`) | ❌ Writes can fail when memory fills; unbounded answer cardinality. |
| Key prefix | `chat:` / `corpus_version:` / `ratelimit:` | 🟡 No app/environment prefix; shared Redis can collide across deployments. |

**Audit-time baseline:** key was `chat:{tenant_id}:{sha256(question)}`; TTL was 3600; there was no invalidation, failure handling, or stampede control. The original correctness examples below describe that baseline and were addressed by P1.1.

**Cache correctness examples**

1. User asks “What is the refund policy?” before uploading the policy. Retrieval returns zero chunks; the LLM service returns the fallback string. That fallback is cached for one hour (`chat.py:105`, `llm.py:21-24`, `:68-74`). User uploads the policy and asks again; the cached fallback is returned. The new document appears broken.
2. User asks a question that retrieves a document, then deletes the document. The cached answer, which may quote the deleted content, is served for up to an hour. This is a data-lifecycle problem, not just staleness.
3. A prompt or model upgrade is deployed. Old cached answers remain for an hour; users may see behavior from the previous version.
4. Two identical concurrent requests both miss and both call Groq, doubling cost and latency.

**P1.1 status:** examples 1–4 are addressed by mutation-driven version rotation, fallback exclusion, versioned keys, and process-local single-flight. Example 4 is still only process-local under horizontal scaling.

**Recommendation**

- Add a corpus version per tenant, e.g. `tenant:{id}:corpus_version`, incremented on ingest/delete. Include it in the chat key: `chat:{tenant}:{corpus_version}:{model_version}:{prompt_version}:{sha256(question)}`.
- On mutation, either bump the version (logical invalidation) or delete matching keys. Version bumping is simpler and avoids `SCAN`/`KEYS`.
- Do not cache fallback answers, or cache them for a very short TTL with a version.
- Wrap cache reads/writes: read failure -> treat as miss; write failure -> log and return the answer.
- Configure Redis `socket_timeout` and `socket_connect_timeout`.
- Set `maxmemory` and an eviction policy (`allkeys-lru`) in Compose/production.
- Add a per-key lock or short-lived in-flight marker to prevent stampedes.
- Emit hit/miss metrics and include a `cached` flag in the response.

### 8.2 Rate limiter design

| Aspect | Current implementation | Assessment |
|---|---|---|
| Algorithm | Sliding-window log using a Redis sorted set (`rate_limiter.py:12-34`) | ✅ Accurate per-request window; 🟡 memory O(requests) per key. |
| Atomicity | Lua script executed by Redis | ✅ Atomic. |
| Key | `ratelimit:{sha256(tenant)}:{sha256(endpoint)}` (`:73-76`) | ✅ Avoids delimiter collisions; ✅ tenant/endpoint isolation. |
| Limits | Chat 100/min; ingest/upload 20/min; delete 30/min | 🟡 Per-tenant, not per-user; no global/IP limit. |
| Retry-After | Computed from oldest entry (`:96-110`); header set in handler (`main.py:151-153`) | ✅ Good UX; 🟡 fractional seconds may not satisfy strict clients. |
| Clock | App server `time.time()` (`:73`) | ❌ Multi-instance clock skew can break the window; use Redis `TIME`. |
| Failure | `RateLimiterError` on Redis fault (`:85-94`) | ✅ Fail-closed; documents -> 503, chat -> 500 (inconsistent). |
| Cleanup | `expire` refreshed on allowed requests (`:25`) | ✅ Keys expire; old entries removed by score. |
| Close | `close()` is a no-op (`:112-113`) | 🟡 App closes Redis separately; okay but confusing. |
| Tests | Lua script is mocked (`test_rate_limiter.py:10-15`) | ❌ The actual atomic script is not executed in tests. |

**Assessment:** The limiter is one of the better-engineered pieces. The main production gaps are the app-clock dependency, the lack of per-user/global limits, and the fact that the Lua script is not tested against a real Redis/fakeredis EVAL path.

### 8.3 Redis failure handling

- Startup: if Redis is unreachable, the app fails to start (`main.py:36-49`). This is fail-fast, which is defensible, but it means `/health` cannot report “degraded” during a startup outage.
- Runtime: rate limiter errors are wrapped; cache read/write/version errors are now wrapped and degrade to a miss/no-op (P1.1).
- The shared Redis client now uses `socket_timeout` and `socket_connect_timeout` (default 2.0s) (P1.1).
- No retry/backoff for Redis operations.
- No circuit breaker; a slow Redis can stall requests up to the configured timeout.
- A total Redis outage still fails at the fail-closed rate limiter before the cache path is reached.
- No persistence requirement for cache/rate limits; Redis restart resets limits, which is acceptable for a demo.

### 8.4 Caching improvements, prioritized

| Improvement | Difficulty | Benefit | Verify by |
|---|---|---|---|
| Invalidate/version cache on ingest/delete | Easy | Fixes the most visible correctness bug | Upload/delete then ask; assert fresh answer; tests. |
| Do not cache fallbacks | Easy | Avoids “new document looks broken” | Ask-before-upload test. |
| Handle cache read/write failures | Easy | Removes a 500 path | Inject Redis exception; assert answer still returns. |
| Add Redis timeouts | Easy | Prevents hangs | Simulate slow Redis; assert timeout/fallback. |
| Add corpus/model/prompt versions to key | Medium | Correct after deploys/mutations | Change version; assert miss. |
| Stampede protection | Medium | Lower cost/latency under concurrency | Concurrent identical requests; count LLM calls. |
| Metrics (hit/miss/latency) | Medium | Visibility and tuning | Dashboard/counters. |
| `maxmemory`/eviction policy | Easy | Prevents write failures | Load test; monitor evictions. |

**Status after P1.1:** the first six items (invalidate/version, no fallback caching, read/write failure handling, Redis timeouts, corpus/model/prompt versions, stampede protection) are implemented. Metrics, `maxmemory`/eviction policy, and cross-instance stampede control remain open.

---

## 9. Testing and Reliability Audit

### 9.1 Test inventory

| Test file | Count | What it covers | Notable gaps |
|---|---:|---|---|
| `tests/unit/test_file_validator.py` | 5 | Valid PDF, PNG rejection, extension mismatch, empty file, oversized file | No DOCX/CSV/Markdown cases; no null-byte/UTF-8 cases; no decompression bomb. |
| `tests/unit/test_ingestion.py` | 2 | Upsert failure triggers cleanup; cleanup failure preserves original error | No success path; no extraction/chunking tests; no partial batch failure; no cache interaction. |
| `tests/unit/test_rate_limiter.py` | 6 | Allows/blocks, tenant/endpoint isolation, key collision, close no-op | Lua script is mocked; no real sliding-window timing; no Redis failure test. |
| `tests/unit/test_request_limits.py` | 3 | Oversized `Content-Length`, streamed oversized body, exact-limit body | No integration with FastAPI/UploadFile; no chunked multipart. |
| `tests/unit/test_vector_store.py` | 4 | Upsert namespace, empty query, delete call, different tenant namespaces | Query/delete namespace not asserted; no batching; no metadata; no errors. |
| `tests/integration/test_health.py` | 2 | Healthy Redis, degraded Redis | No Pinecone/Groq readiness; no startup/shutdown. |
| `tests/integration/test_chat.py` | 2 | Basic chat, rate-limit 429 after quota | Rate limiter is monkey-patched; no cache assertions in this file (P1.1 covers them separately); no LLM retry; no whitespace. |
| `tests/integration/test_documents.py` | 2 | Valid PDF 201, invalid file 400 | Upload text extraction is patched; no list/delete; no real ingest; no auth. |
| `tests/integration/test_portfolio_coverage.py` | 6 | Unauthenticated rejection, tenant list isolation, text ingest, query, header ignored, cache separation | No real JWT; no delete isolation; failure paths covered in P1.1 file. |
| `tests/unit/test_cache.py` (P1.1) | 9 | Round trip, tenant separation, delimiter collisions, model/prompt versions, invalidation, Redis read/write/invalidate failures, mid-generation version change | No live Redis; metrics/eviction not tested. |
| `tests/integration/test_cache_lifecycle.py` (P1.1) | 8 | Cache hit, fallback not cached, read/write degradation, upload/text/delete invalidation, single-flight | No multi-process/multi-instance stampede test. |
| **Total** | **49** | | |

**Verified test run (post-P1.1):** `cd backend; .venv\Scripts\python.exe -m pytest -q` -> `49 passed, 1 warning in 1.25s` (audit-time baseline: 32 passed in 0.60s).

The warning is a Starlette `PendingDeprecationWarning` about `import multipart` vs `python_multipart`. It is not a failure.

### 9.2 What the tests do well

- They are fast and offline; no provider keys required.
- They cover the auth gate (unauthenticated 401), the tenant-header bypass test, and cache separation between tenants.
- They cover file validation basics and request-body limits.
- They cover rollback on ingestion failure, including cleanup failure.
- They cover the rate limiter’s decision logic and key isolation.
- P1.1 added cache lifecycle coverage: hits, fallback exclusion, Redis read/write failures, versioned keys, mutation invalidation, and single-flight.
- `conftest.py` patches tiktoken to avoid network access (`:8-11`).
- CI runs the suite on pushes/PRs (`ci.yml:31-34`).

### 9.3 What is missing or weak

**Security-critical**

- No test signs a real JWT and exercises `get_current_user` (valid, expired, wrong issuer, wrong audience, wrong algorithm, missing `sub`, missing tenant).
- No test for `DISABLE_AUTH` behavior in development/test/production-like env.
- No test that `app_metadata.tenant_id` takes precedence over `sub`, or that malformed claims are rejected.
- No test for CORS origin behavior.
- No test for secret/config validation.

**Tenant isolation**

- No delete-isolation test (tenant A cannot delete tenant B’s document).
- No query-isolation test that asserts the namespace passed to Pinecone.
- No metadata-fetch isolation test.
- No cache-key injection test with weird tenant IDs.
- No rate-limiter test that executes the real Lua script.

**RAG quality**

- No retrieval relevance test, no dataset, no Recall@K/MRR, no faithfulness, no citations.
- No test that irrelevant chunks are rejected/thresholded.
- No test that the prompt includes the right context, respects the token budget, or refuses when context is empty/irrelevant.
- No test for context truncation, delimiter injection, or title injection.

**Failure handling**

- No Redis outage test for chat cache. **✅ Covered by P1.1.**
- No Pinecone timeout/error test at the route level.
- No Groq 429/500 retry test (the retry loop is untested).
- No embedding partial-batch failure test.
- No partial upsert + failed rollback test at the API level.
- No process-kill/orphan-vector test.
- No cache stampede test across multiple processes/instances. **Process-local single-flight is covered; cross-instance is not.**
- No request cancellation test.

**Ingestion**

- No success-path test for PDF/DOCX/CSV/Markdown extraction.
- No chunk boundary tests.
- No empty/scanned PDF 4xx test.
- No duplicate upload test.
- No update/delete/re-upload test.
- No list pagination/summary test.
- No metadata title/filename test (would catch the UUID title bug).

**Frontend**

- No component tests, no end-to-end tests, no accessibility tests.
- No test for auth redirect, upload, list, delete, or chat rendering.
- `npm run build` passes, but that only proves compilation.

**Operational**

- No coverage measurement or threshold.
- No Docker build/healthcheck test in CI.
- No dependency vulnerability scan.
- No load test for chat/ingestion (the untracked `locustfile.py` only hits `/health`).
- No RAG regression job.

### 9.4 Reliability: retries, timeouts, partial failures, cleanup

| Concern | Current state | Assessment |
|---|---|---|
| LLM retries | 3 attempts, exponential 1.5^attempt, transient statuses (`llm.py:38-41`, `:152-184`) | 🟡 Good start; no jitter; no explicit timeout; untested. |
| Embedding retries | None (`vector_store.py:72-85`) | ❌ A transient 429/5xx fails ingestion/query. |
| Pinecone retries | Relies on SDK defaults; not configured | ❓ Unknown; no explicit policy. |
| Redis retries | None | 🟡 No backoff/circuit breaker; P1.1 added bounded socket/connect timeouts and cache error degradation. |
| Timeouts | Embedding 30s; Groq default; Redis 2s socket/connect (P1.1); Pinecone default/unset | 🟡 Redis bounded; no end-to-end request deadline. |
| Partial ingestion | Rollback attempted; no durable state | 🟡 Best-effort; crash leaves orphans. |
| Partial upsert | Batched 100; failure triggers delete-by-document | 🟡 Delete can fail/be unbounded. |
| Cleanup | On upsert failure; logs critical if cleanup fails | 🟡 No retry/dead-letter/reconciliation endpoint. |
| DB/vector consistency | No DB; Pinecone is the only store | ❌ No source of truth; cannot reconcile against documents. |
| Graceful shutdown | Redis closed; no ingestion drain | ❌ In-flight ingestion can be killed. |
| Idempotency | None | ❌ Retries duplicate documents. |
| Cache consistency | Versioned keys + mutation invalidation (P1.1) | ✅ Fresh answers after ingest/delete; cross-instance single-flight still absent. |
| Rate limit on failure | Fail-closed | ✅ Secure, but availability trade-off. |

### 9.5 Proposed test matrix (highest value first)

1. **JWT unit tests:** generate a local keypair, mock JWKS, sign valid/expired/wrong-issuer/wrong-audience/wrong-alg/missing-sub tokens; assert 200/401.
2. **Cache tests:** hit returns without LLM; miss calls LLM; fallback not cached; ingest/delete invalidates; Redis failure degrades gracefully; concurrent identical requests do not stampede. **✅ Implemented in P1.1;** multi-process stampede remains open.
3. **Tenant isolation tests:** query/delete/list/fetch metadata assert namespace; tenant A cannot delete tenant B’s doc; cache and rate-limit keys differ.
4. **Rate limiter integration:** run the actual Lua script against fakeredis/real Redis; test boundary timing and retry-after.
5. **Ingestion tests:** each parser; chunk boundaries; empty/scanned PDF 4xx; duplicate upload; partial batch failure; rollback failure; metadata title/filename.
6. **LLM tests:** prompt construction, token budget, empty selected context, retry/backoff, no choices/empty content, context truncation, title injection.
7. **API contract tests:** response schemas, status codes, 413, 422, 404, 429, 502/503.
8. **Frontend E2E:** login redirect, upload, list, delete, chat, error toast, citations (once added).
9. **Load tests:** chat with cache hit/miss, ingestion concurrency, Redis/Pinecone latency; p50/p95 and error rate.
10. **RAG evaluation:** separate from unit tests; dataset-driven; nightly/on-demand.

### 9.6 Environment note

The local backend `.venv` reports `pytest 9.0.3`, while `requirements.txt` pins `pytest==8.3.5`; `pip check` reports that `pytest-asyncio 0.24.0` requires `pytest<9`. The tests still pass, but this is environment drift. CI installs the pinned requirements, so it may behave differently. Add a lockfile or `pip check` to CI to catch this.

The frontend build ran on Node 25.5.0 with Next.js 14.2.35. README documents Node 18+, but CI does not build the frontend, so the supported baseline is unverified.

---

## 10. Observability and Production Readiness

### 10.1 Readiness checklist

| Item | Status | Evidence / notes |
|---|---|---|
| Dockerfile | 🟡 Partial | Multi-stage, non-root, but healthcheck is broken; base image not digest-pinned. |
| Docker Compose | 🟡 Partial | Redis + backend only; no frontend; no volumes/resource limits; Redis no `maxmemory`. |
| Health endpoint | 🟡 Partial | Redis only; no Pinecone/Groq; no readiness/liveness split (`main.py:198-211`). |
| Readiness checks | ❌ | No `/ready`; no dependency checks beyond Redis. |
| Structured logging | ❌ | Text `logging.basicConfig` (`main.py:24-27`); no JSON, request ID, or trace ID. |
| Monitoring/metrics | ❌ | No Prometheus/StatsD/custom metrics. |
| Request tracing | ❌ | No OpenTelemetry or correlation IDs. |
| LLM latency tracking | ❌ | Not measured or logged. |
| Token usage/cost tracking | ❌ | Not measured or logged. |
| Retrieval score logging | ❌ | Scores discarded. |
| Error tracking | ❌ | No Sentry/other error tracker; logs only. |
| CI/CD | 🟡 Partial | Backend tests only; no frontend/Docker/security/coverage/deploy. |
| Database migrations | ❌ | No database; if a registry is added, Alembic/migrations will be needed. |
| Secret management | 🟡 Partial | `SecretStr`, gitignore, dummy CI keys; no scanner/rotation. |
| Documentation accuracy | 🟡 Partial | README mostly honest; ARCHITECTURE overclaims. |
| Load/performance testing | ❌ | Only an untracked `/health` Locust script. |
| Backups/DR | ❌ | Relies entirely on managed Pinecone/Supabase; no documented RPO/RTO. |
| Data retention/deletion | 🟡 Partial | Per-document delete now rotates the answer-cache corpus version (P1.1); no tenant-wide delete endpoint. |
| Audit logging | ❌ | No audit events. |
| SLOs/alerts | ❌ | None. |
| Security headers | ❌ | No CSP/HSTS/X-Content-Type-Options configuration in Next.js or FastAPI. |
| Dependency vulnerability scanning | ❌ | No `pip-audit`/Dependabot/Renovate. |

### 10.2 Docker and Compose findings

**What is good**

- Multi-stage build separates build tooling from runtime (`Dockerfile:12-28`).
- Non-root `appuser` (`Dockerfile:9-10`, `:34`).
- `PYTHONUNBUFFERED`, no pip cache, no version-check noise (`:3-5`).
- `.dockerignore` excludes `.env`, `.venv`, caches, and docs (`backend/.dockerignore:1-15`).
- Compose waits for Redis health before starting the backend (`docker-compose.yml:21-23`).
- Redis is not published to the host; it is only on the Compose network.

**What is broken or weak**

1. **Healthcheck is broken.** `HEALTHCHECK CMD curl -f ...` (`Dockerfile:39-40`) uses `curl`, but `curl` is installed only in the builder stage (`:14-18`) via `apt-get`, which places it in `/usr/bin`. The final stage copies only `/usr/local/lib/python3.12/site-packages` and `/usr/local/bin` (`:27-28`) and starts from `base`, which has no `curl`. The container will be marked unhealthy even when the app is fine.
2. **No backend healthcheck in Compose** (the image healthcheck is inherited but broken).
3. **No resource limits** (`mem_limit`, `cpus`) for local parity with Render’s 512 MB / 0.5 CPU.
4. **Redis has no `maxmemory`/eviction policy**; cache writes can fail when memory fills.
5. **No frontend service**; the README instructs a second terminal. That is fine for local dev, but not a full-stack Compose demo.
6. **No read-only filesystem/cap drop**; non-root is good, but container hardening is partial.
7. **No base image digest pinning**; supply-chain reproducibility is weaker.
8. **Test dependencies in production image** (`requirements.txt:33-40`); larger attack surface and image size.
9. **No Docker build in CI**, so the broken healthcheck was not caught.

I could not run `docker build` because the Docker daemon was unavailable. The healthcheck finding is static and definitive: the final image does not install/copy `curl` into a standard path.

### 10.3 CI/CD findings

Current workflow (`ci.yml`):

- Runs on every push and PR.
- Sets test env vars with dummy provider keys.
- Installs backend requirements.
- Runs `python -m pytest`.
- No frontend build, no Docker build, no coverage, no lint/type check, no security scan, no deploy.

**Recommended additions**

- Frontend job: `npm ci`, `npm run build`, maybe `npm run lint`.
- Backend lint/type job: Ruff/Black/isort + mypy (optional but valuable).
- Coverage: `pytest --cov=app --cov-report=term-missing`, with a modest threshold and a ratchet.
- Docker job: build image, start container, hit `/health`, assert healthy; this would catch the `curl` bug.
- Security: `pip-audit`, `npm audit` (with triage), `gitleaks`.
- RAG evaluation: nightly/on-demand job with provider secrets; publish metrics artifact.
- Deployment: Render/Vercel deploy hook or a documented manual release; no need for Kubernetes.

### 10.4 Production readiness verdict

**Not production-ready.** The blockers are not primarily “missing Kubernetes” or “missing microservices.” They are:

1. **Data lifecycle and consistency:** no document registry/status, non-durable ingestion, no reconciliation endpoint; per-document cache invalidation is now fixed (P1.1), but tenant-wide lifecycle is missing.
2. **Quality evidence:** no RAG evaluation, no citations, no hallucination metrics.
3. **Reliability:** no timeouts for Pinecone/Groq; Redis timeouts and cache failure degradation were added in P1.1; no retries for embeddings; no graceful shutdown for ingestion.
4. **Observability:** no structured logs, metrics, traces, token/cost tracking, or retrieval-score logging.
5. **Operational correctness:** broken Docker healthcheck, weak readiness, no CI for frontend/Docker/security.
6. **Security hardening:** prompt injection defenses, parser limits, RBAC/quotas, audit logs, dependency scanning.

### 10.5 Would Langfuse or OpenTelemetry add value?

**Yes, but start small.**

- **OpenTelemetry** is the right long-term choice for request traces and metrics across FastAPI, Redis, Pinecone HTTP calls, and Groq. It answers “where did the latency go?” and “which requests failed?” A minimal setup (FastAPI instrumentation + HTTP client instrumentation + OTLP exporter) would be a credible portfolio addition.
- **Langfuse** is valuable specifically for LLM observability: prompt/response traces, token usage, cost, latency, retrieval context, and evaluation scores. It would make the RAG pipeline much easier to debug and demonstrate. It is a good fit if you want a visible LLM-engineering artifact.
- A lightweight custom structured log (JSON with request ID, tenant, doc IDs, retrieval scores, token usage, latency) is cheaper and still valuable. Do that first if time is limited.

**Do not add Kubernetes.** There is no architectural reason for it. A single container on Render/Fly.io/Cloud Run plus managed Pinecone/Redis/Supabase is appropriate for this project’s scale. Kubernetes would add operational burden without demonstrating RAG engineering.

### 10.6 What “production-ready” would require here

- A document registry and status machine (Postgres/Supabase table or equivalent).
- A durable worker/queue for ingestion, with retries and visibility timeouts.
- Cache versioning/invalidation and failure handling.
- Structured logs, metrics, traces, token/cost tracking, retrieval-score logging.
- RAG evaluation with a baseline and regression gates.
- Auth/JWT tests and tenant-isolation regression tests.
- Parser resource limits and prompt-injection defenses.
- Docker healthcheck/readiness fixes and CI coverage.
- Documentation that matches the implementation.

---

## 11. AI Engineering Interview Questions

These questions are derived from the actual implementation. They are not answered here, because answers should come from you and from the code. For each, be ready to point to a file and line, state the trade-off, and—where relevant—say what you would change.

### 11.1 RAG fundamentals

**Basic**
1. Walk me through a document from upload to a grounded answer. Where can the pipeline fail?
2. What problem does RAG solve compared with fine-tuning or prompting alone?
3. What do chunking, embedding, retrieval, and generation each contribute to answer quality?

**Intermediate**
1. How do you separate a retrieval failure from a generation failure when an answer is wrong?
2. What should happen when no retrieved chunk is relevant? How does your code currently decide?
3. Why store chunk text in Pinecone metadata instead of a relational database? What are the trade-offs?

**Challenging**
1. How would you redesign this pipeline for 10× the documents and 100× the tenants?
2. How would you guarantee fresh answers immediately after a document is uploaded or deleted?
3. What would you measure to prove the RAG system is better than a well-prompted LLM baseline?

### 11.2 Chunking and embeddings

**Basic**
1. What chunk size and overlap does the project use for uploads versus raw text, and why?
2. Which embedding model is used, and what is `input_type="query"` versus `"passage"` for?
3. What happens if the embedding dimension does not match the Pinecone index dimension?

**Intermediate**
1. Why are character chunks and word chunks both present? What problems does that create?
2. How would you make chunking token-aware and structure-aware without overcomplicating the parser?
3. What changes are required to switch embedding models with zero downtime?

**Challenging**
1. How would you chunk tables, code, and multi-column PDFs? How would you evaluate the result?
2. How do you choose chunk size/overlap empirically rather than by intuition?
3. How would you support multilingual retrieval when documents and questions mix languages?

### 11.3 Vector databases and retrieval

**Basic**
1. Why does the project use a Pinecone namespace per tenant instead of a metadata filter?
2. What is top-K, and what is the current value in the chat path?
3. What similarity metric does the index use? If you cannot answer from the repo, say so and explain why.

**Intermediate**
1. When would you use a metadata filter instead of a namespace? What are the security implications?
2. How would you add a similarity threshold without breaking the fallback path?
3. Explain dense retrieval, BM25, RRF, and cross-encoder reranking. Which would help this project most, and why?

**Challenging**
1. How do you evaluate ANN recall versus exact search? What would you measure?
2. How would you handle noisy-neighbor tenants and index sizing/cost at scale?
3. How would you design hybrid retrieval and prove it beats dense-only on your corpus?

### 11.4 LLM generation and hallucination

**Basic**
1. What does the system prompt currently tell the model? Where is the fallback message defined?
2. Why is temperature set to 0.1? What would change at a higher value?
3. How does the code handle zero retrieved chunks versus irrelevant retrieved chunks?

**Intermediate**
1. How would you enforce citations and verify that cited sources actually support the answer?
2. What is indirect prompt injection, and how could a malicious document exploit this pipeline?
3. How does the token budget work, and why is `cl100k_base` not a perfect tokenizer for Llama?

**Challenging**
1. How would you measure and reduce faithfulness errors without a human labeler for every answer?
2. How would you design a refusal/abstention policy that is neither overconfident nor useless?
3. How would you add streaming with citations without losing source attribution?

### 11.5 Evaluation and experimentation

**Basic**
1. What is Recall@K, MRR, and faithfulness? Why does this project not have them yet?
2. What would a minimal RAG evaluation dataset look like for this app?
3. Why are mocked unit tests insufficient to prove RAG quality?

**Intermediate**
1. How do you evaluate retrieval separately from generation?
2. How would you calibrate an LLM judge against human labels?
3. How would you run evaluation in CI without making every PR slow, flaky, and expensive?

**Challenging**
1. How would you design an online evaluation/feedback loop for a multi-tenant product?
2. How do you compare two chunking or retrieval strategies with statistical confidence?
3. How would you evaluate answer quality across languages and document types?

### 11.6 FastAPI and backend engineering

**Basic**
1. Why does the app use `app.state` for Redis/LLM/rate limiter but construct `VectorStoreService` per request?
2. What status codes does the API return for validation, auth, rate limit, upstream failure, and deletion?
3. How does the request-body limit middleware work for chunked requests?

**Intermediate**
1. Why is chat’s vector-query failure a 500 while other vector errors are 502? What would you change?
2. How would you add idempotency to document upload?
3. How would you add pagination and a stable response schema to document listing?

**Challenging**
1. How would you design a document registry and keep it consistent with Pinecone?
2. How would you implement graceful shutdown for in-flight ingestion?
3. How would you version the API and deprecate an endpoint without breaking clients?

### 11.7 Async Python and concurrency

**Basic**
1. Why are sync Pinecone/embedding calls wrapped in `asyncio.to_thread`?
2. What would happen if you called the sync Pinecone SDK directly inside an `async def` route?
3. Why are Redis and Groq clients async while Pinecone is sync?

**Intermediate**
1. What happens to the default threadpool under 100 concurrent chat requests?
2. How would you add timeouts and cancellation to Redis, Pinecone, and Groq calls?
3. Where can a race condition occur between delete and ingest, and how would you prevent it?

**Challenging**
1. How would you design backpressure for ingestion and chat under load?
2. How would you move ingestion to a durable worker without changing the API contract?
3. How would you prevent duplicate LLM calls for concurrent identical questions?

### 11.8 Redis and caching

**Basic**
1. What is the cache key, and why is the question SHA-256-hashed?
2. What is the cache TTL, and what happens on a cache hit?
3. How does the sliding-window rate limiter work, and why is Lua used?

**Intermediate**
1. How do you invalidate cached answers after upload or deletion?
2. What is a cache stampede, and how would you prevent it here?
3. What happens if Redis is down during chat? What should happen?

**Challenging**
1. How would you version cache keys across model/prompt/corpus changes?
2. How would you design cache isolation and eviction for a multi-tenant Redis?
3. How would you test the Lua rate limiter’s atomicity and boundary behavior?

### 11.9 Multi-tenancy and security

**Basic**
1. Where does tenant identity come from, and why is `X-Tenant-ID` not trusted?
2. How does the code ensure every Pinecone operation is tenant-scoped?
3. What JWT claims and algorithms are validated?

**Intermediate**
1. Prove that tenant A cannot delete tenant B’s document. Which code paths and tests support your answer?
2. How are cache and rate-limit keys isolated between tenants?
3. What upload threats does the validator mitigate, and what remains?

**Challenging**
1. What happens if a user can write `app_metadata`? How would you prevent that?
2. How would you add RBAC and audit logging for multi-user tenants?
3. How would you defend against prompt injection and data exfiltration within a tenant?

### 11.10 Testing and production deployment

**Basic**
1. What do the 49 tests cover, and what do they mock?
2. Why does the test suite not need provider keys?
3. What does the Docker healthcheck do now, and why was the old one broken?

**Intermediate**
1. How would you test JWT verification without a live Supabase project?
2. How would you test cache invalidation and Redis failure handling?
3. How would you test partial ingestion failures and orphan-vector cleanup?

**Challenging**
1. How would you test RAG quality in CI without making it flaky?
2. How would you load-test chat and ingestion, and what SLOs would you set?
3. How would you design canary/rollback for a prompt or embedding-model change?

### 11.11 Architecture and engineering trade-offs

**Basic**
1. Why FastAPI, Pinecone, Groq, Redis, and Supabase? What does each simplify?
2. Why is there no relational database in the backend today?
3. Why is the backend a single service rather than microservices?

**Intermediate**
1. What are the biggest scalability bottlenecks in the current design?
2. What are the consistency trade-offs of using Pinecone as the only document store?
3. What would you change to support document updates and versions?

**Challenging**
1. Redesign the system for production at 10× and 100× scale. What changes first?
2. When would you migrate from Pinecone to pgvector or another store? What evidence would trigger it?
3. What would you deliberately not build, and why? (Kubernetes, agents, multi-region, etc.)

### 11.12 Interview red flags to avoid

- Do not claim streaming, background processing, evaluation, or Supabase RLS unless you have implemented them.
- Do not claim “production-ready.” Say “prototype with production-oriented security controls” and list the gaps.
- Do not invent latency, Recall@K, cost, or cache-hit numbers. The README correctly says TBD; keep it that way until measured.
- Do not say “Pinecone is secure because it has namespaces” without explaining where the namespace comes from and how it is verified.
- Do not say “the tests cover tenant isolation” without noting that JWT verification and some vector operations are mocked.
- Do not describe the frontend typing animation as streaming.

---

## 12. Prioritized Improvement Roadmap

The roadmap is ordered by **correctness/security/reliability first**, then **RAG quality and evidence**, then **production engineering**. Each item lists why it matters, what is missing, likely files, difficulty, expected benefit, and how to verify it.

### Priority 1 — Essential (correctness, security, reliability, fundamental RAG quality)

#### P1.1 Fix cache lifecycle and failure handling — ✅ Implemented (2026-12-14)

- **Why:** The audit-time cache could serve fallbacks after uploads and deleted content after deletions for up to an hour. It could also turn a successful LLM call into a 500 if Redis was unavailable. This was the most visible correctness bug.
- **What was missing:** Corpus/model/prompt versioning; invalidation on ingest/delete; no-fallback caching; cache read/write error handling; Redis timeouts; stampede control.
- **Implemented:**
  - New `backend/app/services/cache.py` with `AnswerCache`, `CacheLookup`, and `SingleFlight`.
  - Key `chat:{sha256(tenant)}:{corpus_version}:{model}:{prompt_version}:{sha256(question)}`.
  - Per-tenant `corpus_version` rotated on text ingest, upload, delete, and partial-failure paths; old entries become unreachable without `SCAN`/`KEYS`.
  - Fallback answers are skipped via `is_fallback_answer()`; model and prompt versions rotate automatically (`LLM_MODEL_NAME`, prompt-hash `LLM_PROMPT_VERSION`).
  - Cache read/write/version failures are logged and treated as misses/no-ops; Redis `socket_timeout`/`socket_connect_timeout` default to 2.0s.
  - Process-local single-flight with version-pinned writes, so a mid-generation corpus change skips the stale write.
  - Tests: `backend/tests/unit/test_cache.py` (9) and `backend/tests/integration/test_cache_lifecycle.py` (8).
- **Files:** `backend/app/services/cache.py` (new), `backend/app/api/v1/chat.py`, `backend/app/api/v1/documents.py`, `backend/app/services/llm.py`, `backend/app/main.py`, `backend/app/core/config.py`, `backend/.env.example`, `backend/tests/conftest.py`, cache tests.
- **Difficulty:** Easy–Medium.
- **Benefit:** Correct fresh answers, safe deletion semantics, better availability, lower token waste.
- **Verification (completed):**
  - Upload -> ask again returns a fresh answer; `test_upload_invalidates_answer_cache`, `test_text_ingest_invalidates_answer_cache`.
  - Delete -> ask again excludes deleted content; `test_delete_invalidates_answer_cache`.
  - Injected Redis exception still returns the LLM answer; `test_cache_read_failure_degrades_to_llm`, `test_cache_write_failure_still_returns_answer`.
  - Concurrent identical requests produce one LLM call; `test_concurrent_identical_questions_share_one_llm_call` (10 consecutive runs).
  - Key versioning, tenant isolation, delimiter collisions, invalidation, and mid-generation version changes are covered in `tests/unit/test_cache.py`.
  - Full suite: **49 passed, 1 warning in 1.25s**; `compileall` passed.
- **Remaining:** Single-flight is process-local; a total Redis outage still fails at the fail-closed rate limiter; cache metrics and `maxmemory`/eviction policy are open.

#### P1.2 Add a durable document registry, ingestion status, and reconciliation — ✅ Implemented (2026-12-16)

- **Why:** There was no source of truth for documents, no status, no retry, and no way to recover from partial ingestion. This blocked production credibility and made updates/deletion/audit impossible.
- **What was missing:** A `documents` table (Postgres/Supabase or equivalent) with `id`, `tenant_id`, `filename`, `title`, `content_hash`, `status`, `chunk_count`, `error`, `created_at`, `updated_at`; a worker/queue; an ingestion state machine (`pending -> processing -> ready/failed`); an endpoint/CLI to reconcile Pinecone against the registry.
- **Implemented:**
  - SQLite-backed durable registry with versioned SQL migrations (`backend/migrations/001_create_documents.sql`), schema fields including `id`, `tenant_id`, `filename`, `title`, `content_hash`, `status`, `chunk_count`, `error`, `created_at`, `updated_at`, plus source/content/attempt metadata for restart-safe queueing (`backend/app/repositories/documents.py`).
  - `DocumentIngestionWorker` persistent queue with `pending -> processing -> ready/failed` atomic transitions, document-scoped vector cleanup on failure, startup marking of interrupted `processing` rows as `failed`, pending-row requeue on restart, and cache invalidation (`backend/app/tasks/ingestion_worker.py`).
  - Upload returns `pending` and is processed asynchronously; text ingest records the same state machine synchronously; status polling routes `GET /api/v1/documents/{id}`, `GET /api/v1/documents/{id}/status`, `GET /api/v1/documents/status/{id}`; retry route `POST /api/v1/documents/{id}/retry`; registry-backed listing with legacy Pinecone fallback (`backend/app/api/v1/documents.py`).
  - Registry-aware reconciliation purges vectors for non-ready/failed/pending/stale documents, flags ready documents with missing vectors as failed, and aborts when the authoritative ready set is empty while vectors exist; exposed via `POST /api/v1/documents/reconcile?dry_run=...` and `python -m app.cli.reconcile --tenant-id ... [--dry-run]` (`backend/app/tasks/reconciliation.py`, `backend/app/cli/reconcile.py`).
  - Frontend document list polls `pending`/`processing` documents, shows status, and shows failure error text (`frontend/components/document-list.tsx`).
- **Files:** `backend/migrations/001_create_documents.sql` (new), `backend/app/repositories/documents.py` (new), `backend/app/tasks/ingestion_worker.py` (new), `backend/app/cli/reconcile.py` (new), `backend/app/tasks/ingestion.py`, `backend/app/tasks/reconciliation.py`, `backend/app/api/v1/documents.py`, `backend/app/main.py`, `backend/app/core/config.py`, `backend/.env.example`, `backend/tests/conftest.py`, `backend/tests/integration/test_document_registry.py` (new), `frontend/components/document-list.tsx`, `frontend/components/file-upload.tsx`.
- **Difficulty:** Hard.
- **Benefit:** Reliability, observability, retries, updates, deletion, auditability, and a real architecture story.
- **Verification (completed):**
  - Crash/restart recovery: document left in `processing` is marked `failed` on restart; reconciliation removes its orphaned vectors (`test_crashed_processing_document_is_failed_and_orphans_reconciled`, `test_reconciliation_fails_in_flight_processing_and_purges_vectors`).
  - Upload/poll status transitions to `ready`; forced upsert failure transitions to `failed` with a stored error; retry returns `pending` and reaches `ready` (`test_upload_polls_from_pending_to_ready`, `test_forced_ingestion_failure_marks_document_failed_with_error`, `test_failed_document_can_be_retried`).
  - Delete removes registry row and vectors; reconciliation reports zero orphans (`test_delete_removes_registry_and_vectors_then_reconciles_zero_orphans`).
  - Empty authoritative set aborts reconciliation without deleting vectors (`test_empty_authoritative_set_aborts_reconciliation`).
  - Ready document with missing vectors is flagged failed (`test_reconciliation_flags_ready_document_with_missing_vectors`).
  - Full suite: **57 passed, 1 warning in 8.12s**; `compileall` passed.
- **Remaining:** Registry storage is local SQLite (single-process queue; multi-instance workers need a shared database/queue and locking). Reconciliation currently marks all in-flight processing rows for the tenant failed, so it should be scheduled outside active ingestion windows. Live Pinecone/Docker verification remains unavailable in this environment.

#### P1.3 Fix health/readiness and Docker healthcheck — ✅ Implemented (2026-12-16)

- **Why:** The Docker healthcheck was broken by construction. A deployment platform would mark the container unhealthy even when it works. `/health` also reported healthy when Pinecone/Groq were misconfigured.
- **What was missing:** `curl` in the final image or a Python-based healthcheck; `/live` vs `/ready`; dependency checks for Redis, Pinecone, and optionally Groq; version/commit info.
- **Implemented:**
  - Added Python healthcheck module `backend/app/healthcheck.py` probing `/live` with `urllib` (no `curl` dependency). Dockerfile and Compose now use `python -m app.healthcheck`.
  - Added `/live` liveness endpoint that always returns `200` with version/commit metadata and no external dependency checks.
  - Split readiness onto `/ready` and kept `/health` as a compatibility alias. It checks Redis ping, Pinecone connectivity via `describe_index_stats()`, and Groq configuration with bounded `HEALTH_CHECK_TIMEOUT_SECONDS` timeouts, returning `503` with per-dependency status when degraded.
  - Added `APP_VERSION`, `GIT_COMMIT`, and `HEALTH_CHECK_TIMEOUT_SECONDS` settings; Docker build arg / Compose env pass commit metadata.
- **Files:** `backend/app/healthcheck.py` (new), `backend/app/services/health.py` (new), `backend/app/main.py`, `backend/app/core/config.py`, `backend/Dockerfile`, `docker-compose.yml`, `backend/.env.example`, `backend/tests/conftest.py`, `backend/tests/integration/test_health.py`.
- **Difficulty:** Easy.
- **Benefit:** Correct orchestration, faster incident detection, credible deployment.
- **Verification (completed):**
  - Healthcheck module probes `http://127.0.0.1:$PORT/live` and exits nonzero on failure (`test_healthcheck_module_probes_live_endpoint`, `test_healthcheck_module_returns_nonzero_on_failure`).
  - Stopping Redis makes `/ready` return `503` (`redis: unreachable`) while `/live` still returns `200` (`test_ready_returns_503_while_live_stays_200_when_redis_down`, `test_live_ok_when_dependencies_are_down`).
  - Pinecone unavailable or unconfigured key degrades readiness with `503`; missing Groq key also degrades readiness (`test_ready_degraded_when_pinecone_unavailable`, `test_ready_degraded_when_pinecone_misconfigured`, `test_ready_degraded_when_groq_misconfigured`).
  - Health responses include version/commit metadata (`test_health_ok`).
  - Full suite: **65 passed, 1 warning in 3.27s**; `compileall` passed.
- **Remaining:** Docker daemon was unavailable in this environment, so `docker build` / `docker run` health status could not be executed live. Readiness probes contact Pinecone on each call (bounded by timeout); deployment checks should continue to use `/ready` while Docker liveness uses `/live`.

#### P1.4 Harden input validation and error mapping — ✅ Implemented (2026-12-16)

- **Why:** Whitespace-only chat returned 500; empty/scanned documents returned 500; Redis/cache errors returned 500; upstream search failures returned 500 instead of 502. These were small bugs that made the API look unreliable.
- **What was missing:** `strip()`/empty checks; consistent 4xx for document/user errors; consistent 502/503 for upstream failures; cache error handling; tenant claim type/length validation; standardized error codes.
- **Implemented:**
  - Input trimming and validation for chat messages and text ingestion; upload-time extraction preflight rejects empty/scanned/corrupt files with `422 DOCUMENT_UNPROCESSABLE` before creating a pending document (`backend/app/api/v1/chat.py`, `backend/app/api/v1/documents.py`).
  - `APIError` plus global handlers for validation, generic HTTP errors, file validation, vector store, LLM, rate limiting, and unhandled errors; standardized `{detail, error_code}` envelope (`backend/app/core/errors.py`, `backend/app/main.py`, `backend/app/core/request_limits.py`).
  - Tenant claim type/length validation for `sub`, `app_metadata`, and `tenant_id` (`backend/app/api/dependencies/auth.py`).
  - Upstream embedding/vector/list/delete/reconcile failures mapped to `502`; index-unavailable reconciliation distinguished from safety-abort `409`; rate-limiter backing-store failures mapped to `503` without leaking unhandled `500`s (`backend/app/services/vector_store.py`, `backend/app/tasks/reconciliation.py`, `backend/app/core/rate_limiter.py`).
- **Files:** `backend/app/core/errors.py` (new), `backend/app/api/v1/chat.py`, `backend/app/api/v1/documents.py`, `backend/app/api/dependencies/auth.py`, `backend/app/core/rate_limiter.py`, `backend/app/core/request_limits.py`, `backend/app/main.py`, `backend/app/services/vector_store.py`, `backend/app/utils/file_validator.py`, `backend/app/tasks/reconciliation.py`, tests.
- **Difficulty:** Easy.
- **Benefit:** Cleaner API contract, fewer false 5xx alerts, better client behavior.
- **Verification (completed):**
  - Whitespace message -> `422 VALIDATION_ERROR`, not 500 (`test_whitespace_chat_message_returns_422`).
  - Empty/whitespace/scanned/corrupt upload -> `400 FILE_VALIDATION_FAILED` / `422 DOCUMENT_UNPROCESSABLE` (`test_upload_*`).
  - Cache outage -> `200` answer; rate-limiter outage -> `503 RATE_LIMITER_UNAVAILABLE` (`test_cache_outage_still_returns_chat_answer`, `test_chat_rate_limiter_outage_returns_503`).
  - Upstream embedding/vector/list/delete/reconcile/ingest failures -> `502` (`test_chat_*_returns_502`, `test_list_documents_vector_failure_returns_502`, `test_delete_document_vector_failure_returns_502`, `test_reconcile_index_failure_returns_502`, `test_text_ingest_vector_failure_returns_502`).
  - Invalid tenant claim types/lengths -> `401 INVALID_TENANT_CLAIM` (`tests/unit/test_auth_validation.py`, `test_invalid_tenant_claim_returns_401_*`).
  - Unknown route/413/422 responses include standardized `error_code` (`test_unknown_route_uses_standard_error_envelope`, `test_request_limits.py`).
  - Full suite: **111 passed, 1 warning in 14.78s**; `compileall` passed.
- **Remaining:** live Docker/live provider verification unavailable; real JWT/JWKS token flow remains tested via unit claim validation rather than live Supabase tokens.

#### P1.5 Build a RAG evaluation harness and publish a baseline — ✅ Implemented (2026-12-16)

- **Why:** There is no evidence the RAG system retrieves or answers well. This is the single biggest portfolio gap. Without measurement, every retrieval/prompt change is guesswork.
- **What was missing:** A dataset, retrieval metrics, generation metrics, an evaluation runner, and a results artifact.
- **Implemented:**
  - Versioned synthetic corpus (30 documents) and dataset (24 questions: 18 answerable, 6 unanswerable) under `eval/corpus.jsonl` and `eval/dataset.jsonl`; `eval/README.md` documents methodology and limitations.
  - Pure retrieval metrics (`Recall@5/10`, `MRR@10`, binary `nDCG@10`, context precision@5) and p50/p95 latency, token, and cost accounting (`eval/metrics.py`, `eval/harness.py`).
  - Versioned LLM-as-judge prompt/parser/retry wrapper (`eval/judge.py`) plus configurable CLI runner with isolated namespace ingest/reset/cleanup, baseline delta, thresholds, and regression gating (`eval/run_eval.py`).
  - `LLMService.generate_rag_response_with_usage()` returns real Groq usage tokens; `LLM_MODEL_NAME` is now configurable and defaults to `openai/gpt-oss-20b` after live calls found the previous `llama-3.1-8b-instant` retired (`model_not_found`). Judge defaults to `openai/gpt-oss-120b`.
  - Nightly/on-demand `.github/workflows/rag-eval.yml` with secret guard, baseline delta report, and artifact upload; offline validation added to `.github/workflows/ci.yml`; README evaluation section updated.
  - Measured baseline (`eval/results/baseline-v1.json`/`.md`): Recall@5/10 1.000, MRR/nDCG@10 1.000, context precision@5 0.211, faithfulness 1.000, answer relevance 1.000, refusal accuracy 1.000, p50/p95 e2e 7487/8003 ms, generation/judge tokens 20,615/21,545, estimated cost $0.01296 for 24 questions at GroqCloud list prices.
- **Files:** `eval/corpus.jsonl`, `eval/dataset.jsonl`, `eval/harness.py`, `eval/metrics.py`, `eval/judge.py`, `eval/run_eval.py`, `eval/README.md`, `eval/results/baseline-v1.json`, `eval/results/baseline-v1.md`, `backend/app/services/llm.py`, `backend/app/services/vector_store.py`, `backend/app/core/config.py`, `backend/.env.example`, `.github/workflows/rag-eval.yml`, `backend/tests/unit/test_eval_harness.py`, `backend/tests/unit/test_llm_usage.py`, `backend/tests/unit/test_vector_store.py`, `README.md`.
- **Difficulty:** Medium.
- **Benefit:** Credible quality claims, regression safety, learning value, interview evidence.
- **Verification (completed):**
  - Harness/unit tests for metrics, validation, fake-service evaluation, judge parsing, cost/token accounting, failure recording, Markdown rendering, usage wrapper, and idempotent namespace delete.
  - Live run produced Recall@5/10, MRR, nDCG@10, faithfulness, answer relevance, refusal accuracy, latency, tokens, and cost; stored with dataset/corpus hashes, model/prompt versions, commit/dirty state, and prices.
  - Baseline comparison/delta and threshold/regression flags implemented for re-runs after retrieval changes.
  - Full suite: **136 passed, 1 warning**; `compileall` passed.
- **Remaining:** dataset is synthetic and small, retrieval/judge scores are saturated, judge is uncalibrated, and cost excludes ingestion/infrastructure. Expand/human-calibrate dataset before claiming real retrieval gains.

#### P1.6 Add tenant-wide deletion, cache purge, and audit events

- **Why:** Per-document deletion exists, but cached answers and all-tenant data deletion do not. This is a data-lifecycle/compliance gap.
- **What is missing:** `DELETE /api/v1/tenant/data` (or an admin-only equivalent), cache purge/version bump, audit log, confirmation safeguards.
- **Files:** `backend/app/api/v1/documents.py` (or new `tenant.py`), `backend/app/services/vector_store.py` (`delete_all_user_data` exists but is unexposed), cache service, audit module.
- **Difficulty:** Medium.
- **Benefit:** Correct deletion semantics, compliance readiness, operational trust.
- **Verification:**
  - Delete all tenant data; assert namespace empty and cache keys invalidated.
  - Attempt deletion as another tenant; assert 403/404.
  - Audit log contains actor, tenant, action, timestamp, result.

### Priority 2 — High-value AI Engineering improvements

#### P2.1 Add a similarity threshold, configurable top-K, metadata filters, and dedup/MMR

- **Why:** Top-5 always returns something. Irrelevant chunks dilute context and increase hallucination. This is the cheapest retrieval-quality win.
- **What is missing:** Score threshold, config, filtering, dedup, MMR, score logging.
- **Files:** `backend/app/api/v1/chat.py`, `backend/app/services/vector_store.py`, `backend/app/core/config.py`, `backend/app/services/llm.py`, tests.
- **Difficulty:** Easy–Medium.
- **Benefit:** Higher context precision, fewer tokens, better grounding.
- **Verification:** Evaluate Recall@K and context precision before/after; log scores; add tests that low-score matches are dropped.

#### P2.2 Add cross-encoder reranking

- **Why:** A reranker usually improves precision more than adding another first-stage retriever, especially when top-20 contains near-misses.
- **What is missing:** Candidate retrieval (e.g., top 20), a reranker service/model, latency budget, fallback if reranker fails.
- **Files:** new `backend/app/services/reranker.py`, `chat.py`, `requirements.txt`, `eval/`.
- **Difficulty:** Medium.
- **Benefit:** Better answer grounding at moderate latency/cost.
- **Verification:** Measure nDCG@10/context precision/faithfulness with and without rerank; measure p95 latency; assert graceful fallback.

#### P2.3 Add citations and source attribution end-to-end

- **Why:** Users cannot verify answers; this is a core RAG product feature and a strong interview topic.
- **What is missing:** Stable source IDs/page numbers in metadata; prompt instruction to cite; response schema with `sources`; frontend rendering; citation verification.
- **Files:** `backend/app/tasks/ingestion.py`, `backend/app/services/vector_store.py`, `backend/app/services/llm.py`, `backend/app/api/v1/chat.py`, `frontend/app/chat/page.tsx`, tests/eval.
- **Difficulty:** Medium.
- **Benefit:** Trust, explainability, differentiation, evaluation of citation accuracy.
- **Verification:** Every answer includes sources; citations map to retrieved chunks; test unanswerable questions; measure citation precision/recall.

#### P2.4 Add hybrid retrieval (BM25 + dense + RRF) only if evaluation justifies it

- **Why:** Dense retrieval misses exact identifiers, error codes, and rare terms. Hybrid retrieval can fix that.
- **What is missing:** A keyword index (Postgres full-text/OpenSearch/in-memory BM25), RRF fusion, evaluation.
- **Files:** new retrieval service, `vector_store.py`, `chat.py`, `eval/`, possibly a DB.
- **Difficulty:** Hard.
- **Benefit:** Better exact-term recall; credible retrieval-engineering story.
- **Verification:** Build an exact-term subset; compare Recall@K/MRR dense vs hybrid; only ship if the delta is real.

#### P2.5 Add query rewriting and conversation history (if multi-turn is a goal)

- **Why:** Follow-up questions currently have no context. Query rewriting can improve retrieval for conversational queries.
- **What is missing:** Conversation store, history-aware query rewrite, token budget for history, UI support.
- **Files:** `backend/app/api/v1/chat.py`, `backend/app/services/llm.py`, new history service/table, `frontend/app/chat/page.tsx`.
- **Difficulty:** Medium–Hard.
- **Benefit:** Better multi-turn UX and retrieval; more realistic product.
- **Verification:** Multi-turn eval set; measure retrieval/answer quality with and without rewriting; test history privacy/tenant isolation.

#### P2.6 Add observability: structured logs, request IDs, token/latency/retrieval scores, traces

- **Why:** Debugging a RAG system without retrieval scores and token usage is guesswork. This is also a strong production-engineering signal.
- **What is missing:** JSON logs, correlation IDs, verified tenant in logs, LLM/token/cost metrics, retrieval score logs, OpenTelemetry or Langfuse traces.
- **Files:** `backend/app/main.py`, new `backend/app/core/observability.py`, `chat.py`, `llm.py`, `vector_store.py`, `requirements.txt`, deployment config.
- **Difficulty:** Medium.
- **Benefit:** Faster debugging, cost control, credible operations story.
- **Verification:** Follow one request end-to-end in traces/logs; assert tenant is the verified tenant; dashboard shows p50/p95, tokens, cost, cache hit rate, retrieval scores.

#### P2.7 Expand tests around security, cache, rate limiting, and failure modes

- **Why:** The current tests are a good start but miss the paths most likely to cause production bugs.
- **What is missing:** JWT tests, real Lua limiter tests, cache invalidation/failure tests, delete isolation, partial ingestion, LLM retries, prompt construction, frontend E2E.
- **Files:** `backend/tests/...`, new frontend tests, CI config.
- **Difficulty:** Medium.
- **Benefit:** Confidence, regression safety, interview evidence.
- **Verification:** Coverage report; mutation/failure injection; CI green.

#### P2.8 Harden prompt injection and output grounding

- **Why:** Uploaded documents are untrusted. The current prompt does not clearly separate instructions from data, and titles are unsanitized.
- **What is missing:** Untrusted-context framing, title sanitization, citation verification, refusal policy, red-team tests.
- **Files:** `backend/app/services/llm.py`, `backend/app/tasks/ingestion.py`, `backend/app/utils/file_validator.py`, tests/eval.
- **Difficulty:** Medium.
- **Benefit:** Safer, more trustworthy answers.
- **Verification:** Red-team documents with injection attempts; assert they are treated as data; measure refusal accuracy and citation correctness.

### Priority 3 — Production engineering and portfolio polish

#### P3.1 Expand CI/CD

- **Why:** CI only runs backend tests. It would not catch a broken Docker healthcheck, a frontend build failure, or a vulnerable dependency.
- **What is missing:** Frontend build, Docker build/smoke test, lint/type check, coverage, `pip-audit`, secret scan, deploy step.
- **Files:** `.github/workflows/ci.yml`, new workflow files, `requirements-dev.txt`, `frontend/package.json`.
- **Difficulty:** Easy–Medium.
- **Benefit:** Prevent regressions; credible engineering hygiene.
- **Verification:** Open a PR with a deliberate failure in each job; assert CI catches it.

#### P3.2 Reconcile documentation with implementation

- **Why:** `ARCHITECTURE.md` claims features that do not exist. This is worse than having fewer features, because an interviewer will probe them.
- **What is missing:** Accurate architecture diagram, implemented vs planned sections, correct model/embedding/limit/caching details, removal of fake SQL/streaming/background claims.
- **Files:** `README.md`, `ARCHITECTURE.md`, `DOCUMENTATION.md`, add `docs/` and a real demo GIF or remove the reference.
- **Difficulty:** Easy.
- **Benefit:** Credibility, clearer roadmap, fewer interview traps.
- **Verification:** Every claim in docs links to a file/line or is labeled “planned.”

#### P3.3 Improve listing/delete performance

- **Why:** Listing is O(N) over vectors + per-document fetches; delete is unbounded. This will not scale.
- **What is missing:** Registry-based summaries, batched metadata fetch, pagination, batched deletes, caching of document summaries.
- **Files:** `backend/app/api/v1/documents.py`, `backend/app/services/vector_store.py`, document registry.
- **Difficulty:** Medium.
- **Benefit:** Lower latency/cost; scalable list/delete.
- **Verification:** Load test with 1k/10k chunks; assert p95 and provider call counts; delete a 5k-chunk document successfully.

#### P3.4 Security hardening and dependency updates

- **Why:** Old pinned dependencies, no scanner, no security headers, no RBAC/quotas.
- **What is missing:** `pip-audit`, Dependabot/Renovate, security headers, parser limits, RBAC/quotas, secret scanning, key rotation docs.
- **Files:** `requirements.txt`, `next.config.js`, `backend/Dockerfile`, CI, auth/tenant modules.
- **Difficulty:** Medium.
- **Benefit:** Lower risk; production credibility.
- **Verification:** Clean audit/scan; headers present; parser bomb test rejected; RBAC tests.

#### P3.5 Frontend polish: real streaming, citations, filenames, markdown

- **Why:** The fake typing animation and UUID titles undercut the demo. Citations are a key RAG feature.
- **What is missing:** SSE/streaming endpoint, citation rendering, filename/title display, markdown rendering, loading/error states.
- **Files:** `backend/app/api/v1/chat.py`, `frontend/app/chat/page.tsx`, `frontend/components/document-list.tsx`, `frontend/package.json`.
- **Difficulty:** Medium.
- **Benefit:** Better demo, stronger portfolio signal.
- **Verification:** Manual UX test; E2E test; measured time-to-first-token.

#### P3.6 Add quotas, retention, cost tracking, and load tests

- **Why:** Production multi-tenancy needs cost controls and evidence of behavior under load.
- **What is missing:** Per-tenant document/vector/token quotas, retention policy, cost dashboards, Locust/k6 scenarios for chat and ingest, SLOs.
- **Files:** new quota/billing module, `locustfile.py`, docs, CI/nightly.
- **Difficulty:** Medium.
- **Benefit:** Cost safety, operational confidence, portfolio evidence.
- **Verification:** Quota enforcement tests; load test report with p50/p95/error rate; cost per 1k requests.

### Suggested sequence

| Phase | Work | Outcome |
|---|---|---|
| 1 (1–2 days) | P1.3 healthcheck (done), P1.4 validation/error mapping (done), P1.1 cache correctness (done) | Immediate reliability/correctness wins; easy to demo. |
| 2 (3–5 days) | P1.2 registry/status/reconciliation, P1.6 deletion/audit | Durable ingestion and real data lifecycle. |
| 3 (3–5 days) | P1.5 evaluation harness + baseline (done) | Credible RAG evidence; foundation for tuning. |
| 4 (3–5 days) | P2.1 threshold/filters, P2.2 rerank, P2.3 citations | Measurable quality improvement; strong demo. |
| 5 (2–4 days) | P2.6 observability, P2.7 tests, P3.1 CI | Production-engineering credibility. |
| 6 (optional) | P2.4 hybrid, P2.5 history, P3.5 streaming | Differentiation, only if the evaluation supports it. |

### What not to do

- Do not add Kubernetes. A single container on Render/Fly.io/Cloud Run is enough.
- Do not split into microservices. The bottleneck is data lifecycle and quality, not service boundaries.
- Do not add every retrieval technique at once. Measure first.
- Do not migrate vector databases just for the resume; Pinecone is fine until you have evidence it is the bottleneck.
- Do not claim production readiness or metrics you have not measured.
- Do not build an agent framework before the basic RAG loop is evaluated and grounded.

---

## 13. Final Technical Assessment

### 13.1 Strongest engineering aspects

1. **Tenant identity and namespace discipline.** Tenant ID comes from a verified Supabase JWT (`app_metadata.tenant_id` or `sub`), not from a client header. Every Pinecone operation passes `namespace=self.tenant_id`. The `X-Tenant-ID` bypass test is a strong touch. This is the most interview-defensible part of the project.
2. **JWT verification quality.** Issuer, audience, expiry, algorithm allowlist, and header/key algorithm consistency are all checked. `app_metadata` is the correct claim choice.
3. **Layered file validation.** Extension, declared MIME, inferred MIME, magic bytes, text safety, and size are all validated. This is above average for a portfolio project.
4. **Atomic rate limiting.** The Lua sliding-window limiter with hashed keys and `Retry-After` is well done. It shows real Redis/concurrency thinking.
5. **Error translation and non-root Docker.** Provider errors are mapped to generic client responses; the Docker image runs as a non-root user and uses a multi-stage build.
6. **A real, fast, offline test baseline.** 65 tests now pass in ~4 seconds (32 in 0.60 seconds at audit time) with fakeredis and mocks. The project is testable without provider keys.
7. **Honest README caveats.** README admits no streaming and no direct Postgres access, and leaves benchmark numbers TBD. That honesty is valuable—but it is undercut by `ARCHITECTURE.md`.

### 13.2 Most important weaknesses

1. ~~**No RAG evaluation or quality evidence.**~~ **✅ Resolved (P1.5):** `eval/` harness with retrieval/generation metrics, versioned synthetic dataset, measured baseline, live CI workflow, and regression comparison/threshold flags. Remaining: larger human-calibrated dataset.
2. ~~**No durable ingestion or document registry.**~~ **✅ Resolved (P1.2):** SQLite registry, durable worker queue, status machine, retry, and reconciliation endpoint/CLI. Pinecone remains the vector store; registry is the document source of truth.
3. **Cache correctness.** ✅ Resolved by P1.1: versioned keys, mutation invalidation, no fallback caching, and best-effort Redis handling. Remaining: single-flight is process-local; no cache metrics or eviction policy.
4. **Weak grounding.** No threshold, no rerank, no citations, no entailment check, and a prompt that does not clearly treat documents as untrusted data.
5. **No observability.** No structured logs, request IDs, metrics, traces, token/cost tracking, or retrieval-score logging.
6. **Documentation overclaims.** Supabase tables/RLS/storage, background tasks, streaming, chat history, filters, reconciliation endpoint, and OpenAI embeddings are described but not implemented.
7. **Testing gaps.** No real JWT tests, no real Lua limiter test, no delete-isolation test. P1.1 added cache invalidation/failure coverage; P1.5 added evaluation metrics/harness unit tests and a live baseline.
8. **Scalability issues.** Listing is O(N) with per-document fetches; deletes are unbounded; ingestion is inline; threadpool saturation is possible.
9. **Operational issues.** Docker healthcheck/readiness fixed in P1.3, but there is still no frontend/Docker/security CI, old dependencies, and no scanner.

### 13.3 What would prevent production readiness

- No durable document state or ingestion recovery.
- Per-document cache invalidation is fixed (P1.1); tenant-wide data lifecycle/deletion is still missing.
- No human-calibrated evaluation quality gates or production observability/cost tracking (P1.5 added an offline baseline harness and basic synthetic evaluation).
- No observability or cost/token tracking.
- No explicit timeouts/retries for Pinecone and Groq; Redis timeouts were added in P1.1; no graceful shutdown for ingestion.
- No RBAC/quotas/audit logs for multi-user tenants.
- No prompt-injection/parser-hardening story.
- CI/CD gaps and live Docker build verification (healthcheck itself fixed in P1.3).
- Documentation that does not match the system.

### 13.4 The most valuable improvements (P1.1–P1.5 completed; remaining prioritized)

1. **~~Fix cache correctness and failure handling~~ (P1.1 — ✅ completed 2026-12-14).** Versioned keys, mutation invalidation, fallback exclusion, best-effort Redis handling, timeouts, and process-local single-flight are implemented and tested.
2. **Add a durable document registry, status, and reconciliation** (P1.2 — ✅ completed 2026-12-16). Unlocks reliability, updates, deletion, audit, and a credible architecture.
3. **Harden input validation and error mapping** (P1.4 — ✅ completed 2026-12-16). Whitespace/empty validation, tenant claim checks, standardized error codes, and 4xx/502/503 mapping are implemented and tested.
4. **Build the RAG evaluation harness and publish a baseline** (P1.5 — ✅ completed 2026-12-16). Versioned dataset, pure metrics, LLM judge, CLI/CI, and a measured synthetic baseline with honest caveats are implemented; it turns “I built RAG” into “I measured and improved RAG.”
5. **Add tenant-wide deletion, cache purge, and audit events** (P1.6). Closes the remaining data-lifecycle/compliance gap.
6. **Add citations plus a similarity threshold and reranking** (P2.1–P2.3). It directly improves grounding and gives users verifiable answers; baseline context precision@5 0.21 shows headroom.
7. **Add observability and expand tests** (P2.6–P2.7). It makes the system debuggable and gives you evidence for interviews.

If you only have a weekend: expand the evaluation dataset with harder/paraphrased and human-calibrated questions, then use it to tune retrieval thresholds/reranking. Cache invalidation, durable ingestion, health/readiness, input/error mapping, and the evaluation harness are already implemented (P1.1–P1.5).

### 13.5 Features to be prepared to defend in an AI Engineer interview

Be ready to explain, with code references:

- **JWT/JWKS verification and tenant derivation.** Why `app_metadata` rather than `user_metadata`, why the header is ignored, what happens if the claim is missing.
- **Pinecone namespace isolation.** Every operation, including delete/list/fetch, and the tests that assert namespace behavior. Be honest that some tests mock the SDK.
- **The Lua sliding-window rate limiter.** Why Lua, why hashed keys, how `Retry-After` is computed, and the multi-instance clock caveat.
- **Layered file validation.** Extension vs MIME vs magic bytes, and what it does not protect against.
- **Ingestion rollback.** What is attempted, where it can fail, and why a durable registry/reconciliation is still needed.
- **Async wrappers around sync SDKs.** Why `to_thread`, what happens under threadpool saturation, and what you would change.
- **Error translation.** Which exceptions map to 400/401/413/429/502/503, and where the current mapping is inconsistent.
- **The basic RAG loop and cache lifecycle.** Chunking, embeddings, top-K, context budget, fallback, and P1.1's versioned keys, fallback exclusion, failure degradation, and process-local single-flight—plus the known limitations (cross-instance dedup, cache metrics, no threshold/citations).
- **Documentation honesty.** Say clearly: “The README’s TBD benchmarks are accurate; `ARCHITECTURE.md` is aspirational and I am correcting it.”

Do **not** try to defend features that are not implemented (streaming, background jobs, Supabase RLS, evaluation, citations). Interviewers respect a precise “not implemented yet; here is how I would do it” much more than an overclaim.

### 13.6 Final verdict

RagBase is a **credible early-stage portfolio project with a strong security skeleton and a thin RAG core**. It demonstrates that you can build a full-stack, multi-tenant LLM application and think about tenant isolation, JWT verification, rate limiting, and file validation. It does not yet demonstrate that you can measure, improve, and operate a RAG system.

To reach a strong junior AI Engineer / LLM Engineer portfolio standard, prioritize evidence over surface area:

- Measure retrieval and answer quality.
- Make ingestion durable and observable.
- Ground answers with citations.
- Fix cache/data-lifecycle correctness. **Per-document cache invalidation fixed in P1.1; tenant-wide deletion remains.**
- Make documentation match reality.

That combination will produce a much stronger interview narrative than adding more models, frameworks, or infrastructure.

---

*End of audit. This report is based on the repository state inspected on 2026-12-14. No source files were modified during the audit; only `RAG_AUDIT.md` was created. P1.1 source changes were made afterward, and this report was updated to record their implementation and verification.*

