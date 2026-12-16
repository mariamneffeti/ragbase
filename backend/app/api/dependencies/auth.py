from __future__ import annotations

import logging

import jwt
from fastapi import Depends, Security, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

from app.core.config import settings
from app.core.errors import APIError

logger = logging.getLogger(__name__)

_ENV = settings.ENV.lower()
_bypass_requested = settings.DISABLE_AUTH
DISABLE_AUTH = _bypass_requested and _ENV in {"development", "test"}

if _bypass_requested and not DISABLE_AUTH:
    logger.error(
        "DISABLE_AUTH=true was set but ENV=%r is not a recognised dev/test "
        "environment — auth bypass is REFUSED. Set ENV=development explicitly.",
        _ENV,
    )

if DISABLE_AUTH:
    logger.warning(
        "AUTH IS DISABLED (ENV=%r) — dev mode only. "
        "Never deploy with ENV=development in production.",
        _ENV,
    )

_SUPABASE_URL = settings.SUPABASE_URL.get_secret_value().rstrip("/")
_JWKS_URL = f"{_SUPABASE_URL}/auth/v1/.well-known/jwks.json"
_EXPECTED_ISSUER = f"{_SUPABASE_URL}/auth/v1"
_JWT_LEEWAY_SECONDS = 10
_ALLOWED_ALGORITHMS = ["ES256", "RS256"]
_MAX_SUBJECT_LENGTH = 255
_MAX_TENANT_ID_LENGTH = 128

_jwks_client = jwt.PyJWKClient(_JWKS_URL, cache_keys=True, lifespan=3600)

security = HTTPBearer(auto_error=False)


def _extract_identity(payload: dict) -> dict:
    """Validate identity claims and derive a bounded tenant identifier."""
    user_id = payload.get("sub")
    if not isinstance(user_id, str):
        raise jwt.InvalidTokenError(
            "Token payload is missing a string identity subject (sub)."
        )
    user_id = user_id.strip()
    if not user_id or len(user_id) > _MAX_SUBJECT_LENGTH:
        raise jwt.InvalidTokenError(
            "Token payload subject (sub) is empty or exceeds the length limit."
        )

    app_metadata = payload.get("app_metadata")
    if app_metadata is None:
        app_metadata = {}
    if not isinstance(app_metadata, dict):
        raise jwt.InvalidTokenError("Token payload app_metadata must be an object.")

    raw_tenant_id = app_metadata.get("tenant_id")
    if raw_tenant_id is None or raw_tenant_id == "":
        raw_tenant_id = user_id
    if not isinstance(raw_tenant_id, str):
        raise jwt.InvalidTokenError("Token payload tenant_id must be a string.")
    tenant_id = raw_tenant_id.strip()
    if not tenant_id or len(tenant_id) > _MAX_TENANT_ID_LENGTH:
        raise jwt.InvalidTokenError(
            "Token payload tenant_id is empty or exceeds the length limit."
        )

    email = payload.get("email")
    supabase_role = payload.get("role")
    return {
        "sub": user_id,
        "tenant_id": tenant_id,
        "email": email if isinstance(email, str) else None,
        "supabase_role": supabase_role if isinstance(supabase_role, str) else None,
    }


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Security(security),
) -> dict:
    if DISABLE_AUTH:
        return {
            "sub": "dev-user-local",
            "email": "dev@localhost",
            "tenant_id": "dev-tenant-local",
        }

    if credentials is None:
        raise APIError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials.",
            error_code="AUTHENTICATION_REQUIRED",
        )

    token = credentials.credentials

    try:
        signing_key = _jwks_client.get_signing_key_from_jwt(token)

        unverified_header = jwt.get_unverified_header(token)
        token_alg = unverified_header.get("alg", "")
        key_alg = getattr(signing_key, "algorithm", None)
        if key_alg and token_alg != key_alg:
            logger.warning(
                "Token alg %r does not match JWK alg %r — rejecting.",
                token_alg,
                key_alg,
            )
            raise jwt.InvalidTokenError("Token algorithm inconsistent with signing key.")

        payload = jwt.decode(
            token,
            signing_key.key,
            algorithms=_ALLOWED_ALGORITHMS,
            audience="authenticated",
            issuer=_EXPECTED_ISSUER,
            leeway=_JWT_LEEWAY_SECONDS,
        )

        return _extract_identity(payload)

    except jwt.PyJWKClientConnectionError as exc:
        logger.warning("JWKS endpoint unreachable: %s", exc)
        raise APIError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication gateway temporarily unreachable.",
            error_code="AUTH_GATEWAY_UNAVAILABLE",
        ) from exc

    except jwt.ExpiredSignatureError:
        logger.info("Rejected expired token.")
        raise APIError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials.",
            error_code="INVALID_AUTH_CREDENTIALS",
        )

    except jwt.InvalidTokenError as exc:
        logger.warning("Rejected invalid token: %s", type(exc).__name__)
        raise APIError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials.",
            error_code="INVALID_AUTH_CREDENTIALS",
        ) from exc


def require_tenant_id(
    current_user: dict = Depends(get_current_user),
) -> str:
    raw_tenant_id = (
        current_user.get("tenant_id") if isinstance(current_user, dict) else None
    )
    if not isinstance(raw_tenant_id, str):
        raise APIError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials.",
            error_code="INVALID_TENANT_CLAIM",
        )
    tenant_id = raw_tenant_id.strip()
    if not tenant_id or len(tenant_id) > _MAX_TENANT_ID_LENGTH:
        raise APIError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials.",
            error_code="INVALID_TENANT_CLAIM",
        )
    return tenant_id