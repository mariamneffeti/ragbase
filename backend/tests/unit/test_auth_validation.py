from __future__ import annotations

import jwt
import pytest

from app.api.dependencies.auth import _extract_identity, require_tenant_id
from app.core.errors import APIError


def test_extract_identity_uses_tenant_claim_and_trims():
    identity = _extract_identity(
        {
            "sub": "  user-1  ",
            "app_metadata": {"tenant_id": "  tenant-a  "},
            "email": "user@example.com",
            "role": "authenticated",
        }
    )

    assert identity["sub"] == "user-1"
    assert identity["tenant_id"] == "tenant-a"
    assert identity["email"] == "user@example.com"
    assert identity["supabase_role"] == "authenticated"


def test_extract_identity_falls_back_to_subject_when_tenant_missing_or_empty():
    assert _extract_identity({"sub": "user-1"})["tenant_id"] == "user-1"
    assert (
        _extract_identity({"sub": "user-1", "app_metadata": {}})["tenant_id"]
        == "user-1"
    )
    assert (
        _extract_identity(
            {"sub": "user-1", "app_metadata": {"tenant_id": ""}}
        )["tenant_id"]
        == "user-1"
    )


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"sub": None},
        {"sub": 123},
        {"sub": ""},
        {"sub": "   "},
        {"sub": "u" * 256},
        {"sub": "user-1", "app_metadata": "not-an-object"},
        {"sub": "user-1", "app_metadata": ["tenant-1"]},
        {"sub": "user-1", "app_metadata": {"tenant_id": 123}},
        {"sub": "user-1", "app_metadata": {"tenant_id": True}},
        {"sub": "user-1", "app_metadata": {"tenant_id": []}},
        {"sub": "user-1", "app_metadata": {"tenant_id": "   "}},
        {"sub": "user-1", "app_metadata": {"tenant_id": "t" * 129}},
    ],
)
def test_extract_identity_rejects_invalid_claim_types_and_lengths(payload):
    with pytest.raises(jwt.InvalidTokenError):
        _extract_identity(payload)


def test_extract_identity_accepts_claim_length_boundaries():
    identity = _extract_identity(
        {
            "sub": "u" * 255,
            "app_metadata": {"tenant_id": "t" * 128},
        }
    )

    assert len(identity["sub"]) == 255
    assert len(identity["tenant_id"]) == 128


@pytest.mark.parametrize(
    "current_user",
    [
        "not-a-dict",
        {},
        {"tenant_id": 123},
        {"tenant_id": ""},
        {"tenant_id": "   "},
        {"tenant_id": "t" * 129},
    ],
)
def test_require_tenant_id_rejects_invalid_current_user_claims(current_user):
    with pytest.raises(APIError) as exc_info:
        require_tenant_id(current_user)

    assert exc_info.value.status_code == 401
    assert exc_info.value.error_code == "INVALID_TENANT_CLAIM"


def test_require_tenant_id_returns_trimmed_value():
    assert require_tenant_id({"tenant_id": "  tenant-1  "}) == "tenant-1"
