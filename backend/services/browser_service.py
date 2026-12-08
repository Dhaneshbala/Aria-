"""Real-browser research with human-in-the-loop verification.

ARIA drives a dedicated, visibly open Chrome window over the DevTools
Protocol (CDP). Why a real browser instead of HTTP scraping:

  * Google's results page is JavaScript-only — an HTTP client sees an app
    shell with zero results.
  * On school/corporate networks Bing and DuckDuckGo often serve poisoned
    or empty pages to non-browser clients.
  * CAPTCHAs and logins need a human. A screenshot in the chat lets the
    student solve the check in the visible window; ARIA then continues with
    the same authenticated session.

The Chrome profile lives in ``~/.aria_data/browser_profile``, so a login the
student completes once survives restarts. Passwords never pass through ARIA —
the student types them directly into Chrome.

Everything here is synchronous (the orchestrator calls it via
``asyncio.to_thread``). Failures degrade to ``{"status": "unavailable"}`` so
chat still works on machines without Chrome.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import quote_plus, urlparse

import httpx

from models.database import DATA_DIR
from services.research_service import (
    ResearchService,
    _acronyms,
    _decode_bing_url,
    _query_variants,
    _relevance_score,
)

logger = logging.getLogger(__name__)

_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
_PORT = int(os.environ.get("ARIA_BROWSER_PORT", "9222"))
_PROFILE = Path(DATA_DIR) / "browser_profile"
_PENDING_TTL = 15 * 60  # seconds a verification request stays resumable

# A verification page stays open until the student acts. Both captcha and
# login pages are "human needed" — the difference only changes the wording.
_CAPTCHA_TERMS = (
    "unusual traffic",
    "verify you are human",
    "verify you're human",
    "i'm not a robot",
    "are you a robot",
    "captcha",
    "security check",
    "checking your browser",
    "cf-challenge",
    "access denied",
)
_LOGIN_TERMS = ("sign in", "log in", "login", "sign-in")

# Bing organic results. The href is a /ck/a redirect; decoded in Python.
_BING_JS = """
(() => {
  const out = [];
  document.querySelectorAll('li.b_algo').forEach(li => {
    const a = li.querySelector('h2 a');
    if (!a) return;
    const title = (a.innerText || '').trim().replace(/\\s+/g, ' ');
    const block = (li.innerText || '').trim().replace(/\\s+/g, ' ');
    if (title.length < 8) return;
    out.push({title: title.slice(0, 200), url: a.href || '', snippet: block.slice(0, 320)});
  });
  return JSON.stringify(out.slice(0, 10));
})()
"""

_GOOGLE_JS = """
(() => {
  const out = [];
  const seen = new Set();
  document.querySelectorAll('a h3').forEach(h => {
    const a = h.closest('a');
    if (!a || !a.href || seen.has(a.href)) return;
    seen.add(a.href);
    const box = h.closest('div[data-hveid]') || h.parentElement?.parentElement;
    const block = box ? (box.innerText || '').replace(/\\s+/g, ' ').trim() : '';
    out.push({title: h.innerText.trim().slice(0, 200), url: a.href, snippet: block.slice(0, 320)});
  });
  return JSON.stringify(out.slice(0, 10));
})()
"""


class BrowserUnavailable(RuntimeError):
    pass


class _CDP:
    """Tiny synchronous CDP client (websocket-client, already a dependency)."""

    def __init__(self, ws_url: str):
        import websocket  # websocket-client

        self.ws = websocket.create_connection(ws_url, timeout=25)
        self._id = 0

    def call(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        self.ws.send(
            json.dumps({"id": self._id, "method": method, "params": params or {}})
        )
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") != self._id:
                continue  # event frame
            if "error" in msg:
                raise RuntimeError(msg["error"].get("message", "CDP error"))
            return msg.get("result", {})

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:
            pass


def _port_alive() -> bool:
    try:
        r = httpx.get(f"http://127.0.0.1:{_PORT}/json/version", timeout=1.5)
        return r.status_code == 200
    except Exception:
        return False


def _chrome_running_with_profile() -> bool:
    try:
        out = subprocess.run(
            ["pgrep", "-f", str(_PROFILE)],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        ).stdout
        return bool(out.strip())
    except Exception:
        return False


class BrowserService:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cdp: _CDP | None = None
        self._target_id: str | None = None
        self._pending: dict[str, dict] = {}
        self._research = ResearchService()

    # ── Lifecycle ──────────────────────────────────────────────────────────

    def available(self) -> bool:
        return os.path.exists(_CHROME)

    def _ensure_browser(self) -> None:
        if _port_alive():
            return
        if not self.available():
            raise BrowserUnavailable(
                "Google Chrome isn't installed, so the real-browser search isn't available."
            )
        _PROFILE.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(
            [
                _CHROME,
                f"--remote-debugging-port={_PORT}",
                f"--user-data-dir={_PROFILE}",
                "--no-first-run",
                "--no-default-browser-check",
                "--window-size=1280,900",
                "about:blank",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        for _ in range(50):
            if _port_alive():
                return
            time.sleep(0.25)
        if _chrome_running_with_profile():
            raise BrowserUnavailable(
                "The ARIA browser is already open without its control port. "
                "Close that Chrome window and ask again."
            )
        raise BrowserUnavailable(
            "Chrome didn't start its control port — try again in a moment."
        )

    def _page_target(self) -> dict:
        targets = httpx.get(f"http://127.0.0.1:{_PORT}/json", timeout=4).json()
        pages = [t for t in targets if t.get("type") == "page"]
        if self._target_id:
            for t in pages:
                if t.get("id") == self._target_id:
                    return t
        if not pages:
            ver = httpx.get(f"http://127.0.0.1:{_PORT}/json/version", timeout=4).json()
            bws = _CDP(ver["webSocketDebuggerUrl"])
            try:
                created = bws.call("Target.createTarget", {"url": "about:blank"})
            finally:
                bws.close()
            self._target_id = created.get("targetId")
            time.sleep(0.6)
            targets = httpx.get(f"http://127.0.0.1:{_PORT}/json", timeout=4).json()
            pages = [t for t in targets if t.get("type") == "page"]
            for t in pages:
                if t.get("id") == self._target_id:
                    return t
        if not pages:
            raise BrowserUnavailable("Chrome has no usable tab.")
        self._target_id = pages[0]["id"]
        return pages[0]

    def _attach(self) -> _CDP:
        target = self._page_target()
        ws_url = target.get("webSocketDebuggerUrl")
        if not ws_url:
            raise BrowserUnavailable("Chrome tab isn't debuggable.")
        if self._cdp is None:
            self._cdp = _CDP(ws_url)
            self._cdp.call("Page.enable")
            self._cdp.call("Runtime.enable")
        return self._cdp

    def _reset_connection(self) -> None:
        if self._cdp is not None:
            self._cdp.close()
        self._cdp = None
        self._target_id = None

    # ── Page primitives ────────────────────────────────────────────────────

    def _eval(self, expression: str):
        cdp = self._attach()
        try:
            result = cdp.call(
                "Runtime.evaluate",
                {
                    "expression": expression,
                    "returnByValue": True,
                    "awaitPromise": True,
                },
            )
        except Exception:
            self._reset_connection()
            cdp = self._attach()
            result = cdp.call(
                "Runtime.evaluate",
                {
                    "expression": expression,
                    "returnByValue": True,
                    "awaitPromise": True,
                },
            )
        if result.get("exceptionDetails"):
            return None
        return result.get("result", {}).get("value")

    def _state(self) -> dict:
        raw = self._eval(
            """JSON.stringify({
              url: location.href,
              title: document.title || '',
              text: (document.body ? document.body.innerText : '').slice(0, 6000),
              ready: document.readyState
            })"""
        )
        try:
            data = json.loads(raw) if raw else {}
        except Exception:
            data = {}
        return {
            "url": data.get("url", ""),
            "title": data.get("title", ""),
            "text": data.get("text", ""),
            "ready": data.get("ready", ""),
        }

    def _navigate(
        self, url: str, selector: str | None = None, timeout: float = 15.0
    ) -> dict:
        cdp = self._attach()
        cdp.call("Page.navigate", {"url": url})
        deadline = time.monotonic() + timeout
        state = {}
        while time.monotonic() < deadline:
            time.sleep(0.4)
            state = self._state()
            if state.get("ready") == "complete":
                break
        # JS-rendered SERPs populate after `load`; wait for the result nodes.
        if selector:
            sel_deadline = time.monotonic() + 8.0
            while time.monotonic() < sel_deadline:
                if self._eval(f"!!document.querySelector({json.dumps(selector)})"):
                    break
                time.sleep(0.35)
        # Give late snippets a beat without letting a broken page stall us.
        time.sleep(0.5)
        return self._state()

    def _screenshot(self) -> str:
        try:
            res = self._attach().call(
                "Page.captureScreenshot",
                {"format": "png", "captureBeyondViewport": False},
            )
            png = base64.b64decode(res.get("data", ""))
            try:
                from PIL import Image

                img = Image.open(io.BytesIO(png))
                img.thumbnail((1100, 1400))
                buf = io.BytesIO()
                img.convert("RGB").save(buf, "JPEG", quality=82)
                return (
                    "data:image/jpeg;base64,"
                    + base64.b64encode(buf.getvalue()).decode()
                )
            except Exception:
                return "data:image/png;base64," + base64.b64encode(png).decode()
        except Exception as e:
            logger.debug("Browser screenshot failed: %s", e)
            return ""

    def focus(self) -> None:
        """Bring the ARIA browser to the front so the student can act."""
        try:
            self._attach().call("Page.bringToFront")
        except Exception:
            pass
        try:
            subprocess.run(
                ["osascript", "-e", 'tell application "Google Chrome" to activate'],
                capture_output=True,
                timeout=5,
                check=False,
            )
        except Exception:
            pass

    # ── Verification detection ────────────────────────────────────────────

    def _verification(self, state: dict) -> str:
        """Return 'captcha', 'login' or '' for the current page."""
        url = (state.get("url") or "").lower()
        text = (state.get("text") or "").lower()
        if "/sorry/" in url or any(term in text for term in _CAPTCHA_TERMS):
            return "captcha"
        has_password = bool(
            self._eval("!!document.querySelector('input[type=password]')")
        )
        login_url = any(
            marker in url
            for marker in (
                "/login",
                "/signin",
                "/sign-in",
                "/auth",
                "accounts.google.com",
            )
        )
        if has_password or (login_url and any(term in text for term in _LOGIN_TERMS)):
            return "login"
        return ""

    def _blocked(
        self, conversation_id: str, kind: str, state: dict, query: str, url: str
    ) -> dict:
        self._pending[conversation_id] = {
            "kind": kind,
            "query": query,
            "url": state.get("url") or url,
            "title": state.get("title", ""),
            "created": time.time(),
        }
        self.focus()
        return {
            "status": "verification",
            "kind": kind,
            "url": state.get("url") or url,
            "title": state.get("title", ""),
            "screenshot": self._screenshot(),
        }

    # ── Search ────────────────────────────────────────────────────────────

    def _extract(self, js: str) -> list[dict]:
        raw = self._eval(js)
        try:
            data = json.loads(raw) if raw else []
        except Exception:
            return []
        out = []
        for r in data:
            url = _decode_bing_url(r.get("url", ""))
            if not url.startswith(("http://", "https://")) or "bing.com/ck/" in url:
                continue
            out.append(
                {
                    "title": (r.get("title") or "").strip()[:200],
                    "url": url,
                    "snippet": (r.get("snippet") or "").strip()[:320],
                }
            )
        return out

    @staticmethod
    def _merge(target: list[dict], incoming: list[dict]) -> None:
        seen = {(r.get("url") or "").rstrip("/").lower() for r in target}
        for r in incoming:
            key = (r.get("url") or "").rstrip("/").lower()
            if not key or key in seen:
                continue
            seen.add(key)
            target.append(r)

    def _rank(self, query: str, results: list[dict], max_results: int) -> list[dict]:
        scored = []
        for idx, r in enumerate(results):
            score = _relevance_score(query, r)
            if score <= 0:
                continue
            scored.append((score, idx, r))
        scored.sort(key=lambda item: (-item[0], item[1]))
        ranked = [r for _, _, r in scored][:max_results]
        # Read the top result pages over plain HTTP (fast, no extra tabs).
        # Wikipedia pages are mostly chrome when fetched raw; their snippets
        # are already good, and the HTTP pipeline handles encyclopaedic depth.
        for r in ranked[:2]:
            url = r.get("url", "")
            if r.get("content") or "wikipedia.org" in url or "news.google.com" in url:
                continue
            text = self._research._page_text(url)
            if text:
                r["content"] = text
        return ranked

    @staticmethod
    def _covered(query: str, results: list[dict]) -> bool:
        """Has the acronym the student asked about actually appeared yet?"""
        acrs = _acronyms(query)
        if not acrs:
            return True
        blob = " ".join(
            f"{r.get('title', '')} {r.get('snippet', '')}" for r in results
        ).lower()
        return all(a in blob for a in acrs)

    def search(
        self,
        query: str,
        conversation_id: str = "",
        max_results: int = 6,
        reuse_current: bool = False,
    ) -> dict:
        """Search the real web in Chrome and return ranked, readable results."""
        with self._lock:
            try:
                self._ensure_browser()
                variants = _query_variants(query) or [query]
                merged: list[dict] = []
                last_state: dict = {}

                if reuse_current:
                    state = self._state()
                    last_state = state
                    if "/sorry/" in state.get("url", "").lower():
                        kind = self._verification(state)
                        if kind:
                            return self._blocked(
                                conversation_id, kind, state, query, state["url"]
                            )
                    if "google.com/search" in state.get("url", ""):
                        self._merge(merged, self._extract(_GOOGLE_JS))
                    elif "bing.com/search" in state.get("url", ""):
                        self._merge(merged, self._extract(_BING_JS))
                    if not merged:
                        reuse_current = False

                if not reuse_current:
                    for variant in variants[:3]:
                        state = self._navigate(
                            "https://www.bing.com/search?"
                            + f"q={quote_plus(variant)}&setlang=en&cc=AU",
                            selector="li.b_algo, #b_results",
                        )
                        last_state = state
                        kind = self._verification(state)
                        if kind:
                            return self._blocked(
                                conversation_id,
                                kind,
                                state,
                                query,
                                f"https://www.bing.com/search?q={quote_plus(variant)}",
                            )
                        self._merge(merged, self._extract(_BING_JS))
                        if len(merged) >= max_results and self._covered(query, merged):
                            break

                ranked = self._rank(query, merged, max_results)
                if not ranked:
                    return {
                        "status": "empty",
                        "url": last_state.get("url", ""),
                        "title": last_state.get("title", ""),
                        "screenshot": self._screenshot(),
                    }
                return {
                    "status": "ok",
                    "results": ranked,
                    "url": last_state.get("url", ""),
                    "title": last_state.get("title", ""),
                }
            except BrowserUnavailable as e:
                return {"status": "unavailable", "message": str(e)}
            except Exception as e:
                logger.warning("Browser search failed: %s", e)
                self._reset_connection()
                return {"status": "error", "message": str(e)[:200]}

    # ── Open a page (and read it) ─────────────────────────────────────────

    def open_page(
        self,
        url: str,
        conversation_id: str = "",
        query: str = "",
        login_intent: bool = False,
    ) -> dict:
        with self._lock:
            try:
                self._ensure_browser()
                if not url.startswith(("http://", "https://")):
                    url = "https://" + url
                candidates = [url]
                parsed = urlparse(url)
                if login_intent and parsed.path in ("", "/"):
                    # "log in to github.com" should land on the form, not the
                    # marketing homepage. Try /login first, fall back to root.
                    candidates.insert(0, url.rstrip("/") + "/login")
                state: dict = {}
                kind = ""
                for candidate in candidates:
                    state = self._navigate(candidate)
                    kind = self._verification(state)
                    if kind:
                        break
                if kind:
                    return self._blocked(
                        conversation_id, kind, state, query or url, url
                    )
                return {
                    "status": "ok",
                    "url": state.get("url", url),
                    "title": state.get("title", ""),
                    "text": state.get("text", ""),
                }
            except BrowserUnavailable as e:
                return {"status": "unavailable", "message": str(e)}
            except Exception as e:
                logger.warning("Browser open failed: %s", e)
                self._reset_connection()
                return {"status": "error", "message": str(e)[:200]}

    # ── Pending verification / resume ─────────────────────────────────────

    def pending(self, conversation_id: str) -> dict | None:
        p = self._pending.get(conversation_id)
        if not p:
            return None
        if time.time() - p.get("created", 0) > _PENDING_TTL:
            self._pending.pop(conversation_id, None)
            return None
        return p

    def clear_pending(self, conversation_id: str) -> None:
        self._pending.pop(conversation_id, None)

    def resume_check(self, conversation_id: str) -> dict:
        """Re-check the page after the student says they finished verifying."""
        with self._lock:
            pending = self.pending(conversation_id)
            if not pending:
                return {"status": "none"}
            try:
                self._ensure_browser()
                state = self._state()
                kind = self._verification(state)
                if kind:
                    self.focus()
                    return {
                        "status": "verification",
                        "kind": kind,
                        "url": state.get("url", ""),
                        "title": state.get("title", ""),
                        "screenshot": self._screenshot(),
                    }
                return {
                    "status": "ok",
                    "url": state.get("url", ""),
                    "title": state.get("title", ""),
                    "text": state.get("text", ""),
                    "pending": pending,
                }
            except BrowserUnavailable as e:
                return {"status": "unavailable", "message": str(e)}
            except Exception as e:
                logger.warning("Browser resume check failed: %s", e)
                self._reset_connection()
                return {"status": "error", "message": str(e)[:200]}

    def close(self) -> None:
        with self._lock:
            self._reset_connection()
            self._pending.clear()


browser = BrowserService()
