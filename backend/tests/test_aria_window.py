"""Desktop shell helpers — hermetic, no GUI window, no real server on 8000.

The native launcher starts a sidecar and a WKWebView in real use. These tests
cover the pure/pluggable pieces (config, model checks, port picking, health
wait, sidecar env, headless mode) with fakes or loopback servers on ephemeral
ports only.
"""

from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import aria_window

# ── URL / config ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("http://127.0.0.1:11434", "http://127.0.0.1:11434"),
        ("http://127.0.0.1:11434/", "http://127.0.0.1:11434"),
        ("http://localhost:11434/api/tags", "http://localhost:11434"),
        ("http://localhost:11434/api/generate/", "http://localhost:11434"),
        ("  http://ollama.local:11500/api/chat  ", "http://ollama.local:11500"),
        ("", "http://127.0.0.1:11434"),
        ("   ", "http://127.0.0.1:11434"),
    ],
)
def test_normalize_ollama_url(raw, expected):
    assert aria_window._normalize_ollama_url(raw) == expected


def test_configured_models_defaults_when_config_missing(tmp_path):
    assert aria_window.configured_models(tmp_path / "missing.json") == list(
        aria_window.DEFAULT_MODELS
    )
    assert list(aria_window.DEFAULT_MODELS) == [
        "qwen3.5:4b",
        "qwen3.5:9b",
        "qwen3-embedding:0.6b",
    ]


def test_configured_models_reads_saved_choices(tmp_path):
    cfg = tmp_path / "config.json"
    cfg.write_text(
        json.dumps(
            {
                "model": "custom-main:1b",
                "hard_model": "custom-hard:2b",
                "embedding_model": "custom-embed:3b",
            }
        ),
        encoding="utf-8",
    )
    assert aria_window.configured_models(cfg) == [
        "custom-main:1b",
        "custom-hard:2b",
        "custom-embed:3b",
    ]


def test_configured_models_partial_and_blank_fields_use_defaults(tmp_path):
    cfg = tmp_path / "config.json"
    cfg.write_text(
        json.dumps({"model": "only-main:1b", "hard_model": "   "}),
        encoding="utf-8",
    )
    assert aria_window.configured_models(cfg) == [
        "only-main:1b",
        "qwen3.5:9b",
        "qwen3-embedding:0.6b",
    ]


@pytest.mark.parametrize("payload", ["{not json", "[]", "null", '"text"'])
def test_configured_models_survives_bad_json(tmp_path, payload):
    cfg = tmp_path / "config.json"
    cfg.write_text(payload, encoding="utf-8")
    assert aria_window.configured_models(cfg) == list(aria_window.DEFAULT_MODELS)


# ── Models ──────────────────────────────────────────────────────────────────


def test_model_present_handles_registry_latest_suffix():
    assert aria_window.model_present("mxbai-embed-large", ["mxbai-embed-large:latest"])
    assert aria_window.model_present("qwen3.5:4b", ["qwen3.5:4b"])
    assert not aria_window.model_present("qwen3.5:4b", ["qwen3.5:9b"])
    assert not aria_window.model_present("qwen3.5:4b", ["qwen3.5"])


def test_missing_models_preserves_order():
    installed = ["qwen3.5:9b", "qwen3-embedding:0.6b:latest"]
    assert aria_window.missing_models(
        ["qwen3.5:4b", "qwen3.5:9b", "qwen3-embedding:0.6b"], installed
    ) == ["qwen3.5:4b", "qwen3-embedding:0.6b"]


def test_check_models_reports_missing_without_blocking(monkeypatch):
    monkeypatch.setattr(
        aria_window, "installed_models", lambda timeout=10: ["qwen3.5:4b"]
    )
    assert aria_window.check_models(["qwen3.5:4b", "qwen3.5:9b"]) == ["qwen3.5:9b"]


def test_check_models_unreachable_ollama_warns_for_all(monkeypatch):
    monkeypatch.setattr(aria_window, "installed_models", lambda timeout=10: None)
    assert aria_window.check_models(["qwen3.5:4b"]) == ["qwen3.5:4b"]


def test_check_models_uses_config_when_required_omitted(monkeypatch, tmp_path):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"model": "saved:1b"}), encoding="utf-8")
    monkeypatch.setattr(aria_window, "CONFIG_FILE", cfg)
    monkeypatch.setattr(aria_window, "installed_models", lambda timeout=10: [])
    assert "saved:1b" in aria_window.check_models()


# ── Frontend build check ────────────────────────────────────────────────────


def test_ensure_frontend_detects_build(tmp_path):
    (tmp_path / "index.html").write_text("<html>ARIA</html>", encoding="utf-8")
    assert aria_window.ensure_frontend(tmp_path) == (True, "built")


def test_ensure_frontend_missing_shows_build_command(tmp_path):
    ok, msg = aria_window.ensure_frontend(tmp_path / "dist")
    assert ok is False
    assert "cd frontend" in msg
    assert "npm run build" in msg


def test_error_html_mentions_title():
    page = aria_window.error_html("Ollama needed", "install it")
    assert "Ollama needed" in page and "install it" in page


# ── Ports / health / server detection ───────────────────────────────────────


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_first_free_port_bindable():
    port = aria_window.first_free_port(_free_port(), tries=1)
    assert port is not None
    with socket.socket() as s:
        s.bind(("127.0.0.1", port))


def test_first_free_port_skips_busy_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = int(s.getsockname()[1])
        assert aria_window.first_free_port(port, tries=1) is None


def test_wait_for_health_retries_until_ok(monkeypatch):
    calls: list[str] = []

    def fake_ok(url: str, timeout: float) -> bool:
        calls.append(url)
        return len(calls) >= 3

    monkeypatch.setattr(aria_window, "_http_ok", fake_ok)
    monkeypatch.setattr(aria_window.time, "sleep", lambda _s: None)

    assert aria_window.wait_for_health(port=12345, timeout=5) is True
    assert len(calls) == 3
    assert calls[0] == "http://127.0.0.1:12345/api/health"


def test_wait_for_health_times_out(monkeypatch):
    monkeypatch.setattr(aria_window, "_http_ok", lambda _u, timeout=3: False)
    monkeypatch.setattr(aria_window.time, "sleep", lambda _s: None)
    assert aria_window.wait_for_health(port=12345, timeout=0.01) is False


class _FullARIA(BaseHTTPRequestHandler):
    """Healthy current server: JSON health + HTML UI (single-server mode)."""

    def do_GET(self):
        if self.path == "/api/health":
            body = json.dumps({"status": "ok"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
        elif self.path == "/":
            body = b"<html>ARIA</html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
        else:
            body = b'{"detail":"Not found"}'
            self.send_response(404)
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class _StaleAPIOnly(_FullARIA):
    """Pre-single-server backend: health ok, UI 404s (the old :8000 bug)."""

    def do_GET(self):
        if self.path == "/api/health":
            body = json.dumps({"status": "ok"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
        else:
            body = b'{"detail":"Not Found"}'
            self.send_response(404)
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def loopback_server():
    servers: list[HTTPServer] = []

    def _start(handler) -> int:
        srv = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return int(srv.server_address[1])

    yield _start
    for srv in servers:
        srv.shutdown()
        srv.server_close()


def test_reuse_detects_full_server(loopback_server):
    port = loopback_server(_FullARIA)
    assert aria_window.server_already_running(port=port, timeout=2) is True
    assert aria_window.serves_ui(port=port, timeout=2) is True


def test_stale_server_health_ok_ui_missing(loopback_server):
    port = loopback_server(_StaleAPIOnly)
    assert aria_window.server_already_running(port=port, timeout=2) is True
    assert aria_window.serves_ui(port=port, timeout=2) is False


def test_select_target_reuses_full_server(loopback_server, monkeypatch):
    port = loopback_server(_FullARIA)
    monkeypatch.setattr(aria_window, "PORT", port)
    assert aria_window.select_target() == (port, False)


def test_select_target_skips_stale_server(loopback_server, monkeypatch):
    port = loopback_server(_StaleAPIOnly)
    monkeypatch.setattr(aria_window, "PORT", port)
    got_port, start_own = aria_window.select_target()
    assert start_own is True
    assert got_port != port


# ── Sidecar ─────────────────────────────────────────────────────────────────


class _FakeProc:
    def __init__(self, rc=1):
        self._rc = rc
        self.terminated = False
        self.killed = False

    def poll(self):
        return self._rc

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return self._rc

    def kill(self):
        self.killed = True


def test_build_server_cmd_localhost():
    import sys

    cmd = aria_window.build_server_cmd(8001)
    assert cmd[:5] == ["arch", "-arm64", sys.executable, "-m", "uvicorn"]
    assert "main:app" in cmd
    assert "--port" in cmd and "8001" in cmd
    assert "127.0.0.1" in cmd
    assert "0.0.0.0" not in cmd  # never expose (agent can run shell)


def test_sidecar_env_sets_serve_ui_and_drops_legacy(monkeypatch):
    monkeypatch.delenv("ARIA_WINDOW_TEST", raising=False)
    monkeypatch.setenv("ARIA_SERVE_FRONTEND", "1")
    monkeypatch.delenv("ARIA_SERVE_UI", raising=False)
    env = aria_window.sidecar_env()
    assert env["ARIA_SERVE_UI"] == "1"
    assert "ARIA_SERVE_FRONTEND" not in env


def test_sidecar_env_disables_model_warmup_in_headless(monkeypatch):
    monkeypatch.setenv("ARIA_WINDOW_TEST", "1")
    env = aria_window.sidecar_env()
    assert env["ARIA_WARM_EMBED"] == "0"


def test_start_sidecar_passes_serve_ui_env(monkeypatch, tmp_path):
    monkeypatch.setattr(aria_window, "APP_LOG", tmp_path / "aria-app.log")
    captured: dict = {}

    class _Popen:
        def __init__(self, cmd, **kwargs):
            captured["cmd"] = cmd
            captured["env"] = kwargs["env"]
            captured["cwd"] = kwargs["cwd"]

    monkeypatch.setattr(aria_window.subprocess, "Popen", _Popen)
    aria_window.start_sidecar(8001)

    assert captured["env"]["ARIA_SERVE_UI"] == "1"
    assert captured["cwd"] == str(aria_window.BACKEND_DIR)
    assert captured["cmd"] == aria_window.build_server_cmd(8001)


def test_stop_sidecar_terminates():
    proc = _FakeProc()
    aria_window.stop_sidecar(proc)
    assert proc.terminated is True


def test_watchdog_notifies_window_on_exit(monkeypatch):
    monkeypatch.setattr(aria_window.time, "sleep", lambda _s: None)
    seen = {}

    class _Win:
        def load_html(self, html):
            seen["html"] = html

    aria_window.watch_sidecar(_FakeProc(rc=3), _Win())
    assert "Server stopped" in seen["html"]
    assert "aria-server.log" in seen["html"]


# ── Headless mode (never opens a window) ────────────────────────────────────


@pytest.fixture
def no_window(monkeypatch):
    def _boom(*args, **kwargs):
        raise AssertionError("headless mode must not open a GUI window")

    monkeypatch.setattr(aria_window, "show_window", _boom)
    monkeypatch.setattr(aria_window, "show_error", _boom)


def _headless_fakes(monkeypatch, *, healthy=True, start_own=True):
    proc = _FakeProc(rc=0)
    stopped: list = []
    started: list = []

    def _start(port):
        started.append(port)
        return proc

    monkeypatch.setenv("ARIA_WINDOW_TEST", "1")
    monkeypatch.setattr(aria_window, "ensure_frontend", lambda *a, **k: (True, "built"))
    monkeypatch.setattr(aria_window, "select_target", lambda: (18091, start_own))
    monkeypatch.setattr(aria_window, "start_sidecar", _start)
    monkeypatch.setattr(aria_window, "wait_for_health", lambda *a, **k: healthy)
    monkeypatch.setattr(aria_window, "stop_sidecar", lambda p: stopped.append(p))
    return proc, started, stopped


def test_headless_main_starts_sidecar_and_exits(monkeypatch, capsys, no_window):
    proc, started, stopped = _headless_fakes(monkeypatch)
    assert aria_window.main() == 0
    assert started == [18091]
    assert stopped == [proc]
    out = capsys.readouterr().out
    assert "window-test: port=18091 own=True healthy" in out


def test_headless_main_unhealthy_returns_one(monkeypatch, capsys, no_window):
    proc, started, stopped = _headless_fakes(monkeypatch, healthy=False)
    assert aria_window.main() == 1
    assert started == [18091]
    assert stopped == [proc]
    assert "UNHEALTHY" in capsys.readouterr().out


def test_headless_main_reuses_existing_server(monkeypatch, capsys, no_window):
    _proc, started, stopped = _headless_fakes(monkeypatch, start_own=False)
    assert aria_window.main() == 0
    assert started == []
    assert stopped == []
    assert "own=False healthy" in capsys.readouterr().out


def test_headless_main_does_not_block_on_missing_frontend(
    monkeypatch, capsys, no_window
):
    _proc, started, stopped = _headless_fakes(monkeypatch)
    monkeypatch.setattr(
        aria_window,
        "ensure_frontend",
        lambda *a, **k: (False, "cd frontend &amp;&amp; npm run build"),
    )
    assert aria_window.main() == 0
    assert started == [18091]
    assert len(stopped) == 1
    assert "frontend/dist missing" in capsys.readouterr().err


def test_show_error_headless_prints_instead_of_opening_window(monkeypatch, capsys):
    monkeypatch.setenv("ARIA_WINDOW_TEST", "1")
    monkeypatch.setattr(
        aria_window,
        "show_window",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("no GUI")),
    )
    aria_window.show_error("UI not built", "Run <code>npm run build</code>")
    assert "UI not built" in capsys.readouterr().err


def test_log_rotates_at_threshold(monkeypatch, tmp_path):
    app_log = tmp_path / "aria-app.log"
    app_log.write_text("x" * 40, encoding="utf-8")
    monkeypatch.setattr(aria_window, "APP_LOG", app_log)
    monkeypatch.setattr(aria_window, "APP_LOG_MAX_BYTES", 10)

    aria_window.log("hello")

    rotated = tmp_path / "aria-app.log.1"
    assert rotated.read_text(encoding="utf-8") == "x" * 40
    assert app_log.read_text(encoding="utf-8").endswith("[app] hello\n")
    assert app_log.stat().st_size < 40


def test_desktop_report_is_json_safe_and_secret_free(monkeypatch, tmp_path):
    bundle = tmp_path / "Study Buddy.app"
    (bundle / "Contents").mkdir(parents=True)
    with open(bundle / "Contents" / "Info.plist", "wb") as fh:
        import plistlib

        plistlib.dump(
            {
                "CFBundleIdentifier": "com.studybuddy.app",
                "CFBundleShortVersionString": "2.5",
            },
            fh,
        )
    app_log = tmp_path / "aria-app.log"
    app_log.write_text("log", encoding="utf-8")
    monkeypatch.setattr(aria_window, "APP_LOG", app_log)
    monkeypatch.setattr(aria_window, "BUNDLE_DIR", bundle)
    monkeypatch.setattr(aria_window, "ROOT", tmp_path)
    monkeypatch.setattr(aria_window, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(aria_window, "ensure_frontend", lambda *a, **k: (True, ""))
    monkeypatch.setattr(
        aria_window, "installed_models", lambda timeout=10: ["qwen3.5:4b"]
    )
    monkeypatch.setattr(
        aria_window, "configured_models", lambda *a, **k: ["qwen3.5:4b"]
    )

    report = aria_window.desktop_report()

    assert report["ok"] is True
    assert report["bundle"]["bundle_id"] == "com.studybuddy.app"
    assert report["frontend"]["built"] is True
    assert report["ollama"]["reachable"] is True
    assert report["logs"]["app"]["exists"] is True
    encoded = json.dumps(report).lower()
    assert "token" not in encoded
    assert "password" not in encoded


def test_main_report_mode_prints_json_without_gui(monkeypatch, capsys, no_window):
    monkeypatch.setenv("ARIA_WINDOW_REPORT", "1")
    monkeypatch.setattr(
        aria_window, "desktop_report", lambda: {"ok": True, "warnings": []}
    )

    assert aria_window.main() == 0

    assert json.loads(capsys.readouterr().out) == {"ok": True, "warnings": []}
