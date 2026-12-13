from fastapi.testclient import TestClient

from gaia.server import create_app


def test_packaged_desktop_can_read_and_preflight_a_json_write() -> None:
    client = TestClient(create_app())
    origin = "tauri://localhost"
    response = client.get("/runtime/status", headers={"Origin": origin})
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin

    headers = {
        "Origin": origin,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    }
    assert client.options("/kernel/tasks", headers=headers).status_code == 200
    for other in ("https://example.org", "null"):
        denied = client.options("/kernel/tasks", headers={**headers, "Origin": other})
        assert denied.status_code == 400
        assert "access-control-allow-origin" not in denied.headers
