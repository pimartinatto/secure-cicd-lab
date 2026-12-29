from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)


def test_root_returns_version():
    r = client.get("/")
    assert r.status_code == 200
    assert "version" in r.json()


def test_healthz():
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}
