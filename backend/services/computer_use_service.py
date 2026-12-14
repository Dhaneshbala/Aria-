"""ARIA's hands on macOS — permission-gated clicks, typing and app focus.

This is deliberately separate from ``computer_service`` (files, browser tabs,
shell). That layer is about *looking* and *opening*; this layer can move the
real pointer and type into whatever the allowlist permits.

Two independent gates, both checked for every action:
  1. Operator switch ``computer_use_enabled`` in config (default False).
  2. An active, expiring session grant for scope ``computer_use``
     (``POST /api/computer/grant``).

The operator switch says "this install may ever control apps". The session
grant says "this person, right now, for the next couple of hours". Neither
implies the other: a malicious page cannot grant itself a session, and a
session cannot turn the feature on after the operator switched it off.

Safety rails that apply even when both gates are open:
  * App allowlist ``computer_use_allow_apps`` (default [] = deny everything).
    Bundle IDs and localized names are resolved to bundle IDs; the frontmost
    app must be on that list before any pointer/keyboard event is created.
  * System apps (loginwindow / SecurityAgent) are never controllable, even if
    someone adds them to the allowlist. Terminal/iTerm need to be explicitly
    allowlisted and are called out as high risk.
  * Screen-bounds checks for every coordinate, a text-length cap, a sliding
    action-rate limit, and a ban on destructive system shortcuts.
  * Everything is appended to ``ARIA_DATA_DIR/computer_use_audit.jsonl`` with
    typed text redacted to a length and short preview. Audit failures log a
    warning but never break the action.
  * Optional PyObjC imports: if Quartz/AppKit/ApplicationServices are missing
    the service reports ``available: false`` instead of crashing the app.

The OS is still the final authority: macOS Accessibility (and Screen
Recording for screenshots) can refuse everything, and this module never calls
the prompt-triggering APIs itself.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

try:  # pragma: no cover - exercised by the missing-import test via monkeypatch
    import AppKit
except Exception:
    AppKit = None
try:  # pragma: no cover
    import ApplicationServices
except Exception:
    ApplicationServices = None
try:  # pragma: no cover
    import Quartz
except Exception:
    Quartz = None

from models import database
from services import computer_service

logger = logging.getLogger(__name__)

SCOPE = "computer_use"

# Caps and rate limits are intentionally small: a human directing ARIA does
# not need 50 clicks a second, and a runaway model must hit a wall quickly.
MAX_TEXT_LENGTH = 2_000
MAX_SCROLL = 100
RATE_LIMIT_ACTIONS = 20
RATE_LIMIT_WINDOW = 10.0
ACTION_TIMEOUT = 25
AUDIT_MAX_BYTES = 2_000_000
_AUDIT_PREVIEW = 24
_TYPE_CHUNK = 20  # CGEventKeyboardSetUnicodeString is happiest with short runs

_ACTION_TIMES: deque[float] = deque()
_AUDIT_LOCK = threading.Lock()

_NEVER_ALLOW_BUNDLES = {
    "com.apple.loginwindow",
    "com.apple.securityagent",
}
_HIGH_RISK_BUNDLES = {
    "com.apple.terminal",
    "com.googlecode.iterm2",
}

_MODIFIER_ALIASES = {
    "cmd": "cmd",
    "command": "cmd",
    "meta": "cmd",
    "ctrl": "ctrl",
    "control": "ctrl",
    "opt": "opt",
    "option": "opt",
    "alt": "opt",
    "shift": "shift",
    "fn": "fn",
}
_MODIFIER_FLAGS = {
    "cmd": "kCGEventFlagMaskCommand",
    "ctrl": "kCGEventFlagMaskControl",
    "opt": "kCGEventFlagMaskAlternate",
    "shift": "kCGEventFlagMaskShift",
    "fn": "kCGEventFlagMaskSecondaryFn",
}
_KEY_ALIASES = {
    "escape": "esc",
    "return": "enter",
    "backspace": "delete",
    "spacebar": "space",
    "del": "delete",
}
# ANSI virtual key codes (Carbon HIToolbox values) for the keys ARIA needs.
_KEYCODES = {
    "a": 0,
    "s": 1,
    "d": 2,
    "f": 3,
    "h": 4,
    "g": 5,
    "z": 6,
    "x": 7,
    "c": 8,
    "v": 9,
    "b": 11,
    "q": 12,
    "w": 13,
    "e": 14,
    "r": 15,
    "y": 16,
    "t": 17,
    "1": 18,
    "2": 19,
    "3": 20,
    "4": 21,
    "6": 22,
    "5": 23,
    "=": 24,
    "9": 25,
    "7": 26,
    "-": 27,
    "8": 28,
    "0": 29,
    "]": 30,
    "o": 31,
    "u": 32,
    "[": 33,
    "i": 34,
    "p": 35,
    "l": 37,
    "j": 38,
    "'": 39,
    "k": 40,
    ";": 41,
    "\\": 42,
    ",": 43,
    "/": 44,
    "n": 45,
    "m": 46,
    ".": 47,
    "tab": 48,
    "space": 49,
    "`": 50,
    "delete": 51,
    "esc": 53,
    "enter": 36,
    "left": 123,
    "right": 124,
    "down": 125,
    "up": 126,
    "home": 115,
    "end": 119,
    "pageup": 116,
    "pagedown": 121,
    "f1": 122,
    "f2": 120,
    "f3": 99,
    "f4": 118,
    "f5": 96,
    "f6": 97,
    "f7": 98,
    "f8": 100,
    "f9": 101,
    "f10": 109,
    "f11": 103,
    "f12": 111,
}
_BANNED_COMBOS = {
    frozenset({"cmd", "ctrl", "q"}),  # lock screen
    frozenset({"cmd", "opt", "esc"}),  # force quit
    frozenset({"cmd", "shift", "q"}),  # log out
    frozenset({"cmd", "opt", "shift", "q"}),  # log out immediately
    frozenset({"cmd", "shift", "delete"}),  # empty Trash
    frozenset({"cmd", "ctrl", "power"}),  # force restart
}

_CONTROL_ACTIONS = {
    "move",
    "click",
    "drag",
    "scroll",
    "type",
    "key",
    "screenshot",
}
_READ_ACTIONS = {"list_apps", "frontmost"}


class ComputerUseUnavailable(RuntimeError):
    """PyObjC (or a needed framework) is not installed on this machine."""


# ── Config / availability ─────────────────────────────────────────────────
def _cfg(config: dict | None) -> dict:
    if isinstance(config, dict) and config:
        return config
    return database.get_config()


def available() -> bool:
    return all(mod is not None for mod in (Quartz, AppKit, ApplicationServices))


def _require_available() -> None:
    if not available():
        raise ComputerUseUnavailable(
            "macOS computer use needs PyObjC (Quartz, AppKit, ApplicationServices) "
            "— install the macOS requirements and restart ARIA."
        )


def _env_disabled() -> bool:
    """Hard stop for the online / local-tools-off profile.

    Tunneled requests can appear to come from 127.0.0.1, so config flags and
    client-IP checks are not enough on a public instance. This environment
    gate is independent of config: even a mistaken admin toggle cannot make
    clicks/typing work while the process is marked online-only.
    """
    for name in ("ARIA_COMPUTER_USE_DISABLED", "ARIA_COMPUTER_DISABLED"):
        if os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on"):
            return True
    return os.environ.get("ARIA_LOCAL_TOOLS", "").strip().lower() in (
        "0",
        "false",
        "off",
        "no",
    )


def _require_gates(cfg: dict) -> None:
    if _env_disabled():
        raise PermissionError(
            "Computer use is disabled on this instance (online/local-tools-off "
            "profile). This cannot be overridden from config."
        )
    if not cfg.get("computer_use_enabled"):
        raise PermissionError(
            "Computer use is switched off (computer_use_enabled). "
            "The operator must enable it in Admin → Features first."
        )
    if not computer_service.has_grant(SCOPE):
        raise PermissionError(
            "No active computer-use session grant. Ask the user to tap Allow "
            "(POST /api/computer/grant with scope 'computer_use')."
        )


# ── App allowlist ─────────────────────────────────────────────────────────
def _raw_allowlist(cfg: dict) -> list[str]:
    raw = cfg.get("computer_use_allow_apps") or []
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        return []
    return [str(item).strip() for item in raw if str(item).strip()]


def _bundle_id_from_url(url: Any) -> str:
    if not url or AppKit is None:
        return ""
    if isinstance(url, str):
        # fullPathForApplication_ returns a POSIX path; NSBundle wants an NSURL.
        nsurl = getattr(AppKit, "NSURL", None)
        if nsurl is None:
            if not url.startswith("file://"):
                return ""
        else:
            try:
                if url.startswith("file://"):
                    url = nsurl.URLWithString_(url)
                else:
                    url = nsurl.fileURLWithPath_(url)
            except Exception:
                return ""
    try:
        bundle = AppKit.NSBundle.bundleWithURL_(url)
        if bundle:
            return str(bundle.bundleIdentifier() or "")
    except Exception:
        return ""
    return ""


def _resolve_bundle_id(ref: str) -> str:
    """Resolve a bundle ID, app name or .app path to an installed bundle ID."""
    ref = str(ref or "").strip()
    if not ref or AppKit is None:
        return ""
    try:
        workspace = AppKit.NSWorkspace.sharedWorkspace()
    except Exception:
        return ""

    try:
        bundle_id = _bundle_id_from_url(
            workspace.URLForApplicationWithBundleIdentifier_(ref)
        )
        if bundle_id:
            return bundle_id
    except Exception:
        pass

    name = ref[:-4] if ref.lower().endswith(".app") else ref
    try:
        path = workspace.fullPathForApplication_(name)
        bundle_id = _bundle_id_from_url(path)
        if bundle_id:
            return bundle_id
    except Exception:
        pass

    # Last resort: a running app whose localized name matches.
    try:
        for app in workspace.runningApplications() or []:
            if str(app.localizedName() or "").casefold() == ref.casefold():
                bundle_id = str(app.bundleIdentifier() or "")
                if bundle_id:
                    return bundle_id
    except Exception:
        pass
    return ""


def _allowlist_state(cfg: dict) -> tuple[list[str], list[str], list[str]]:
    raw = _raw_allowlist(cfg)
    resolved: list[str] = []
    errors: list[str] = []
    for ref in raw:
        bundle_id = _resolve_bundle_id(ref)
        if bundle_id:
            if bundle_id not in resolved:
                resolved.append(bundle_id)
        else:
            errors.append(ref)
    return raw, resolved, errors


def _require_allowlist(cfg: dict) -> list[str]:
    raw, resolved, errors = _allowlist_state(cfg)
    if not raw:
        raise PermissionError(
            "No apps are allowlisted for computer use (computer_use_allow_apps "
            "is empty) — set it to bundle IDs such as 'com.apple.Safari'."
        )
    if not resolved:
        raise PermissionError(
            "None of the allowlisted apps could be resolved on this Mac: "
            + ", ".join(errors[:6])
        )
    return resolved


def _forbidden_app(bundle_id: str, name: str) -> bool:
    bid = str(bundle_id or "").casefold()
    label = str(name or "").casefold()
    return bid in _NEVER_ALLOW_BUNDLES or label in {
        "loginwindow",
        "securityagent",
    }


def _app_info(app: Any) -> dict | None:
    if app is None:
        return None
    try:
        name = str(app.localizedName() or "")
    except Exception:
        name = ""
    try:
        bundle_id = str(app.bundleIdentifier() or "")
    except Exception:
        bundle_id = ""
    try:
        pid = int(app.processIdentifier())
    except Exception:
        pid = 0
    return {"name": name, "bundle_id": bundle_id, "pid": pid}


def _frontmost_info() -> dict | None:
    if AppKit is None:
        return None
    try:
        app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
    except Exception:
        return None
    return _app_info(app)


def _require_frontmost_allowed(cfg: dict, expected: str | None = None) -> dict:
    resolved = _require_allowlist(cfg)
    front = _frontmost_info()
    if not front or not front.get("bundle_id"):
        raise RuntimeError(
            "Couldn't read the frontmost app — check Accessibility permission."
        )
    bundle_id = front["bundle_id"]
    if _forbidden_app(bundle_id, front.get("name", "")):
        raise PermissionError(
            f"ARIA will never control the system app {front['name']} ({bundle_id})."
        )
    if bundle_id not in resolved:
        extra = ""
        if bundle_id.casefold() in _HIGH_RISK_BUNDLES:
            extra = " Terminal/iTerm must be explicitly allowlisted by bundle ID."
        raise PermissionError(
            f"The frontmost app {front['name']} ({bundle_id}) is not allowlisted."
            + extra
        )
    if expected:
        wanted = _resolve_bundle_id(expected)
        if not wanted:
            raise ValueError(
                f"Couldn't resolve expected app '{expected}' to a bundle ID."
            )
        if wanted not in resolved:
            raise PermissionError(f"'{expected}' is not allowlisted.")
        if wanted != bundle_id:
            raise PermissionError(
                f"The frontmost app is {bundle_id}, not the expected {wanted}."
            )
    return front


def _require_allowed_target(cfg: dict, ref: str | None) -> str:
    resolved = _require_allowlist(cfg)
    target = str(ref or "").strip()
    if not target:
        raise ValueError("focus needs an app bundle ID or name.")
    bundle_id = _resolve_bundle_id(target)
    if not bundle_id:
        raise ValueError(f"Couldn't resolve app '{target}' to a bundle ID.")
    if _forbidden_app(bundle_id, target):
        raise PermissionError(f"ARIA will never control the system app '{target}'.")
    if bundle_id not in resolved:
        raise PermissionError(
            f"'{target}' ({bundle_id}) is not in computer_use_allow_apps."
        )
    return bundle_id


# ── Permissions / status ──────────────────────────────────────────────────
def _permissions() -> dict:
    accessibility: bool | None = None
    screen_recording: bool | None = None
    if ApplicationServices is not None:
        fn = getattr(ApplicationServices, "AXIsProcessTrusted", None)
        if callable(fn):
            try:
                accessibility = bool(fn())
            except Exception:
                accessibility = None
    if Quartz is not None:
        fn = getattr(Quartz, "CGPreflightScreenCaptureAccess", None)
        if callable(fn):
            try:
                screen_recording = bool(fn())
            except Exception:
                screen_recording = None
    return {
        "accessibility": accessibility,
        "screen_recording": screen_recording,
    }


def status(config: dict | None = None) -> dict:
    """Read-only snapshot. Deliberately does not require either gate."""
    cfg = _cfg(config)
    raw, resolved, errors = _allowlist_state(cfg)
    return {
        "available": available(),
        "scope": SCOPE,
        "enabled": bool(cfg.get("computer_use_enabled")),
        "disabled_by_env": _env_disabled(),
        "grant_active": computer_service.has_grant(SCOPE),
        "grants": computer_service.grants_snapshot(),
        "permissions": _permissions(),
        "frontmost": _frontmost_info(),
        "allowlist": {
            "configured": raw,
            "resolved": resolved,
            "unresolved": errors,
        },
        "rate_limit": {
            "limit": RATE_LIMIT_ACTIONS,
            "window_seconds": RATE_LIMIT_WINDOW,
            "used": len(_ACTION_TIMES),
        },
        "audit_file": str(_audit_path()),
    }


# ── Audit trail ───────────────────────────────────────────────────────────
def _audit_path() -> Path:
    return Path(database.DATA_DIR) / "computer_use_audit.jsonl"


def _audit_params(action: str, params: dict) -> dict:
    if action == "type":
        text = str(params.get("text") or "")
        return {
            "length": len(text),
            "preview": text[:_AUDIT_PREVIEW].replace("\n", " "),
        }
    allowed = {
        "x",
        "y",
        "x1",
        "y1",
        "x2",
        "y2",
        "button",
        "double",
        "dy",
        "dx",
        "app",
        "modifiers",
        "key",
    }
    clean: dict[str, Any] = {}
    for key in allowed:
        if key in params:
            value = params[key]
            clean[key] = list(value) if isinstance(value, (list, tuple)) else value
    return clean


def _write_audit(entry: dict) -> None:
    path = _audit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _AUDIT_LOCK:
        if path.exists() and path.stat().st_size >= AUDIT_MAX_BYTES:
            rotated = path.with_name(path.name + ".1")
            try:
                rotated.unlink()
            except FileNotFoundError:
                pass
            path.replace(rotated)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def audit_event(
    action: str,
    *,
    target: str = "",
    params: dict | None = None,
    ok: bool = True,
    error: str = "",
    actor: str = "",
    duration_ms: int | None = None,
) -> None:
    """Append one JSONL audit entry; failure never breaks the action."""
    entry = {
        "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
        "action": action or "unknown",
        "target_app": target or "",
        "params": params or {},
        "result": "ok" if ok else "error",
        "ok": bool(ok),
        "actor": actor or "local",
    }
    if duration_ms is not None:
        entry["duration_ms"] = int(duration_ms)
    if error:
        entry["error"] = str(error)[:500]
    try:
        _write_audit(entry)
    except Exception as exc:
        logger.warning("computer-use audit write failed: %s", exc)


# ── Rate limit ────────────────────────────────────────────────────────────
def _reset_rate_limit() -> None:
    _ACTION_TIMES.clear()


def _check_rate_limit() -> None:
    now = time.monotonic()
    while _ACTION_TIMES and now - _ACTION_TIMES[0] >= RATE_LIMIT_WINDOW:
        _ACTION_TIMES.popleft()
    if len(_ACTION_TIMES) >= RATE_LIMIT_ACTIONS:
        raise PermissionError(
            f"Computer-use rate limit hit ({RATE_LIMIT_ACTIONS} actions per "
            f"{RATE_LIMIT_WINDOW:g}s) — wait a moment and try again."
        )
    _ACTION_TIMES.append(now)


# ── Geometry ──────────────────────────────────────────────────────────────
def _screen_rect() -> tuple[float, float, float, float]:
    if Quartz is None:
        raise ComputerUseUnavailable("Quartz is not available.")
    try:
        bounds = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
        origin, size = bounds.origin, bounds.size
        return (
            float(origin.x),
            float(origin.y),
            float(size.width),
            float(size.height),
        )
    except Exception as exc:
        raise RuntimeError(f"Couldn't read screen bounds: {exc}") from exc


def _coordinate(value: Any, label: str) -> int:
    if isinstance(value, bool):
        raise TypeError(f"{label} must be a number.")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be a number.") from exc
    if not number.is_integer():
        raise ValueError(f"{label} must be a whole number.")
    return int(number)


def _point(x: Any, y: Any) -> tuple[int, int]:
    px = _coordinate(x, "x")
    py = _coordinate(y, "y")
    left, top, width, height = _screen_rect()
    if not (left <= px < left + width and top <= py < top + height):
        raise ValueError(
            f"({px}, {py}) is outside the screen bounds "
            f"({int(left)}, {int(top)})–({int(left + width)}, {int(top + height)})."
        )
    return px, py


# ── Events ────────────────────────────────────────────────────────────────
def _post(event: Any) -> None:
    if Quartz is None:
        raise ComputerUseUnavailable("Quartz is not available.")
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)


def _mouse_event(kind: Any, x: int, y: int, button: Any) -> Any:
    if Quartz is None:
        raise ComputerUseUnavailable("Quartz is not available.")
    return Quartz.CGEventCreateMouseEvent(None, kind, (x, y), button)


def move(x: Any, y: Any) -> dict:
    px, py = _point(x, y)
    _post(_mouse_event(Quartz.kCGEventMouseMoved, px, py, Quartz.kCGMouseButtonLeft))
    return {"x": px, "y": py}


def click(x: Any, y: Any, button: str = "left", double: bool = False) -> dict:
    px, py = _point(x, y)
    button = str(button or "left").strip().lower()
    if button not in ("left", "right"):
        raise ValueError("button must be 'left' or 'right'.")
    _post(_mouse_event(Quartz.kCGEventMouseMoved, px, py, Quartz.kCGMouseButtonLeft))
    if button == "right":
        down_kind, up_kind = (
            Quartz.kCGEventRightMouseDown,
            Quartz.kCGEventRightMouseUp,
        )
        mouse_button = Quartz.kCGMouseButtonRight
    else:
        down_kind, up_kind = (
            Quartz.kCGEventLeftMouseDown,
            Quartz.kCGEventLeftMouseUp,
        )
        mouse_button = Quartz.kCGMouseButtonLeft
    clicks = 2 if double else 1
    for count in range(1, clicks + 1):
        down = _mouse_event(down_kind, px, py, mouse_button)
        Quartz.CGEventSetIntegerValueField(down, Quartz.kCGMouseEventClickState, count)
        _post(down)
        up = _mouse_event(up_kind, px, py, mouse_button)
        Quartz.CGEventSetIntegerValueField(up, Quartz.kCGMouseEventClickState, count)
        _post(up)
    return {"x": px, "y": py, "button": button, "double": bool(double)}


def drag(x1: Any, y1: Any, x2: Any, y2: Any) -> dict:
    start_x, start_y = _point(x1, y1)
    end_x, end_y = _point(x2, y2)
    _post(
        _mouse_event(
            Quartz.kCGEventMouseMoved,
            start_x,
            start_y,
            Quartz.kCGMouseButtonLeft,
        )
    )
    _post(
        _mouse_event(
            Quartz.kCGEventLeftMouseDown,
            start_x,
            start_y,
            Quartz.kCGMouseButtonLeft,
        )
    )
    _post(
        _mouse_event(
            Quartz.kCGEventLeftMouseDragged,
            end_x,
            end_y,
            Quartz.kCGMouseButtonLeft,
        )
    )
    _post(
        _mouse_event(
            Quartz.kCGEventLeftMouseUp,
            end_x,
            end_y,
            Quartz.kCGMouseButtonLeft,
        )
    )
    return {
        "x1": start_x,
        "y1": start_y,
        "x2": end_x,
        "y2": end_y,
    }


def scroll(dy: Any, dx: Any = 0) -> dict:
    delta_y = _coordinate(dy, "dy")
    delta_x = _coordinate(dx, "dx")
    if delta_y == 0 and delta_x == 0:
        raise ValueError("scroll needs a non-zero dy or dx.")
    if abs(delta_y) > MAX_SCROLL or abs(delta_x) > MAX_SCROLL:
        raise ValueError(f"scroll is capped at ±{MAX_SCROLL} lines per action.")
    if Quartz is None:
        raise ComputerUseUnavailable("Quartz is not available.")
    if delta_x:
        event = Quartz.CGEventCreateScrollWheelEvent(
            None,
            Quartz.kCGScrollEventUnitLine,
            2,
            delta_y,
            delta_x,
        )
    else:
        event = Quartz.CGEventCreateScrollWheelEvent(
            None,
            Quartz.kCGScrollEventUnitLine,
            1,
            delta_y,
        )
    _post(event)
    return {"dy": delta_y, "dx": delta_x}


def type_text(text: str) -> dict:
    if not isinstance(text, str):
        raise TypeError("text must be a string.")
    if not text:
        raise ValueError("No text to type.")
    if len(text) > MAX_TEXT_LENGTH:
        raise ValueError(
            f"Text is too long ({len(text):,} chars; cap is "
            f"{MAX_TEXT_LENGTH:,}). Break it into smaller pieces."
        )
    for start in range(0, len(text), _TYPE_CHUNK):
        chunk = text[start : start + _TYPE_CHUNK]
        for down in (True, False):
            event = Quartz.CGEventCreateKeyboardEvent(None, 0, down)
            Quartz.CGEventKeyboardSetUnicodeString(event, len(chunk), chunk)
            _post(event)
    return {"typed_length": len(text)}


def _normalise_modifiers(modifiers: Any) -> set[str]:
    if modifiers is None:
        return set()
    if isinstance(modifiers, str):
        modifiers = [modifiers]
    if not isinstance(modifiers, (list, tuple, set)):
        raise TypeError("modifiers must be a list of names.")
    normalised: set[str] = set()
    for raw in modifiers:
        name = str(raw or "").strip().lower()
        if not name:
            continue
        canonical = _MODIFIER_ALIASES.get(name)
        if not canonical:
            raise ValueError(f"Unknown modifier '{raw}'.")
        normalised.add(canonical)
    return normalised


def _normalise_key(key: str) -> str:
    name = str(key or "").strip().lower()
    if not name:
        raise ValueError("key is required.")
    return _KEY_ALIASES.get(name, name)


def key_combo(modifiers: Any, key: str) -> dict:
    mods = _normalise_modifiers(modifiers)
    name = _normalise_key(key)
    combo = frozenset(mods | {name})
    if combo in _BANNED_COMBOS:
        raise PermissionError(
            "That shortcut is destructive (lock/logout/force-quit/empty Trash) "
            "and is blocked even with computer-use enabled."
        )
    code = _KEYCODES.get(name)
    if code is None:
        raise ValueError(f"Unsupported key '{key}'.")
    if Quartz is None:
        raise ComputerUseUnavailable("Quartz is not available.")
    flags = 0
    for modifier in mods:
        constant = _MODIFIER_FLAGS.get(modifier)
        if constant:
            flags |= getattr(Quartz, constant)
    for down in (True, False):
        event = Quartz.CGEventCreateKeyboardEvent(None, code, down)
        Quartz.CGEventSetFlags(event, flags)
        _post(event)
    return {
        "key": name,
        "modifiers": sorted(mods),
    }


# ── App actions ───────────────────────────────────────────────────────────
def list_apps() -> dict:
    if AppKit is None:
        raise ComputerUseUnavailable("AppKit is not available.")
    workspace = AppKit.NSWorkspace.sharedWorkspace()
    apps = []
    for app in workspace.runningApplications() or []:
        info = _app_info(app)
        if info:
            apps.append(info)
    apps.sort(key=lambda app: (app["name"].casefold(), app["bundle_id"]))
    return {
        "apps": apps,
        "count": len(apps),
        "frontmost": _frontmost_info(),
    }


def frontmost_app() -> dict:
    return {"frontmost": _frontmost_info()}


def focus_app(cfg: dict, app_ref: str) -> dict:
    bundle_id = _require_allowed_target(cfg, app_ref)
    running = []
    try:
        running_cls = getattr(AppKit, "NSRunningApplication", None)
        if running_cls is not None:
            running = running_cls.runningApplicationsWithBundleIdentifier_(bundle_id)
    except Exception as exc:
        raise RuntimeError(f"Couldn't look up {bundle_id}: {exc}") from exc
    if not running:
        raise ValueError(f"{bundle_id} isn't running — open it first.")
    target = running[0]
    try:
        target.activateWithOptions_(
            getattr(AppKit, "NSApplicationActivateIgnoringOtherApps", 1 << 1)
        )
    except Exception as exc:
        raise RuntimeError(f"Couldn't focus {bundle_id}: {exc}") from exc

    deadline = time.monotonic() + min(5.0, ACTION_TIMEOUT)
    front = _frontmost_info()
    while not (front and front.get("bundle_id") == bundle_id):
        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"{bundle_id} did not become frontmost within "
                f"{min(5.0, ACTION_TIMEOUT):g}s."
            )
        time.sleep(0.05)
        front = _frontmost_info()
    return {"app": front, "focused": True}


# ── Dispatch ──────────────────────────────────────────────────────────────
def _dispatch(action_type: str, cfg: dict, action: dict) -> dict:
    if action_type == "move":
        return move(action.get("x"), action.get("y"))
    if action_type == "click":
        return click(
            action.get("x"),
            action.get("y"),
            button=action.get("button", "left"),
            double=bool(action.get("double", False)),
        )
    if action_type == "drag":
        return drag(
            action.get("x1"),
            action.get("y1"),
            action.get("x2"),
            action.get("y2"),
        )
    if action_type == "scroll":
        return scroll(action.get("dy"), action.get("dx", 0))
    if action_type == "type":
        return type_text(action.get("text", ""))
    if action_type == "key":
        return key_combo(action.get("modifiers", []), action.get("key", ""))
    if action_type == "focus":
        return focus_app(cfg, action.get("app", ""))
    if action_type == "screenshot":
        return computer_service.screenshot(cfg)
    if action_type == "list_apps":
        return list_apps()
    if action_type == "frontmost":
        return frontmost_app()
    raise ValueError(f"Unknown computer-use action '{action_type}'.")


def execute(action: dict, config: dict | None = None, actor: str = "") -> dict:
    """Run one action through both gates and all safety rails.

    Raises ``PermissionError`` for a closed gate / allowlist / destructive
    shortcut / rate-limit denial, ``ValueError`` for bad input,
    ``TimeoutError`` for focus timeouts and ``ComputerUseUnavailable`` when
    PyObjC is missing. Every attempt (success or failure) is audited.
    """
    if not isinstance(action, dict):
        raise TypeError("action must be an object.")
    cfg = _cfg(config)
    action_type = str(action.get("type") or "").strip().lower()
    if not action_type:
        raise ValueError("action type is required.")
    started = time.monotonic()
    target = str(action.get("app") or "")

    try:
        if action_type == "status":
            result = status(cfg)
        else:
            _require_gates(cfg)
            _require_available()
            _require_allowlist(cfg)
            _check_rate_limit()
            if action_type in _CONTROL_ACTIONS:
                front = _require_frontmost_allowed(cfg, action.get("app"))
                target = front.get("bundle_id") or target
            elif action_type == "focus":
                target = _require_allowed_target(cfg, action.get("app"))
            elif action_type in _READ_ACTIONS:
                front = _frontmost_info()
                target = (front or {}).get("bundle_id") or target
            result = _dispatch(action_type, cfg, action)
        audit_event(
            action_type,
            target=target,
            params=_audit_params(action_type, action),
            ok=True,
            actor=actor,
            duration_ms=(time.monotonic() - started) * 1000,
        )
        return result
    except Exception as exc:
        audit_event(
            action_type,
            target=target,
            params=_audit_params(action_type, action),
            ok=False,
            error=str(exc),
            actor=actor,
            duration_ms=(time.monotonic() - started) * 1000,
        )
        raise


def panic(actor: str = "") -> dict:
    """Revoke the computer-use session grant immediately.

    Deliberately scoped: the operator switch and the ordinary file/browser
    computer grant are left alone. Callers may also revoke those explicitly.
    """
    before = computer_service.grants_snapshot()
    revoked = computer_service.revoke(SCOPE)
    after = computer_service.grants_snapshot()
    audit_event(
        "panic",
        target="",
        params={"revoked": revoked},
        ok=True,
        actor=actor,
    )
    return {
        "revoked": revoked,
        "scope": SCOPE,
        "was_active": SCOPE in before,
        "grants": after,
    }
