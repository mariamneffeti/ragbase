import pytest
from unittest.mock import patch
from app import healthcheck
from app.main import app
from app.core.config import settings
from pydantic import SecretStr


class _FakeResponse:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_healthcheck_module_probes_live_endpoint(monkeypatch):
    captured = {}

    def fake_urlopen(url, timeout):
        captured["url"] = url
        captured["timeout"] = timeout
        return _FakeResponse()

    monkeypatch.setenv("PORT", "8123")
    monkeypatch.setattr(healthcheck.urllib.request, "urlopen", fake_urlopen)
    assert healthcheck.main() == 0
    assert captured["url"] == "http://127.0.0.1:8123/live"


def test_healthcheck_module_returns_nonzero_on_failure(monkeypatch, capsys):
    def failing_urlopen(url, timeout):
        raise OSError("connection refused")

    monkeypatch.setattr(healthcheck.urllib.request, "urlopen", failing_urlopen)
    assert healthcheck.main() == 1
    assert "Healthcheck failed" in capsys.readouterr().err


@pytest.mark.asyncio
async def test_health_ok(client):
    response = await client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["redis"] == "ok"
    assert body["pinecone"] == "ok"
    assert body["groq"] == "ok"
    assert body["version"] == settings.APP_VERSION
    assert body["commit"] == settings.GIT_COMMIT


@pytest.mark.asyncio
async def test_health_degraded_when_redis_down(client):
    with patch.object(app.state.redis, "ping", side_effect=Exception("timeout")):
        response = await client.get("/health")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["redis"] == "unreachable"


@pytest.mark.asyncio
async def test_ready_ok(client):
    response = await client.get("/ready")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


@pytest.mark.asyncio
async def test_live_ok_when_dependencies_are_down(client):
    with patch.object(app.state.redis, "ping", side_effect=Exception("timeout")), patch(
        "app.services.vector_store._get_index",
        side_effect=RuntimeError("pinecone down"),
    ):
        response = await client.get("/live")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["version"] == settings.APP_VERSION
    assert body["commit"] == settings.GIT_COMMIT


@pytest.mark.asyncio
async def test_ready_returns_503_while_live_stays_200_when_redis_down(client):
    with patch.object(app.state.redis, "ping", side_effect=Exception("timeout")):
        ready = await client.get("/ready")
        live = await client.get("/live")

    assert ready.status_code == 503
    assert ready.json()["status"] == "degraded"
    assert ready.json()["redis"] == "unreachable"
    assert live.status_code == 200


@pytest.mark.asyncio
async def test_ready_degraded_when_pinecone_unavailable(client):
    with patch(
        "app.services.vector_store._get_index",
        side_effect=RuntimeError("pinecone down"),
    ):
        response = await client.get("/ready")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["pinecone"] == "unavailable"


@pytest.mark.asyncio
async def test_ready_degraded_when_pinecone_misconfigured(client):
    with patch.object(settings, "PINECONE_API_KEY", SecretStr("")):
        response = await client.get("/ready")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["pinecone"] == "misconfigured"


@pytest.mark.asyncio
async def test_ready_degraded_when_groq_misconfigured(client):
    with patch.object(settings, "GROQ_API_KEY", SecretStr("")):
        response = await client.get("/ready")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["groq"] == "misconfigured"
