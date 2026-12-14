"""ARIA native window — a real Mac app, no Terminal.

Double-click Study Buddy.app → this runs: it checks Ollama and the built web
UI, starts the single-server FastAPI (API + UI on 127.0.0.1) as a sidecar
process, waits for /api/health, then opens a native WKWebView window. Closing
the window stops the sidecar.

First-run and setup problems are shown INSIDE the window — you never need a
terminal. Headless check (no window popup): ARIA_WINDOW_TEST=1.
"""

from __future__ import annotations

import html as _html
import json
import os
import platform
import plistlib
import re
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

PORT = int(os.environ.get("ARIA_PORT", os.environ.get("ARIA_BACKEND_PORT", "8000")))
BASE = f"http://127.0.0.1:{PORT}"


def _normalize_ollama_url(raw: str) -> str:
    url = (raw or "").strip().rstrip("/")
    for suffix in ("/api/generate", "/api/chat", "/api/tags"):
        url = url.removesuffix(suffix)
    return url.rstrip("/") or "http://127.0.0.1:11434"


OLLAMA_URL = _normalize_ollama_url(
    os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
)

# Field order matches models/database.py DEFAULT_CONFIG. Model checks are a
# startup WARNING only — a missing model must never block the window (the UI
# can still open and explain what to pull).
MODEL_SLOTS = (
    ("model", "qwen3.5:4b"),
    ("hard_model", "qwen3.5:9b"),
    ("embedding_model", "qwen3-embedding:0.6b"),
)
DEFAULT_MODELS = tuple(default for _key, default in MODEL_SLOTS)
# Kept for callers/tests that referenced the old constant.
REQUIRED_MODELS = DEFAULT_MODELS

# Finder-launched apps have no console: mirror every phase to a log file so a
# stuck/error window is diagnosable without a terminal.
DATA_DIR = Path(os.environ.get("ARIA_DATA_DIR", Path.home() / ".aria_data"))
CONFIG_FILE = DATA_DIR / "config.json"
APP_LOG = DATA_DIR / "aria-app.log"
APP_LOG_MAX_BYTES = 2_000_000
BUNDLE_DIR = ROOT / "Study Buddy.app"


def log(msg: str) -> None:
    line = f"{time.strftime('%H:%M:%S')} [app] {msg}"
    try:
        APP_LOG.parent.mkdir(parents=True, exist_ok=True)
        if APP_LOG.exists() and APP_LOG.stat().st_size >= APP_LOG_MAX_BYTES:
            # Keep one previous file: enough to diagnose a crash without an
            # unbounded launcher log on a machine that runs ARIA every day.
            rotated = APP_LOG.with_name(APP_LOG.name + ".1")
            rotated.unlink(missing_ok=True)
            APP_LOG.replace(rotated)
        with open(APP_LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def is_headless() -> bool:
    """ARIA_WINDOW_TEST=1 runs the full startup path without opening a window."""
    return os.environ.get("ARIA_WINDOW_TEST") == "1"


# GUI-launched apps (double-click) get a minimal PATH without /usr/local/bin
# or /opt/homebrew/bin — where ollama/npm live. Extend it for child processes.
_EXTRA_BIN_DIRS = ("/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin")


def find_bin(name: str) -> str | None:
    """Locate a binary beyond the GUI PATH (shutil.which + known Mac dirs)."""
    import shutil

    found = shutil.which(name)
    if found:
        return found
    for d in _EXTRA_BIN_DIRS:
        cand = Path(d) / name
        try:
            if cand.is_file() and os.access(cand, os.X_OK):
                return str(cand)
        except Exception:
            continue
    return None


def configured_models(config_file: Path | str | None = None) -> list[str]:
    """Models configured in ~/.aria_data/config.json, with safe defaults.

    A missing, corrupt or partial config is never fatal — each blank/invalid
    field falls back to its default. Admin → Models writes these keys; the
    shell must check exactly what the backend will use, not a stale list.
    """
    path = Path(config_file) if config_file is not None else CONFIG_FILE
    data: dict = {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, dict):
            data = payload
    except Exception:
        pass

    models: list[str] = []
    for key, default in MODEL_SLOTS:
        raw = data.get(key)
        name = raw.strip() if isinstance(raw, str) and raw.strip() else default
        if name not in models:
            models.append(name)
    return models


def installed_models(timeout: float = 10) -> list[str] | None:
    """Names reported by Ollama's /api/tags, or None when it is unreachable."""
    try:
        with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=timeout) as r:
            data = json.load(r)
    except Exception:
        return None
    models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(models, list):
        return None
    return [
        str(m.get("name", "")).strip()
        for m in models
        if isinstance(m, dict) and m.get("name")
    ]


def model_present(required: str, installed: list[str]) -> bool:
    """Match a configured name against Ollama tags (registry adds :latest)."""
    req = required.lower()
    req_base, _, req_tag = req.partition(":")
    for raw in installed:
        name = str(raw).lower()
        if name == req:
            return True
        base, _, tag = name.partition(":")
        if base == req_base and tag in ("latest", req_tag):
            return True
    return False


def missing_models(required: list[str], installed: list[str]) -> list[str]:
    return [m for m in required if not model_present(m, installed)]


def check_models(required: list[str] | None = None) -> list[str]:
    """Configured models that Ollama has not installed.

    Queried over HTTP (/api/tags), not the `ollama` CLI — GUI-launched apps
    don't inherit the shell PATH. Missing models are a warning, not a gate.
    """
    wanted = list(required) if required is not None else configured_models()
    present = installed_models()
    if present is None:
        return wanted
    return missing_models(wanted, present)


def check_ollama() -> tuple[bool, str]:
    """Is Ollama installed and serving? Pure stdlib, no window needed."""
    try:
        with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=5) as r:
            if r.status == 200:
                return True, "Ollama running"
    except Exception:
        pass
    # Try to start a local Ollama (installed but not running).
    ollama_bin = find_bin("ollama")
    if ollama_bin is None:
        return False, "missing"
    try:
        subprocess.Popen(
            [ollama_bin, "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        for _ in range(12):
            time.sleep(1)
            try:
                with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=5) as r:
                    if r.status == 200:
                        return True, "Ollama started"
            except Exception:
                continue
    except FileNotFoundError:
        return False, "missing"
    except Exception:
        pass
    return False, "unreachable"


def ensure_frontend(dist_dir: Path | str | None = None) -> tuple[bool, str]:
    """Is the production UI built? Never builds automatically.

    A silent 10-minute `npm run build` behind an empty window looked like a
    hang, so this is a plain check. The error window tells the user the exact
    command; `ARIA_SERVE_UI=1` makes the backend serve this same dist/.
    """
    dist = Path(dist_dir) if dist_dir is not None else ROOT / "frontend" / "dist"
    if (dist / "index.html").is_file():
        return True, "built"
    root = _html.escape(str(ROOT))
    return False, (
        "ARIA's web UI hasn't been built yet.<br><br>"
        f"From <code>{root}</code> run:<br>"
        "<code>cd frontend &amp;&amp; npm run build</code><br><br>"
        "First time only: run <code>npm install</code> in <code>frontend/</code> "
        "before building. Then reopen ARIA."
    )


def _http_ok(url: str, timeout: float) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return 200 <= int(getattr(r, "status", 0)) < 300
    except Exception:
        return False


def server_already_running(port: int = PORT, timeout: float = 3) -> bool:
    """Single-instance reuse: if ARIA is already serving (e.g. ./start.sh or a
    previous app launch), point the new window at it instead of binding twice."""
    return _http_ok(f"http://127.0.0.1:{port}/api/health", timeout=timeout)


def serves_ui(port: int = PORT, timeout: float = 5) -> bool:
    """Does this port serve the ARIA web UI (HTML at /)? A stale server from
    before single-server mode answers /api/health but 404s the UI — the
    window must not point at it."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=timeout) as r:
            return r.status == 200 and "text/html" in r.headers.get("Content-Type", "")
    except Exception:
        return False


def first_free_port(start: int, tries: int = 10) -> int | None:
    import socket

    for p in range(start, start + tries):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    return None


def select_target() -> tuple[int, bool]:
    """Pick (port, start_own). Reuse a server only if it serves the UI;
    a stale API-only server keeps its port — we take the next free one."""
    if server_already_running(PORT) and serves_ui(PORT):
        return PORT, False
    if not server_already_running(PORT):
        return PORT, True
    nxt = first_free_port(PORT + 1)
    if nxt is not None:
        return nxt, True
    return PORT, False


def server_log_file() -> Path:
    return APP_LOG.parent / "aria-server.log"


def _file_state(path: Path) -> dict:
    try:
        return {
            "path": str(path),
            "exists": path.exists(),
            "bytes": path.stat().st_size if path.exists() else 0,
        }
    except Exception as exc:
        return {"path": str(path), "exists": False, "error": str(exc)}


def _bundle_info(bundle: Path | None = None) -> dict:
    path = Path(bundle) if bundle is not None else BUNDLE_DIR
    result = {
        "path": str(path),
        "present": path.is_dir(),
        "bundle_id": None,
        "version": None,
        "signed": False,
        "signature_error": None,
    }
    plist_path = path / "Contents" / "Info.plist"
    if plist_path.is_file():
        try:
            with open(plist_path, "rb") as fh:
                plist = plistlib.load(fh)
            result["bundle_id"] = plist.get("CFBundleIdentifier")
            result["version"] = plist.get("CFBundleShortVersionString")
        except Exception as exc:
            result["plist_error"] = str(exc)
    if result["present"]:
        try:
            check = subprocess.run(
                ["codesign", "--verify", "--deep", "--strict", str(path)],
                capture_output=True,
                check=False,
                text=True,
                timeout=10,
            )
            result["signed"] = check.returncode == 0
            if check.returncode != 0:
                detail = (check.stderr or check.stdout or "not signed").strip()
                result["signature_error"] = detail[:300]
        except Exception as exc:
            result["signature_error"] = str(exc)[:300]
    return result


def desktop_report() -> dict:
    """Machine-readable, secret-free desktop diagnostics.

    Used by ``ARIA_WINDOW_REPORT=1`` in CI or a support session where opening
    a GUI would be unhelpful. It never starts Ollama and never prints tokens.
    """
    frontend_built, _frontend_message = ensure_frontend()
    configured = configured_models()
    installed = installed_models(timeout=2)
    bundle = _bundle_info()
    missing = missing_models(configured, installed) if installed is not None else []
    warnings: list[str] = []
    if not frontend_built:
        warnings.append("frontend/dist/index.html is missing")
    if not bundle["present"]:
        warnings.append("Study Buddy.app bundle is missing")
    if installed is None:
        warnings.append("Ollama is unreachable")
    if missing:
        warnings.append("Missing configured models: " + ", ".join(missing))
    if not bundle["signed"] and bundle["present"]:
        warnings.append("Study Buddy.app is not code-signed")
    return {
        "ok": bool(frontend_built and bundle["present"]),
        "warnings": warnings,
        "root": str(ROOT),
        "architecture": platform.machine(),
        "macos": platform.mac_ver()[0],
        "python": sys.executable,
        "target_port": PORT,
        "data_dir": str(DATA_DIR),
        "frontend": {
            "built": bool(frontend_built),
            "index": str(ROOT / "frontend" / "dist" / "index.html"),
        },
        "bundle": bundle,
        "ollama": {
            "url": OLLAMA_URL,
            "reachable": installed is not None,
            "configured_models": configured,
            "missing_models": missing,
        },
        "logs": {
            "app": _file_state(APP_LOG),
            "server": _file_state(server_log_file()),
        },
    }


def run_report() -> int:
    report = desktop_report()
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["ok"] else 1


def build_server_cmd(port: int) -> list[str]:
    """Sidecar argv: same venv interpreter, backend cwd (set at spawn).

    `arch -arm64` is deliberate, not paranoia: the framework Python is a
    universal2 binary and the venv's compiled wheels are arm64-only. If this
    app ever runs translated (Rosetta "Open using …" checkbox), children
    inherit x86_64 and die with an arch ImportError (proven 2026-09-20).
    The prefix forces native; on an already-native parent it's a no-op."""
    return [
        "arch",
        "-arm64",
        sys.executable,
        "-m",
        "uvicorn",
        "main:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--log-level",
        "warning",
    ]


def sidecar_env() -> dict[str, str]:
    """Environment for the sidecar: same-origin UI, no model warmup in tests."""
    env = dict(os.environ)
    env["ARIA_SERVE_UI"] = "1"
    env.pop("ARIA_SERVE_FRONTEND", None)  # retired flag
    if is_headless():
        # The headless smoke must never load a model / call Ollama inference.
        env["ARIA_WARM_EMBED"] = "0"
    return env


def start_sidecar(port: int = PORT):
    """Run the server as a child PROCESS (not a thread).

    Why: a thread server died silently after ~10 healthy minutes with zero
    traceback and no crash report — in-process uvicorn shares the Cocoa
    runloop's fate. A sidecar isolates crashes, leaves stderr on disk, and
    can be restarted. Returns the Popen handle.
    """
    log(f"sidecar starting on {port} (log: {server_log_file()})")
    with open(server_log_file(), "a", encoding="utf-8") as logf:
        return subprocess.Popen(
            build_server_cmd(port),
            cwd=str(BACKEND_DIR),
            env=sidecar_env(),
            stdout=logf,
            stderr=subprocess.STDOUT,
        )


def stop_sidecar(proc) -> None:
    try:
        proc.terminate()
        proc.wait(timeout=8)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    log(f"sidecar stopped (rc={proc.poll()})")


def watch_sidecar(proc, window) -> None:
    """Daemon watchdog: if the server exits while the window lives, say so
    IN the window (with log paths) instead of leaving a dead page."""
    import time as _t

    while True:
        _t.sleep(5)
        if proc.poll() is not None:
            log(f"sidecar exited rc={proc.poll()} — notifying window")
            try:
                window.load_html(
                    error_html(
                        "Server stopped",
                        "ARIA's server exited unexpectedly.<br>"
                        f"Details: <code>{server_log_file()}</code><br>"
                        f"and <code>{APP_LOG}</code><br><br>"
                        "Reopen the app to restart it.",
                    )
                )
            except Exception:
                pass
            return


def wait_for_health(port: int = PORT, timeout: float = 60) -> bool:
    # Cold start measured ~14 s on a quiet M4; a busy machine (stale server +
    # Ollama + browser) needs headroom — 20 s was too tight (error page bug).
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _http_ok(f"http://127.0.0.1:{port}/api/health", timeout=3):
            return True
        time.sleep(0.5)
    return False


def error_html(title: str, body: str) -> str:
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<title>ARIA — {title}</title>
<style>body{{background:#131314;color:#e8e8e8;font-family:-apple-system,Helvetica,sans-serif;
display:flex;align-items:center;justify-content:center;height:100vh;margin:0}}
.card{{max-width:520px;padding:32px;border:1px solid #2a2a40;border-radius:16px;background:#1a1a2e}}
h1{{color:#7c6af7;font-size:22px}}code{{background:#0f0f0f;padding:2px 8px;border-radius:6px}}</style>
</head><body><div class="card"><h1>ARIA — {title}</h1><p>{body}</p></div></body></html>"""


def show_error(title: str, body: str) -> None:
    """Show a setup error in the native window, or on stderr when headless."""
    if is_headless():
        plain = _html.unescape(re.sub(r"<[^>]+>", " ", body))
        plain = " ".join(plain.split())
        log(f"error: {title}: {plain}")
        print(f"error: {title}: {plain}", file=sys.stderr)
        return
    show_window(html=error_html(title, body))


def show_window(url: str = BASE, html: str | None = None, on_close=None) -> None:
    import webview

    kwargs = {
        "title": "ARIA — AI Study Assistant",
        "width": 1300,
        "height": 880,
        "min_size": (940, 640),
        "background_color": "#131314",
    }
    if html is not None:
        window = webview.create_window(html=html, **kwargs)
    else:
        window = webview.create_window(url=url, **kwargs)
    if on_close is not None:
        window.events.closed += on_close
    webview.start()
    return window


def run_headless() -> int:
    """Start/reuse the sidecar, wait for health, stop it — no GUI, no model call."""
    ok, msg = ensure_frontend()
    if not ok:
        log("frontend not built (headless): " + re.sub(r"<[^>]+>", " ", msg))
        print(
            "warning: frontend/dist missing — run `cd frontend && npm run build` "
            "before launching the desktop app",
            file=sys.stderr,
        )
    port, start_own = select_target()
    log(f"window-test: port={port} own={start_own}")
    proc = start_sidecar(port) if start_own else None
    try:
        healthy = wait_for_health(port)
    finally:
        if proc is not None:
            stop_sidecar(proc)
    print(
        f"window-test: port={port} own={start_own}",
        "healthy" if healthy else "UNHEALTHY",
    )
    return 0 if healthy else 1


def main() -> int:
    log("launch")
    if os.environ.get("ARIA_WINDOW_REPORT") == "1":
        return run_report()
    if is_headless():
        return run_headless()

    ok, msg = check_ollama()
    log(f"ollama ok={ok} ({msg})")
    if not ok:
        show_error(
            "Ollama needed",
            "ARIA's AI engine isn't installed yet.<br><br>"
            "1. Install it from <b>https://ollama.com</b> (one time).<br>"
            f"2. Reopen ARIA. <span style='color:#888'>({msg})</span>",
        )
        return 1

    missing = check_models()
    log(f"models missing={missing}")
    if missing:
        # Warning only: the backend and UI still start. Admin → Models and
        # `ollama pull <model>` can fix this without blocking the window.
        warning = (
            "Missing Ollama model(s): "
            + ", ".join(missing)
            + ". Run `ollama pull <model>` or choose installed models in "
            "Admin → Models."
        )
        log(f"warning: {warning}")
        print(f"warning: {warning}", file=sys.stderr)

    ok, msg = ensure_frontend()
    log(f"frontend ok={ok} ({msg})")
    if not ok:
        show_error("UI not built", msg)
        return 1

    port, start_own = select_target()
    url = f"http://127.0.0.1:{port}"
    log(f"target port={port} own={start_own}")
    if not start_own:
        if serves_ui(port):
            # Single instance: reuse the running server (./start.sh or another
            # window). Closing this window leaves the foreign server alone.
            log("reusing running server")
            show_window(url=url)
            return 0
        show_error(
            "Ports busy",
            "Every port near 8000 is taken by something that isn't ARIA. "
            "Quit the other app and reopen ARIA.",
        )
        return 1

    t0 = time.time()
    proc = start_sidecar(port)
    if not wait_for_health(port):
        rc = proc.poll()
        log(
            f"sidecar on {port} silent after {time.time() - t0:.0f}s "
            f"(rc={rc}) — see {server_log_file()} and {APP_LOG}"
        )
        show_error(
            "Backend didn't start",
            "The ARIA server didn't answer in 60 s"
            + (f" (exited, code {rc})" if rc is not None else "")
            + ".<br>"
            f"Details: <code>{server_log_file()}</code>",
        )
        stop_sidecar(proc)
        return 1
    log(f"server healthy on {port} after {time.time() - t0:.1f}s")

    import webview as _wv

    holder: dict = {}

    def _on_close() -> None:
        stop_sidecar(proc)

    def _watch() -> None:
        watch_sidecar(proc, holder["window"])

    window = _wv.create_window(
        title="ARIA — AI Study Assistant",
        url=url,
        width=1300,
        height=880,
        min_size=(940, 640),
        background_color="#131314",
    )
    window.events.closed += _on_close
    holder["window"] = window
    threading.Thread(target=_watch, daemon=True, name="aria-watchdog").start()
    _wv.start()
    # Window closed: make extra sure the sidecar is gone.
    stop_sidecar(proc)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
