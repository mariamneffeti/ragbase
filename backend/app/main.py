from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
import redis.asyncio as aioredis

from app.api.v1 import chat, documents
from app.core.config import settings
from app.core.errors import APIError
from app.core.request_limits import RequestBodyLimitMiddleware
from app.repositories.documents import DocumentRepository
from app.services.cache import AnswerCache, SingleFlight
from app.services.health import collect_readiness
from app.services.llm import (
    LLM_MODEL_NAME,
    LLM_PROMPT_VERSION,
    LLMService,
    LLMServiceError,
)
from app.tasks.ingestion_worker import DocumentIngestionWorker
from app.utils.file_validator import FileValidationError
from app.core.rate_limiter import (
    RateLimitExceededError,
    RateLimiterError,
    RateLimiterService,
)
from app.services.vector_store import VectorStoreError

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting up — initializing shared service singletons...")
    redis_client: aioredis.Redis | None = None
    try:
        redis_client = aioredis.from_url(
            settings.REDIS_URL.get_secret_value(),
            decode_responses=True,
            socket_timeout=settings.REDIS_SOCKET_TIMEOUT_SECONDS,
            socket_connect_timeout=settings.REDIS_CONNECT_TIMEOUT_SECONDS,
        )
        await redis_client.ping()

        app.state.redis = redis_client
        app.state.llm_service = LLMService()
        app.state.rate_limiter = RateLimiterService(redis_client=redis_client)
        app.state.answer_cache = AnswerCache(
            redis_client,
            SingleFlight(),
            model=LLM_MODEL_NAME,
            prompt_version=LLM_PROMPT_VERSION,
        )
        repository = DocumentRepository(settings.DOCUMENT_DB_PATH)
        await repository.initialize()
        app.state.document_repository = repository
        worker = DocumentIngestionWorker(
            repository,
            app.state.answer_cache,
        )
        await worker.start()
        app.state.ingestion_worker = worker
    except Exception as exc:
        logger.critical(
            "Startup aborted — service initialization failed: %s", exc, exc_info=True
        )
        raise

    logger.info("Startup complete.")
    yield

    logger.info("Shutting down — releasing resources...")
    try:
        await app.state.ingestion_worker.stop()
    except Exception:
        logger.exception("Failed to stop document ingestion worker cleanly.")
    await app.state.rate_limiter.close()
    if redis_client is not None:
        await redis_client.aclose()
    logger.info("Shutdown complete.")

assert "*" not in settings.ALLOWED_ORIGINS, (
    "Wildcard origin ('*') is incompatible with allow_credentials=True. "
    "Set ALLOWED_ORIGINS to explicit origin(s) in your environment config."
)

app = FastAPI(
    title="Enterprise Multi-Tenant RAG API",
    description="Secure, isolated document ingestion and context-grounded LLM inference.",
    version=settings.APP_VERSION,
    lifespan=lifespan,
    docs_url="/docs" if settings.DEBUG else None,
    redoc_url="/redoc" if settings.DEBUG else None,
    openapi_url="/openapi.json" if settings.DEBUG else None,
)

# Allows multipart framing overhead around the default 10 MiB file limit.
app.add_middleware(
    RequestBodyLimitMiddleware,
    max_body_bytes=10 * 1024 * 1024 + 64 * 1024,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Accept", "X-Tenant-ID"],
)

def _tenant_from(request: Request) -> str:
    return request.headers.get("X-Tenant-ID", "unknown")


@app.exception_handler(APIError)
async def api_error_handler(request: Request, exc: APIError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail, "error_code": exc.error_code},
        headers=exc.headers,
    )


@app.exception_handler(RequestValidationError)
async def request_validation_error_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={
            "detail": jsonable_encoder(exc.errors()),
            "error_code": "VALIDATION_ERROR",
        },
    )


_HTTP_STATUS_ERROR_CODES: dict[int, str] = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    413: "REQUEST_TOO_LARGE",
    422: "VALIDATION_ERROR",
    429: "RATE_LIMIT_EXCEEDED",
    500: "INTERNAL_ERROR",
    502: "BAD_GATEWAY",
    503: "SERVICE_UNAVAILABLE",
}


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(
    request: Request, exc: StarletteHTTPException
) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "detail": jsonable_encoder(exc.detail),
            "error_code": _HTTP_STATUS_ERROR_CODES.get(
                exc.status_code, "HTTP_ERROR"
            ),
        },
        headers=getattr(exc, "headers", None),
    )


@app.exception_handler(FileValidationError)
async def file_validation_exception_handler(
    request: Request, exc: FileValidationError
) -> JSONResponse:
    logger.warning(
        "File validation rejected upload | tenant=%s path=%s error=%s",
        _tenant_from(request), request.url.path, exc,
    )
    return JSONResponse(
        status_code=status.HTTP_400_BAD_REQUEST,
        content={
            "detail": str(exc),
            "error_code": "FILE_VALIDATION_FAILED",
        },
    )


@app.exception_handler(VectorStoreError)
async def vector_store_exception_handler(
    request: Request, exc: VectorStoreError
) -> JSONResponse:
    logger.error(
        "VectorStoreError | tenant=%s path=%s",
        _tenant_from(request), request.url.path,
        exc_info=True,
    )
    return JSONResponse(
        status_code=status.HTTP_502_BAD_GATEWAY,
        content={
            "detail": "A data storage or retrieval operation failed. Please try again later.",
            "error_code": "VECTOR_STORE_UNAVAILABLE",
        },
    )


@app.exception_handler(LLMServiceError)
async def llm_service_exception_handler(
    request: Request, exc: LLMServiceError
) -> JSONResponse:
    logger.error(
        "LLMServiceError | tenant=%s path=%s",
        _tenant_from(request), request.url.path,
        exc_info=True,
    )
    return JSONResponse(
        status_code=status.HTTP_502_BAD_GATEWAY,
        content={
            "detail": "The inference provider failed to generate a response. Please try again later.",
            "error_code": "LLM_UNAVAILABLE",
        },
    )


@app.exception_handler(RateLimitExceededError)
async def rate_limit_exceeded_handler(
    request: Request, exc: RateLimitExceededError
) -> JSONResponse:
    logger.warning(
        "Rate limit exceeded | tenant=%s path=%s",
        _tenant_from(request), request.url.path,
    )
    headers = {}
    if hasattr(exc, "retry_after_seconds") and exc.retry_after_seconds is not None:
        headers["Retry-After"] = str(exc.retry_after_seconds)
    return JSONResponse(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        headers=headers,
        content={
            "detail": "Too many requests. Please back off and retry shortly.",
            "error_code": "RATE_LIMIT_EXCEEDED",
        },
    )


@app.exception_handler(RateLimiterError)
async def rate_limiter_internal_handler(
    request: Request, exc: RateLimiterError
) -> JSONResponse:
    logger.error(
        "RateLimiterError | tenant=%s path=%s",
        _tenant_from(request), request.url.path,
        exc_info=True,
    )
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={
            "detail": "Request throttling is temporarily unavailable. Please try again later.",
            "error_code": "RATE_LIMITER_UNAVAILABLE",
        },
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(
    request: Request, exc: Exception
) -> JSONResponse:
    logger.error(
        "Unhandled exception | tenant=%s method=%s path=%s",
        _tenant_from(request), request.method, request.url.path,
        exc_info=True,
    )
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={
            "detail": "An unexpected internal error occurred.",
            "error_code": "INTERNAL_ERROR",
        },
    )

app.include_router(documents.router, prefix="/api/v1")
app.include_router(chat.router, prefix="/api/v1")

def _service_metadata() -> dict[str, str]:
    return {
        "version": settings.APP_VERSION,
        "commit": settings.GIT_COMMIT,
    }


@app.get("/live", tags=["Telemetry"])
async def liveness_check() -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content={"status": "ok", **_service_metadata()},
    )


@app.get("/health", tags=["Telemetry"])
@app.get("/ready", tags=["Telemetry"])
async def readiness_check(request: Request) -> JSONResponse:
    dependency_status = await collect_readiness(request.app.state.redis)
    content = {**dependency_status, **_service_metadata()}
    if dependency_status["status"] != "ok":
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=content,
        )
    return JSONResponse(status_code=status.HTTP_200_OK, content=content)
