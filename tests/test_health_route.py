from __future__ import annotations

from fastapi.testclient import TestClient

from src.server import app


def test_health_endpoint_is_registered_on_parent_app():
    client = TestClient(app)
    response = client.get("/health")
    nested_response = client.get("/api/mcp/health")
    client.close()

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
    assert nested_response.status_code == 404
