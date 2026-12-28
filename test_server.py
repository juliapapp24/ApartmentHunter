import pytest

from apthunter import db


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "db_path", lambda: tmp_path / "t.db")
    from apthunter.server import App
    return App().flask.test_client()


def test_cross_site_requests_are_rejected(client):
    assert client.get("/api/state", base_url="http://127.0.0.1:8765").status_code == 200
    assert client.get("/api/state", base_url="http://evil.example").status_code == 403
    r = client.post("/api/refresh/stop", base_url="http://127.0.0.1:8765", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_validate_and_listings(client):
    base = "http://127.0.0.1:8765"
    r = client.post("/api/validate", json={"query": "(beds == 1 AND has(den)"}, base_url=base).get_json()
    assert r["ok"] and r["warnings"]
    r = client.post("/api/validate", json={"query": "beds =="}, base_url=base).get_json()
    assert not r["ok"] and r["error"]["pos"] is not None
    client.post("/api/settings", json={"query": "bedz == 1"}, base_url=base)
    assert client.get("/api/listings", base_url=base).get_json()["error"]["message"].startswith("Unknown word")
