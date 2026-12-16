# Ragbase

**A multi-tenant RAG platform for uploading knowledge and asking grounded questions through a React interface and FastAPI API.**

[![CI](https://github.com/mariamneffeti/ragbase/actions/workflows/ci.yml/badge.svg)](https://github.com/mariamneffeti/ragbase/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Node](https://img.shields.io/badge/Node.js-18%2B-339933?logo=nodedotjs&logoColor=white)](https://nodejs.org/)
[![License](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

## Overview

RagBase is an enterprise-pattern RAG system providing strict multi-tenant isolation, atomic Lua sliding-window rate limiting, and grounded AI responses. Document vectors are strictly partitioned into tenant-scoped Pinecone namespaces derived from cryptographically verified Supabase JWTs.

## Features

- Supabase passwordless authentication and backend JWT verification.
- Tenant-scoped document upload, listing, and deletion.
- PDF, DOCX, CSV, Markdown, and text extraction with chunking and embeddings.
- Retrieval-augmented chat using Pinecone context and Groq generation.
- Redis response caching and per-tenant request rate limits.
- Async FastAPI routes and background-friendly document processing.
- File type validation, request limits, and container health checks.
- Versioned RAG evaluation harness with retrieval/generation metrics and a measured baseline.
- Next.js dashboard for document management and chat.

Chat currently returns a complete JSON answer; token-by-token streaming is on the roadmap.

## Architecture

```mermaid
flowchart LR
    User[User] --> Web[React / Next.js]
    Web -->|JWT-authenticated HTTP| API[FastAPI]
    API --> Auth[Supabase Auth / JWT]
    API --> Cache[(Redis cache and rate limits)]
    Cache -->|cache miss| Vectors[(Pinecone tenant namespace)]
    Vectors -->|top-k context| LLM[Groq LLM]
    LLM --> Cache
    API --> Supabase[(Supabase Postgres)]
```

The current backend uses Supabase for identity validation; its main document retrieval path stores vectors and text metadata in Pinecone. Redis backs chat caching and rate limiting. Supabase Postgres is managed by the Supabase project rather than accessed directly by the backend's current request handlers.

## Stack

| Area | Technology |
| --- | --- |
| Frontend | React, Next.js, TypeScript, Supabase Auth |
| API | Python, FastAPI, Pydantic |
| Authentication | Supabase JWTs, PyJWT/JWKS verification |
| Vector search and embeddings | Pinecone |
| LLM | Groq |
| Cache and rate limiting | Redis |
| Managed identity/database | Supabase Auth and Postgres |
| Local runtime | Docker, Docker Compose |

## Quickstart

### Docker (recommended)

Requirements: Docker Compose and provider credentials for Supabase, Pinecone, and Groq.

```bash
cp backend/.env.example backend/.env
# Edit backend/.env and set SUPABASE_URL, PINECONE_API_KEY, and GROQ_API_KEY.
docker compose up --build
```

The API is available at `http://localhost:8000`; with `DEBUG=true`, interactive docs are at `http://localhost:8000/docs`. Start the frontend in a second terminal:

```bash
cd frontend
npm install
cp .env.local.example .env.local
# Set the Supabase frontend values and NEXT_PUBLIC_API_URL=http://localhost:8000.
npm run dev
```

### Manual backend setup

Requirements: Python 3.11+, Node.js 18+, and a running Redis instance. Set backend values as above; set `REDIS_URL` to your Redis URL.

```bash
cd backend
python -m venv .venv
# Activate .venv for your shell, then:
pip install -r requirements.txt
python -m uvicorn app.main:app --reload
```

Then run the frontend using the commands in the Docker section. The frontend environment template is `frontend/.env.local.example`.

## API Endpoints

All application routes are under `/api/v1`. Protected routes require `Authorization: Bearer <supabase-jwt>`.

| Method | Path | Purpose | Success |
| --- | --- | --- | --- |
| GET | `/health` | API and Redis health | `200` |
| POST | `/api/v1/documents/upload` | Upload and ingest a supported file | `201` |
| POST | `/api/v1/documents/ingest/text` | Ingest raw text and index chunks | `201` |
| GET | `/api/v1/documents/list` | List the caller's documents | `200` |
| DELETE | `/api/v1/documents/{document_id}` | Delete a document from the caller's namespace | `204` |
| POST | `/api/v1/chat/query` | Retrieve context and generate an answer | `200` |

## Multi-tenancy

The backend validates the bearer token against Supabase's JWKS and derives the tenant from the JWT `app_metadata.tenant_id`, falling back to the authenticated subject. Pinecone operations use that tenant ID as the namespace for writes, searches, listings, and deletions. The client-supplied `X-Tenant-ID` header is not the source of tenant identity. Chat cache keys also include the verified tenant ID so answers are not shared across tenants.

## Testing

Tests use `pytest`, fake Redis, and mocked vector/embedding/LLM services. They do not require provider keys or make real API calls.

```bash
cd backend
pip install -r requirements.txt
pytest
```

GitHub Actions runs the backend suite on pushes and pull requests, including
offline evaluation-harness unit tests and dataset validation. Live RAG
evaluation runs nightly/on-demand in `rag-eval.yml` when provider secrets are
configured.

## RAG Evaluation

The `eval/` directory contains a versioned synthetic corpus (30 documents),
24 labeled questions (18 answerable, 6 unanswerable), pure retrieval metrics,
an LLM-judge generation evaluation, and a measured baseline. See
[`eval/README.md`](eval/README.md) for methodology, commands, and limitations.

```bash
# Offline schema validation (no credentials needed)
python eval/run_eval.py --validate-only

# Live baseline against configured Pinecone/Groq credentials
python eval/run_eval.py --reset --ingest --cleanup --tenant eval-tenant \
  --output eval/results/baseline-v1.json
```

Measured baseline (2026-12-16, dataset v1, `openai/gpt-oss-20b` generation,
`openai/gpt-oss-120b` judge):

| Metric | Baseline |
| --- | ---: |
| Recall@5 / Recall@10 | 1.000 / 1.000 |
| MRR@10 / nDCG@10 | 1.000 / 1.000 |
| Context precision@5 | 0.211 |
| Faithfulness / answer relevance | 1.000 / 1.000 |
| Refusal accuracy | 1.000 |
| End-to-end latency p50 / p95 | 7487 / 8003 ms |
| Generation / judge tokens (24 questions) | 20,615 / 21,545 |
| Estimated generation + judge cost (24 questions) | $0.01296 |

Synthetic scores are saturated and this is a small regression baseline, not
evidence of production quality; full per-question results and caveats are in
[`eval/results/baseline-v1.md`](eval/results/baseline-v1.md) and
[`eval/README.md`](eval/README.md).

## Project Structure

```text
.
├── backend/
│   ├── app/api/                 # FastAPI routes and auth dependencies
│   ├── app/core/                # Settings and Redis rate limiter
│   ├── app/services/            # Pinecone and LLM integrations
│   ├── app/tasks/               # Document ingestion and reconciliation
│   ├── app/utils/               # File validation
│   └── tests/                   # Unit and API integration tests
├── frontend/                    # Next.js application
├── eval/                        # RAG evaluation dataset, harness, and baseline
├── .github/workflows/ci.yml     # Backend tests + offline eval validation
├── .github/workflows/rag-eval.yml # Nightly/on-demand live RAG evaluation
├── docker-compose.yml           # Local API and Redis services
└── README.md
```

## Key Technical Decisions

- **Tenant isolation:** derive identity from a verified JWT and pass it as the Pinecone namespace on every vector operation.
- **Caching:** cache generated answers in Redis for one hour using a SHA-256 hash of the question and the tenant ID; rate limits use tenant-scoped Redis keys.
- **Authentication:** validate Supabase JWT signature, issuer, audience, expiry, and allowed signing algorithm with JWKS keys.
- **Chunking:** uploaded files use character chunks (1,000 characters with 200 overlap); raw text ingestion uses 250-word chunks with 50-word overlap.
- **Retrieval:** embed the question, retrieve up to five matches from the tenant namespace, and pass their context to the LLM.
- **Generation model:** `LLM_MODEL_NAME` is configurable (default `openai/gpt-oss-20b`; the previous `llama-3.1-8b-instant` was retired by Groq).
- **Failure handling:** translate upstream vector, LLM, and rate-limit failures into API responses rather than returning provider internals.

## Performance & Reliability Highlights

- **Measured evaluation baseline:** synthetic 24-question dataset shows Recall@5 1.00, context precision@5 0.21, refusal accuracy 1.00, and 7.49 s p50 / 8.00 s p95 end-to-end latency; see [`eval/README.md`](eval/README.md).
- **Tenant-isolated retrieval and caching:** Pinecone namespaces and Redis keys are bound to the verified tenant, with versioned cache invalidation on ingestion/deletion.
- **Durable ingestion:** SQLite migration-backed document registry with status polling, retries, worker restart recovery, and reconciliation.
- **Offline test suite:** pytest covers auth claims, input/error mapping, cache failures, ingestion state transitions, health checks, and evaluation metrics without provider calls.

## Roadmap

- Add token-by-token chat streaming.
- Add support for hybrid search (BM25 sparse + dense vector embeddings).
- Multi-file batch upload support.

## License

MIT. See [LICENSE](LICENSE).

## Contact

**Meriem Neffeti**  
AI Automation Engineer  
Email: [neffetimeriem@gmail.com](mailto:neffetimeriem@gmail.com) · [LinkedIn](https://www.linkedin.com/in/meriem-neffeti-8a488a385/) · [GitHub](https://github.com/mariamneffeti)
