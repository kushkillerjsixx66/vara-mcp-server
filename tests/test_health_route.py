from __future__ import annotations

from fastapi.testclient import TestClient

from src.server import app


def test_health_endpoint_is_registered_on_parent_app():
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["service"] == "vara-mcp"
    assert payload["mcp_base"] == "/api/mcp"
    assert payload["durable"]["backend"]
    assert isinstance(payload["durable"]["enabled"], bool)
    assert payload["ssrf_guard"]["module"] == "src.ssrf_guard"
    assert "vara_list_scans" in payload["tools"]
    assert "vara://scans" in payload["resources"]


def test_health_endpoint_is_not_nested_under_mcp_mount():
    with TestClient(app) as client:
        response = client.get("/api/mcp/health")

    assert response.status_code == 404
