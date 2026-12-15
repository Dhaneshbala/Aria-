"""Desktop single-server SPA serving — opt-in, hermetic, no real dist.

ARIA_SERVE_UI=1 makes FastAPI serve frontend/dist from the same origin as the
API (the desktop shell). Default behaviour must stay exactly as before:
unknown paths 404, /api/* stays JSON, and no test depends on a real build.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import main

INDEX_MARKER = "<title>ARIA TEST UI</title>"


@pytest.fixture
def fake_dist(tmp_path: Path) -> Path:
    dist = tmp_path / "frontend-dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text(
        f"<!doctype html><html><head>{INDEX_MARKER}</head>"
        "<body><div id=root></div></body></html>",
        encoding="utf-8",
    )
    (assets / "app.js").write_text("console.log('aria');", encoding="utf-8")
    (dist / "sw.js").write_text(
        "self.addEventListener('fetch', () => {});", encoding="utf-8"
    )
    (dist / "favicon.ico").write_bytes(b"ARIA-ICON")
    (dist / "inside.txt").write_text("DIST-NOT-SECRET", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("TOP-SECRET", encoding="utf-8")
    return dist


def _spa_app(dist: Path) -> FastAPI:
    app = FastAPI()

    @app.get("/api/health")
    async def health():
        return {"status": "ok"}

    @app.get("/api/ping")
    async def ping():
        return {"pong": True}

    assert main.install_spa_serving(app, dist) is True
    return app


@pytest.fixture
def client(monkeypatch, fake_dist: Path) -> TestClient:
    monkeypatch.setenv("ARIA_SERVE_UI", "1")
    return TestClient(_spa_app(fake_dist))


# ── Env off: exactly today's behaviour ──────────────────────────────────────


def test_env_off_leaves_unknown_paths_404(monkeypatch, fake_dist: Path):
    monkeypatch.delenv("ARIA_SERVE_UI", raising=False)
    app = FastAPI()

    @app.get("/api/health")
    async def health():
        return {"status": "ok"}

    assert main.install_spa_serving(app, fake_dist) is False
    c = TestClient(app)
    assert c.get("/").status_code == 404
    assert c.get("/study/plan").status_code == 404
    missing = c.get("/api/unknown")
    assert missing.status_code == 404
    assert missing.headers["content-type"].startswith("application/json")
    assert c.get("/api/health").json() == {"status": "ok"}


def test_env_other_than_one_is_off(monkeypatch, fake_dist: Path):
    monkeypatch.setenv("ARIA_SERVE_UI", "true")
    assert main.install_spa_serving(FastAPI(), fake_dist) is False


# ── Env on: index, assets, API namespace ────────────────────────────────────


def test_root_serves_index_html(client: TestClient):
    r = client.get("/")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert INDEX_MARKER in r.text


def test_client_route_falls_back_to_index(client: TestClient):
    r = client.get("/study/plan?tab=week")
    assert r.status_code == 200
    assert INDEX_MARKER in r.text


def test_root_level_dist_file_is_served(client: TestClient):
    r = client.get("/favicon.ico")
    assert r.status_code == 200
    assert r.content == b"ARIA-ICON"


def test_asset_file_is_served_from_mount(client: TestClient):
    r = client.get("/assets/app.js")
    assert r.status_code == 200
    assert r.text == "console.log('aria');"
    assert "javascript" in r.headers["content-type"]
    assert "immutable" in r.headers["cache-control"]
    assert "max-age=31536000" in r.headers["cache-control"]


def test_app_shell_is_revalidated_not_cached(client: TestClient):
    for path in ("/", "/index.html", "/study/plan"):
        r = client.get(path)
        assert r.status_code == 200
        assert r.headers["cache-control"] == "no-cache, must-revalidate"


def test_service_worker_is_revalidated_not_cached(client: TestClient):
    r = client.get("/sw.js")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-cache, must-revalidate"


def test_head_root_returns_headers_only(client: TestClient):
    r = client.head("/")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert r.content == b""


def test_api_routes_still_work(client: TestClient):
    assert client.get("/api/health").json() == {"status": "ok"}
    assert client.get("/api/ping").json() == {"pong": True}


@pytest.mark.parametrize("method", ["get", "post", "delete"])
def test_unknown_api_path_stays_json_404(client: TestClient, method: str):
    r = getattr(client, method)("/api/does-not-exist")
    assert r.status_code == 404
    assert r.headers["content-type"].startswith("application/json")
    assert r.json()["detail"] == "Not found"


def test_docs_and_openapi_are_not_spa_routes(client: TestClient):
    spec = client.get("/openapi.json")
    assert spec.status_code == 200
    assert "openapi" in spec.json()

    docs = client.get("/docs")
    assert docs.status_code == 200
    assert "swagger" in docs.text.lower()

    # Unknown paths under a reserved root stay 404 rather than booting the SPA.
    assert client.get("/docs/not-a-real-page").status_code == 404


# ── Missing dist / path traversal ───────────────────────────────────────────


def test_missing_dist_is_non_fatal_and_skips_spa(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("ARIA_SERVE_UI", "1")
    app = FastAPI()
    assert main.install_spa_serving(app, tmp_path / "no-dist") is False
    c = TestClient(app)
    assert c.get("/").status_code == 404
    assert c.get("/study/plan").status_code == 404


def test_index_without_assets_is_non_fatal(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("ARIA_SERVE_UI", "1")
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text(INDEX_MARKER, encoding="utf-8")

    app = FastAPI()
    assert main.install_spa_serving(app, dist) is True
    c = TestClient(app)
    assert INDEX_MARKER in c.get("/").text
    assert c.get("/assets/app.js").status_code == 404


@pytest.mark.parametrize(
    "path",
    [
        "/assets/%2e%2e/inside.txt",
        "/assets/..%2f..%2foutside.txt",
        "/assets/%2e%2e/%2e%2e/outside.txt",
        "/%2e%2e/%2e%2e/outside.txt",
        "/..%2foutside.txt",
    ],
)
def test_path_traversal_is_blocked(client: TestClient, path: str):
    r = client.get(path)
    assert r.status_code in (400, 404)
    assert "TOP-SECRET" not in r.text
    assert "DIST-NOT-SECRET" not in r.text
