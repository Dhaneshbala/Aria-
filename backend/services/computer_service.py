"""ARIA's eyes and hands on THIS Mac — the Claude-style "computer" tool.

Philosophy: nothing here runs unless BOTH gates are satisfied:
  1. Operator switch in config  — ``computer_access_enabled`` (+
     ``computer_allow_shell`` for command execution).
  2. An active session grant    — ``POST /api/computer/grant``, issued by
     the frontend permission card. Grants expire; nothing auto-renews.

Hard safety rails, independent of both gates:
  * Path jail — every file path must resolve inside ``computer_allow_roots``
    (default: Desktop / Documents / Downloads) or ARIA_DATA_DIR.
  * No shell metacharacters; a dangerous-binary banlist; 25s timeouts;
    output size caps. Shell runs as the logged-in macOS user — there is no
    sudo here, so true admin actions require the user to enter their macOS
    password in a prompt that macOS itself shows, if ever offered.
  * Browser tab reading goes through AppleScript; macOS gates that behind
    its own Automation permission dialogue (once per browser) — the OS is
    the final say, and a denial degrades to an honest "can't see tabs".
"""

from __future__ import annotations

import itertools
import logging
import os
import re
import shlex
import subprocess
import time
from pathlib import Path
from urllib.parse import quote_plus

from models.database import DATA_DIR

logger = logging.getLogger(__name__)

_GRANT_MAX_MINUTES = 240
_DEFAULT_MINUTES = 120
_READ_CHAR_CAP = 60_000
_LIST_MAX = 150
_TABS_MAX = 24
_SHELL_TIMEOUT = 25
_APPLE_TIMEOUT = 5


def _env_disabled() -> bool:
    """Hard stop for the online / local-tools-off profile.

    Tunneled requests can look like loopback, so this environment gate is a
    deliberate second layer independent of config and client IP.
    """
    if os.environ.get("ARIA_COMPUTER_DISABLED", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    ):
        return True
    return os.environ.get("ARIA_LOCAL_TOOLS", "").strip().lower() in (
        "0",
        "false",
        "off",
        "no",
    )


def _require_local_tools() -> None:
    if _env_disabled():
        raise PermissionError(
            "Local tools are disabled on this instance (online profile). "
            "This cannot be overridden from config."
        )


_TEXT_EXTS = {
    ".txt",
    ".md",
    ".markdown",
    ".csv",
    ".tsv",
    ".json",
    ".xml",
    ".yaml",
    ".yml",
    ".py",
    ".js",
    ".ts",
    ".html",
    ".css",
    ".rs",
    ".go",
    ".java",
    ".c",
    ".cpp",
    ".h",
    ".sh",
    ".zsh",
    ".bib",
    ".tex",
    ".srt",
    ".vtt",
    ".log",
    ".env.example",
    ".gitignore",
    # Office text-adjacent formats students actually keep
    ".docx-thought",  # never matched; docx handled as binary below
}
_BIN_MSG = (
    "that file type isn't readable as text (try a PDF export or copy the text in)"
)

# In-memory session grants {scope: {"granted_by": str, "expires": epoch}}
_GRANTS: dict[str, dict] = {}

# ``computer_use`` is the pointer/keyboard layer (services/computer_use_service).
# It shares the same expiring-grant mechanism but has its own operator switch
# and app allowlist, so granting it never widens file/shell access.
_GRANT_SCOPES = ("computer", "computer_shell", "computer_use")


# ── Grants ────────────────────────────────────────────────────────────────
def grant(scope: str, minutes: int = _DEFAULT_MINUTES, by: str = "") -> dict:
    if scope not in _GRANT_SCOPES:
        raise ValueError(f"unknown scope: {scope}")
    minutes = max(5, min(_GRANT_MAX_MINUTES, int(minutes)))
    _GRANTS[scope] = {"granted_by": by, "expires": time.time() + minutes * 60}
    return {"scope": scope, "minutes": minutes}


def has_grant(scope: str) -> bool:
    g = _GRANTS.get(scope)
    if not g:
        return False
    if g["expires"] < time.time():
        _GRANTS.pop(scope, None)
        return False
    return True


def revoke(scope: str) -> bool:
    return _GRANTS.pop(scope, None) is not None


def grants_snapshot() -> dict:
    now = time.time()
    live = {}
    for scope, g in list(_GRANTS.items()):
        left = int(g["expires"] - now)
        if left <= 0:
            _GRANTS.pop(scope, None)
            continue
        live[scope] = {"by": g["granted_by"], "seconds_left": left}
    return live


# ── Path jail ─────────────────────────────────────────────────────────────
def allowed_roots(config: dict) -> list[Path]:
    from models.database import get_config  # circular-safe import

    cfg = config if isinstance(config, dict) and config else get_config()
    raw = cfg.get("computer_allow_roots") or ["~/Desktop", "~/Documents", "~/Downloads"]
    if isinstance(raw, str):
        raw = [raw]
    roots = []
    for r in raw:
        try:
            p = Path(str(r)).expanduser().resolve()
            if p.is_dir() and p not in roots:
                roots.append(p)
        except Exception:
            continue
    if DATA_DIR not in roots:
        roots.append(DATA_DIR)
    return roots


def _jail(target: str, config: dict) -> Path:
    """Resolve a user-supplied path and demand it lives under a root."""
    path = Path(str(target)).expanduser()
    if not path.is_absolute():
        path = Path.home() / path
    resolved = path.resolve()
    for root in allowed_roots(config):
        if resolved == root or root in resolved.parents:
            return resolved
    raise PermissionError(
        f"'{target}' is outside the allowed folders "
        f"({', '.join(r.name for r in allowed_roots(config))})"
    )


# ── Ops ───────────────────────────────────────────────────────────────────
def _run(cmd: list[str], timeout: float = _APPLE_TIMEOUT) -> str:
    r = subprocess.run(
        cmd, capture_output=True, text=True, timeout=timeout, check=False
    )
    return (r.stdout or "").strip()


def screenshot(config: dict) -> dict:
    """Capture the screen silently (screencapture -x) and hand it to chat.

    macOS gates this behind Screen Recording permission for whatever app
    runs ARIA (Terminal/iTerm) — a denial degrades to honest instructions
    rather than a silent failure. No sudo anywhere.
    """
    _require_local_tools()
    import base64

    try:
        out_dir = DATA_DIR / "computer"
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"screen-{int(time.time())}.png"
        _run(
            ["screencapture", "-x", "-t", "png", "-m", str(path)],
            timeout=12,
        )
        p = Path(path)
        if not p.exists() or p.stat().st_size < 1_500:
            return {
                "text": (
                    "I couldn't capture the screen — macOS only allows that "
                    "once the app running ARIA has Screen Recording access "
                    "(System Settings → Privacy & Security → Screen "
                    "Recording), then you may need to restart it once."
                ),
                "ctx": None,
            }
        b64 = base64.b64encode(p.read_bytes()).decode()
        return {
            "text": "Here's your screen — want me to explain or do anything with it?",
            "image_data": f"data:image/png;base64,{b64}",
            "ctx": None,
        }
    except Exception as e:
        return {"text": f"Screenshot failed: {str(e)[:140]}", "ctx": None}


def system_status(config: dict, wants: set | None = None) -> dict:
    """Battery / disk / macOS version — read-only informational bits.
    ``wants`` scopes the read ({'battery'} / {'disk'} / {'version'});
    none = all three. Returns ctx so the model narrates naturally."""
    _require_local_tools()
    import re as _re

    bits: list[str] = []
    if not wants or "battery" in wants:
        try:
            out = _run(["pmset", "-g", "batt"], timeout=6)
            pct = _re.search(r"(\d+)%", out)
            if pct:
                charging = "AC Power" in out or "charging" in out.lower()
                bits.append(
                    f"battery: {pct.group(1)}% ({'charging' if charging else 'on battery power'})"
                )
        except Exception:
            pass
    if not wants or "disk" in wants:
        try:
            out = _run(["df", "-h", "/"], timeout=6)
            for line in out.splitlines():
                cols = line.split()
                if len(cols) >= 4 and cols[-1] == "/":
                    bits.append(f"disk: {cols[3]} free of {cols[1]}")
                    break
        except Exception:
            pass
    if not wants or "version" in wants:
        try:
            ver = _run(["sw_vers", "-productVersion"], timeout=6)
            if ver:
                bits.append(f"macOS version: {ver}")
        except Exception:
            pass
    if not bits:
        return {"text": "I couldn't read the Mac's status right now.", "ctx": None}
    return {"text": "", "ctx": "\n".join(bits)}


def list_dir(path: str, config: dict) -> dict:
    _require_local_tools()
    p = _jail(path, config)
    entries = []
    try:
        kids = sorted(p.iterdir(), key=lambda k: (k.is_file(), k.name.lower()))
    except FileNotFoundError:
        raise FileNotFoundError(f"'{p.name}' doesn't exist")
    for k in kids[:_LIST_MAX]:
        try:
            size = k.stat().st_size
        except OSError:
            size = 0
        entries.append(
            f"{'DIR ' if k.is_dir() else '    '}{k.name}"
            + (f" ({size // 1024} KB)" if k.is_file() and size >= 1024 else "")
        )
    label = str(p).replace(str(Path.home()), "~")
    if len(kids) > _LIST_MAX:
        entries.append(f"… and {len(kids) - _LIST_MAX} more")
    return {
        "text": f"{label} — {len(kids)} items:\n" + "\n".join(entries) or "(empty)",
        "ctx": None,
    }


def read_file(path: str, config: dict) -> dict:
    _require_local_tools()
    p = _jail(path, config)
    if not p.exists():
        raise FileNotFoundError(f"'{p.name}' doesn't exist")
    if p.suffix.lower() not in _TEXT_EXTS or p.suffix == "":
        if p.suffix.lower() == ".pdf":
            return {
                "text": f"{p.name} is a PDF — it's binary, but I can read it like a document upload: attach it to the chat with 📎*and ask again",
                "ctx": None,
            }
        raise ValueError(_BIN_MSG)
    text = p.read_text(errors="replace")
    capped = len(text) > _READ_CHAR_CAP
    body = text[:_READ_CHAR_CAP] + (
        f"\n…(truncated at {_READ_CHAR_CAP:,} chars)" if capped else ""
    )
    return {
        "text": f"Opened {p.name} — {len(text):,} chars. I'll summarise what's inside.",
        "ctx": f"FILE {p.name} ({str(p).replace(str(Path.home()), '~')}):\n{body}",
    }


def open_path(target: str, config: dict) -> dict:
    _require_local_tools()
    t = str(target).strip()
    if re.match(r"^https?://", t):
        subprocess.Popen(["open", t])
        host = re.sub(r"^https?://(www\.)?", "", t.split("/")[0])
        return {"text": f"Opened {host} in your browser.", "ctx": None}
    # App name by look of it — no separator, no extension
    if "/" not in t and not t.endswith(".app"):
        r = subprocess.run(
            ["open", "-a", t],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if r.returncode != 0:
            raise FileNotFoundError(
                r.stderr.strip() or f"'{t}' isn't an app I can find"
            )
        return {"text": f"Opened {t}.", "ctx": None}
    p = _jail(t, config)
    subprocess.Popen(["open", str(p)])
    return {"text": f"Opened {p.name}.", "ctx": None}


# ── Browser search ────────────────────────────────────────────────────────────
# The literal "search on the browser" path: open a real Google results page in
# whatever browser is the Mac's default — i.e. the same browser ARIA's UI is
# running in. Distinct from the in-chat web search (research_service), which
# reads results and answers inside ARIA.
#
# Only explicit browser phrasings trigger this; a plain "search the web for X"
# must stay an in-chat search.
_BROWSER_SEARCH_RES = (
    # "open google and search for …" / "open safari and look up …"
    re.compile(
        r"\b(?:open|launch)\s+(?:google|safari|chrome|brave|edge|arc|"
        r"my browser|the browser)\b.*?\b(?:search|look\s+up)\s+"
        r"(?:the\s+web\s+)?(?:for\s+)?(.+)",
        re.IGNORECASE,
    ),
    # "search the web for … in my browser"
    re.compile(
        r"\bsearch\s+(?:the\s+)?(?:web|google|online)\s+(?:for\s+)?(.+?)\s+"
        r"(?:in|on)\s+(?:my|the|this)\s+"
        r"(?:browser|safari|chrome|brave|edge|arc)\b",
        re.IGNORECASE,
    ),
    # "search in my browser for …"
    re.compile(
        r"\bsearch\s+(?:in|on)\s+(?:my|the|this)\s+"
        r"(?:browser|safari|chrome|brave|edge|arc)\s+(?:for\s+)?(.+)",
        re.IGNORECASE,
    ),
)


def browser_search(query: str) -> dict:
    """Open a Google search for *query* in the Mac's default browser."""
    _require_local_tools()
    q = str(query).strip().strip(".,?!\"'“”")
    if not q:
        raise ValueError("no search query given")
    url = "https://www.google.com/search?q=" + quote_plus(q)
    subprocess.Popen(["open", url])
    return {"text": f"Searching Google for “{q}” in your browser.", "ctx": None}


_STATEMENT = 'tell application "System Events" to get name of (processes where background only is false)'
_FRONTMOST = 'tell application "System Events" to get name of first process whose frontmost is true'


def list_apps() -> dict:
    _require_local_tools()
    try:
        procs = [
            p for p in _run(["osascript", "-e", _STATEMENT], timeout=6).split(", ") if p
        ]
        front = _run(["osascript", "-e", _FRONTMOST], timeout=6) or "?"
        body = f"Right now **{front}** is frontmost. Running: " + ", ".join(procs)
        return {"text": body, "ctx": None}
    except Exception:
        return {
            "text": "I can't read the app list — macOS Automation permission was denied or timed out.",
            "ctx": None,
        }


def _tab_script(app: str) -> str:
    return (
        f'tell application "{app}"\n'
        '  set out to ""\n'
        "  try\n"
        "    repeat with w in windows\n"
        "      repeat with t in tabs of w\n"
        f'        set out to out & (URL of t) & " ⟂ " & (title of t) & linefeed\n'
        "      end repeat\n"
        "    end repeat\n"
        "  end try\n"
        "  return out\n"
        "end tell"
    )


def list_browser_tabs() -> dict:
    _require_local_tools()
    lines: list[str] = []
    for app in ("Safari", "Google Chrome", "Brave Browser", "Microsoft Edge", "Arc"):
        try:
            out = _run(["osascript", "-e", _tab_script(app)], timeout=_APPLE_TIMEOUT)
            for row in [r for r in out.split("\n") if r.strip()][:6]:
                url, _, title = row.partition(" ⟂ ")
                host = re.sub(r"^https?://(www\.)?", "", url)
                host = host.split("/")[0]
                if title:
                    lines.append(f"{app} — {title[:80]} ({host})")
                elif host:
                    lines.append(f"{app} — {host}")
        except Exception:
            continue
        if len(lines) >= _TABS_MAX:
            break
    body = (
        "\n".join(lines[:_TABS_MAX])
        or "no readable browser tabs (browser closed, or macOS Automation prompt declined)"
    )
    return {
        "text": f"Browser tabs:\n{body}",
        "ctx": f"Open browser tabs:\n{body}" if lines else None,
    }


_DANGEROUS = re.compile(
    r"\b(sudo|su|passwd|rm\s+-rf|mkfs|diskutil|killall|reboot|shutdown|"
    r"caffeinate|csrutil|launchctl|curl|wget|nc|ncat|ssh|scp|sftp)\b",
    re.IGNORECASE,
)


def run_shell(command: str, config: dict) -> dict:
    _require_local_tools()
    from models.database import get_config

    cfg = config if isinstance(config, dict) and config else get_config()
    if not cfg.get("computer_allow_shell"):
        raise PermissionError("shell commands are switched off in Admin → Features")
    command = command.strip().strip("`\"'")
    if not command:
        raise ValueError("no command given")
    # No shell interpretation of any kind — tokens only.
    if re.search(r"[;&|<>()$\`]|(\brm\b.*-.*[rf]{1,2}\b)", command):
        raise PermissionError(
            "shell metacharacters aren't allowed — single simple command"
        )
    if _DANGEROUS.search(command):
        raise PermissionError(
            "that command is on ARIA's never-run list (system/privilege/no-network)"
        )
    tokens = shlex.split(command)
    try:
        r = subprocess.run(
            tokens,
            capture_output=True,
            text=True,
            timeout=_SHELL_TIMEOUT,
            cwd=str(DATA_DIR),
            check=False,
        )
    except FileNotFoundError:
        raise FileNotFoundError(f"'{tokens[0]}' isn't a command on this Mac")
    except subprocess.TimeoutExpired:
        raise TimeoutError(f"'{tokens[0]}' ran for over {_SHELL_TIMEOUT}s — stopped")
    out = (r.stdout or "").strip()[:20_000]
    err = (r.stderr or "").strip()[:4_000]
    return {
        "text": f"Ran `{command}` (exit {r.returncode}).",
        "ctx": f"$ {command}\nexit={r.returncode}\n=== stdout ===\n{out}\n=== stderr ===\n{err}",
    }


# ── Intent → op dispatch ──────────────────────────────────────────────────
_URL_RE = re.compile(r"https?://\S+")
_ROOT_KEYS = {
    "desktop": "Desktop",
    "downloads": "Downloads",
    "documents": "Documents",
    "home": ".",
    "folder": ".",
}


def handle(message: str, config: dict) -> dict:
    """Dispatch a computer-intent message to the matching safe op."""
    _require_local_tools()
    m = message.strip()
    ml = m.lower()
    roots = allowed_roots(config)

    # 0) Screenshot — "what's on my screen?" (ARIA's eyes)
    if re.search(
        r"\b(screenshot|screen ?shot|screen ?snap|what('?s| is) on (my |the )?screen|"
        r"show me (my |the )?screen|grab (my |the )?screen|capture (my |the )?screen)\b",
        ml,
    ):
        return screenshot(config)

    # 0b) System status — battery / disk / macOS
    if re.search(r"\bbattery\b", ml):
        return system_status(config, {"battery"})
    if re.search(r"\bmac ?os version\b", ml):
        return system_status(config, {"version"})
    if re.search(
        r"\b(how much (disk )?(space|storage)|disk space|storage left)\b",
        ml,
    ):
        return system_status(config, {"disk"})

    # 0c) Browser search — open real Google results in the default browser
    for rx in _BROWSER_SEARCH_RES:
        sm = rx.search(m)
        if sm:
            return browser_search(sm.group(1))

    # 1) Browser tabs
    if re.search(r"\btabs?\b", ml) and re.search(
        r"\b(browser|safari|chrome|brave|edge|arc|my|open|reading)\b", ml
    ):
        return list_browser_tabs()

    # 2) Running apps
    if re.search(r"\bapps?\b", ml) and re.search(
        r"\b(running|open|frontmost|active|using|installed)\b", ml
    ):
        return list_apps()

    # 3) Open something
    om = re.search(r"\bopen\b(?:\s+(?:the|my|up))*\s+(?:the |my )?(.+)", ml)
    if om and re.search(
        r"\b(file|folder|app|link|url|page|pdf)\b|https?://", om.group(1)
    ):
        rest = om.group(1)
        url = _URL_RE.search(rest)
        if url:
            return open_path(
                url.group(0).rstrip(
                    ".,?!",
                ),
                config,
            )
        # file/folder/app target — prefer quoted chunks, then raw words
        q = re.search(r'[“"]([^”"]+)[”"]|\x27([^\x27]+)\x27', message)
        target = (
            (q.group(1) or q.group(2)) if q else rest.split(" in ")[0].split(" on ")[0]
        )
        target = re.sub(r"^(the |my )", "", target.strip().lower())
        # Common phrasings: "open songs holidays folder in downloads"
        root_hint = next((v for k, v in _ROOT_KEYS.items() if k in ml), None)
        if (
            root_hint
            and "/" not in target
            and not target.endswith(
                (".app", ".txt", ".md", ".doc", ".docx", ".csv", ".py", ".json")
            )
        ):
            candidate = (
                Path.home()
                / root_hint
                / target.replace(f"{root_hint.lower()}", "").strip()
            )
            if candidate.exists() or candidate.with_suffix("").exists():
                target = str(candidate).replace('"', "")
        return open_path(target, config)

    # 4) Run shell
    rm = re.search(r"\brun (?:the )?(?:command|shell|script)\b[:\-]?\s*(.*)", ml)
    if rm:
        cmd = message[rm.start(1) :].strip() if rm.group(1).strip() else ""
        # Support fenced or quoted commands in the original casing
        fence = re.search(r'`([^`]+)`|[\x27“”]([^\x27“”]+)|"([^"]+)"', message)
        if fence:
            cmd = next(g for g in fence.groups() if g)
        if not cmd:
            return {
                "text": "Tell me the exact command to run (in backticks, e.g. `ls -la` — nothing that touches the network or privileges).",
                "ctx": None,
            }
        return run_shell(cmd, config)

    # 5) Read a file
    if re.search(r"\bread\b", ml) and re.search(r"\b(file|contents?)\b", ml):
        q = re.search(r'[“"]([^”"]+)[”"]', message)
        named = None
        if q:
            named = q.group(1)
        else:
            fname = re.search(
                r"(\S+\.(?:txt|md|markdown|csv|tsv|json|xml|ya?ml|py|js|ts|html|css|log|bib|tex))",
                message,
                re.IGNORECASE,
            )
            if fname:
                named = fname.group(1).strip().strip(".,!?;:")
        if not named:
            return {
                "text": "Which file? Give me the name (e.g. read notes.txt) — I'll look in Desktop, Documents and Downloads.",
                "ctx": None,
            }
        # locate across roots (max depth 3)
        needle = named.strip().strip("`").lower()
        for root in roots:
            if root == DATA_DIR:
                continue
            try:
                for p in itertools.islice(root.rglob("*"), 4000):
                    if p.is_file() and (
                        p.name.lower() == needle or p.stem.lower() == needle
                    ):
                        return read_file(str(p), config)
            except Exception:
                continue
        return {
            "text": f"I couldn't find {needle!r} in your allowed folders. Put it in Desktop/Documents/Downloads, or tell me the full path.",
            "ctx": None,
        }

    # 6) List a folder
    if re.search(
        r"\b(list|show|see|check|what('| i)?s in|what is in|look at|peek|files?|folders?)\b",
        ml,
    ):
        root_name = next(
            (v for k, v in _ROOT_KEYS.items() if re.search(rf"\b{k}\b", ml)), None
        )
        target = dict(
            zip(
                ["Desktop", "Documents", "Downloads", ".", "."],
                [
                    str(Path.home() / "Desktop"),
                    str(Path.home() / "Documents"),
                    str(Path.home() / "Downloads"),
                    "~",
                    "~",
                ],
            )
        ).get(root_name or "", "~")
        return list_dir(target, config)

    # 7) Fallback: the overview
    front = list_apps()["text"]
    dls = list_dir("~/Downloads", config)["text"]
    return {"text": f"{front}\n\nQuick look at Downloads:\n{dls}", "ctx": None}
