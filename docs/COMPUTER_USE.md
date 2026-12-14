<!-- cspell:ignore screencapture loginwindow pydantic dialogs pyobjc -->

# Computer Use (macOS pointer + keyboard)

ARIA's computer-use layer is the "hands" half of the Mac integration: it can
move the pointer, click, drag, scroll, type text, press key combinations and
focus apps. It is deliberately stricter than the existing file/browser/shell
computer access (`services/computer_service.py`).

The implementation lives in `backend/services/computer_use_service.py`, with
REST endpoints in `backend/routers/computer.py` under `/api/computer/use/*`.

## Two gates (why both exist)

Every action must pass **both** gates, server-side, in this order:

1. **Operator switch** — `computer_use_enabled` in the config (default
   `false`). This says "this installation is ever allowed to control apps".
2. **Expiring session grant** — scope `computer_use`, issued by
   `POST /api/computer/grant` (the in-chat Allow card). This says "this
   person, right now, for the next N minutes".

They are independent on purpose:

- A browser page, document, or model output cannot turn on the operator
  switch. Only the operator/admin config can.
- A stale session cannot keep control after the operator switches the
  feature off.
- Grants expire on their own (5–240 minutes, capped) and are never renewed
  automatically.

A third layer, the **app allowlist**, is checked after the gates. An empty
allowlist means *deny everything*, even with both gates open.

## macOS permissions (one-time, granted by the human)

ARIA never triggers a macOS permission prompt. `status` uses only read-only
preflight calls (`AXIsProcessTrusted()` and
`CGPreflightScreenCaptureAccess()`), and every event API is skipped when the
gates are closed.

Grant permissions to **the app that hosts the ARIA backend process**:

- Running `./start.sh` from Terminal/iTerm → grant **Terminal** or **iTerm**.
- Running a packaged ARIA.app → grant **ARIA**.

### Accessibility (required for pointer/keyboard)

1. Open **System Settings → Privacy & Security → Accessibility**.
2. Add and enable the host app (Terminal/iTerm/ARIA).
3. Quit and reopen the host app so the process picks up the permission.

Without it, macOS silently ignores synthetic events.

### Screen Recording (required for screenshots)

1. Open **System Settings → Privacy & Security → Screen Recording**.
2. Add and enable the same host app.
3. Restart the host app.

The existing screenshot path uses `screencapture -x`; a denial returns
friendly instructions rather than a crash.

`GET /api/computer/use/status` reports both permissions plus whether PyObjC is
installed (`available`). Missing PyObjC is reported as `available: false`; the
backend keeps running and actions return HTTP 503.

## Configuration / allowlist

Both keys are part of `DEFAULT_CONFIG` and are saved through the normal admin
config merge (`POST /api/admin/config`):

```json
{
  "computer_use_enabled": true,
  "computer_use_allow_apps": [
    "com.apple.Safari",
    "com.apple.Notes",
    "com.microsoft.Word"
  ]
}
```

- `computer_use_allow_apps` accepts bundle IDs **or** localized app names
  (e.g. `"Safari"`). Names are resolved to bundle IDs through LaunchServices.
- The default `[]` denies every action.
- Unresolvable entries are ignored for control and reported in
  `status.allowlist.unresolved`; if **none** resolve, all actions are denied.
- Prefer bundle IDs: names change with system language and can be ambiguous.
- `loginwindow` and `SecurityAgent` are denied even if someone adds them to
  the allowlist.
- Terminal and iTerm are high risk: they are only usable when explicitly
  present in the allowlist (by bundle ID or name). Do not add them unless the
  user truly wants ARIA to run/shell into anything.

Example setup in local mode:

```bash
curl -s -X POST http://127.0.0.1:8000/api/admin/config \
  -H 'Content-Type: application/json' \
  -d '{"computer_use_enabled": true,
       "computer_use_allow_apps": ["com.apple.Safari", "com.apple.Notes"]}'
```

In accounts mode, admin/operator endpoints additionally need a bearer session
token and a fresh admin step-up. The grant endpoints remain self-serve for a
signed-in user.

### Admin panel

**Admin → Features → Computer Use** exposes the operator switch, a one-app-per-
line allowlist editor, live PyObjC/Accessibility/Screen Recording status, the
frontmost app, unresolved allowlist entries, the sliding rate-limit counter,
and **Revoke session now** (the panic switch). The panel is local/operator only;
the online deployment hard-blocks `/api/system*`, `/api/backup*` and the
computer-use action routes. The allowlist textarea accepts comma or newline
separators and is saved with **Save Settings**; the operator switch defaults to
off when the key is absent.

## Grant, status, panic

### Grant (scope `computer_use`)

The existing grant endpoint was extended rather than adding a second grant
vocabulary. Granting `computer_use` does **not** grant file or shell access.

```bash
curl -s -X POST http://127.0.0.1:8000/api/computer/grant \
  -H 'Content-Type: application/json' \
  -d '{"scope":"computer_use","minutes":120}'
```

Granting requires `computer_use_enabled` to already be true. Grants are
in-memory, per backend process, and expire.

### Status

```bash
curl -s http://127.0.0.1:8000/api/computer/use/status
```

Returns shell-safe JSON like:

```json
{
  "ok": true,
  "available": true,
  "scope": "computer_use",
  "enabled": true,
  "grant_active": true,
  "grants": {"computer_use": {"by": "local-owner", "seconds_left": 7180}},
  "permissions": {"accessibility": true, "screen_recording": true},
  "frontmost": {"name": "Safari", "bundle_id": "com.apple.Safari", "pid": 39180},
  "allowlist": {
    "configured": ["com.apple.Safari"],
    "resolved": ["com.apple.Safari"],
    "unresolved": []
  },
  "rate_limit": {"limit": 20, "window_seconds": 10.0, "used": 0},
  "audit_file": "/Users/you/.aria_data/computer_use_audit.jsonl"
}
```

`status` does not require either gate (it is read-only), so it is safe to use
for setup diagnostics. In accounts mode it is still an operator endpoint.

### Panic switch

```bash
curl -s -X POST http://127.0.0.1:8000/api/computer/use/panic
```

This revokes the `computer_use` session grant immediately and returns a
snapshot (`revoked`, `was_active`, remaining grants). It intentionally does
not change `computer_use_enabled`, the allowlist, or the ordinary
`computer`/`computer_shell` grants. To keep ARIA's hands off for good:

1. `POST /api/computer/use/panic` (immediate).
2. Set `computer_use_enabled: false` in Admin → Features / config (durable).
3. Clear `computer_use_allow_apps` to `[]` for belt-and-braces.
4. Optionally remove Accessibility/Screen Recording from the host app in
   System Settings.

The frontend equivalent is `panicComputerUse()` in
`frontend/src/services/api.js`.

## Actions API

All actions go through:

```http
POST /api/computer/use/action
Content-Type: application/json
```

The body is a pydantic **discriminated union** keyed by `type`. Successful
responses are `{"ok": true, ...}`. Errors are HTTP 400 (bad input), 403
(closed gate / allowlist / destructive shortcut / rate limit), 503 (PyObjC
missing), 504 (focus timeout), 422 (schema validation).

### click / move

```json
{"type":"click","x":420,"y":260,"button":"left","double":false}
{"type":"click","x":420,"y":260,"button":"right","double":true,"app":"com.apple.Safari"}
{"type":"move","x":420,"y":260}
```

`app` is optional but recommended: if present, the frontmost bundle ID must
match it *and* be allowlisted. Without it, the current frontmost app must be
allowlisted. Coordinates are global screen points and must be inside the main
display's bounds.

### drag / scroll

```json
{"type":"drag","x1":100,"y1":200,"x2":500,"y2":600}
{"type":"scroll","dy":-3}
{"type":"scroll","dy":0,"dx":2}
```

Scroll is capped at ±100 lines per action.

### type / key

```json
{"type":"type","text":"Hello from ARIA","app":"com.apple.Safari"}
{"type":"key","key":"s","modifiers":["cmd"],"app":"com.apple.Safari"}
```

- `type` accepts up to 2,000 characters per action and posts Unicode keyboard
  events in short chunks. Split longer text into several actions.
- `key` modifiers: `cmd`/`command`, `ctrl`/`control`, `opt`/`option`/`alt`,
  `shift`, `fn`. Keys include letters, digits, punctuation, `enter`, `tab`,
  `space`, `esc`, `delete`, arrows, `home`/`end`, `pageup`/`pagedown`, `f1`–`f12`.
- Destructive system shortcuts are blocked regardless of gates:
  `cmd+ctrl+q` (lock), `cmd+shift+q` (log out), `cmd+opt+shift+q`,
  `cmd+opt+esc` (force quit), `cmd+shift+delete` (empty Trash),
  `cmd+ctrl+power` (force restart).

### focus / list / frontmost

```json
{"type":"focus","app":"com.apple.Safari"}
{"type":"list_apps"}
{"type":"frontmost"}
```

`focus` only targets an allowlisted, already-running app. It activates the
app and waits up to 5 seconds for it to become frontmost. `list_apps` and
`frontmost` are read-only diagnostics; with an empty allowlist they still
require a non-empty (resolvable) allowlist because they are part of this
gated action surface, but they do not type/click.

### screenshot

```json
{"type":"screenshot"}
```

Reuses `computer_service.screenshot()` after the gates and allowlist check
(frontmost must be allowlisted). Needs Screen Recording; on denial it returns
the existing friendly message rather than an image.

### status

```json
{"type":"status"}
```

Same payload as `GET /api/computer/use/status` (does not require a grant).

## Safety rails (all independent of the gates)

- **App allowlist** checked before any event is created; expected `app` must
  match the frontmost bundle ID. System apps are never controllable.
- **Coordinate bounds** validated against `CGDisplayBounds` for every point.
- **Text cap** 2,000 characters per `type` action.
- **Rate limit** 20 actions per rolling 10 seconds (module-wide, in-memory).
- **Destructive shortcut ban** before key events are posted.
- **Action timeout** 25 seconds for relevant work (focus waits up to 5s;
  screenshots keep the existing 12s capture timeout).
- **No permission prompts**: only read-only preflight checks are called.
- **Audit trail**: one JSONL line per attempt, success or failure.

## Audit log

Location: `ARIA_DATA_DIR/computer_use_audit.jsonl`
(default `~/.aria_data/computer_use_audit.jsonl`).

Each line is JSON with:

```json
{
  "ts": "2026-12-14T02:31:07.123+00:00",
  "action": "type",
  "target_app": "com.apple.Safari",
  "params": {"length": 42, "preview": "Hello from ARIA, this is a…"},
  "result": "ok",
  "ok": true,
  "actor": "local-owner",
  "duration_ms": 18
}
```

Typed text is **never stored in full**: only its length and a 24-character
preview are written. Coordinates, button, modifiers, key and target app are
recorded because they are needed to understand what happened. Errors include
a truncated error message.

Rotation is size-based: at 2 MB the current file is moved to
`computer_use_audit.jsonl.1` (replacing any previous `.1`) and a new file
starts. Audit write failures log a warning and never break the action.

## Security model and risks

This is real control of the logged-in user's session, not a sandbox.

- **Prompt injection**: screen contents, web pages, emails and documents can
  contain instructions aimed at the model. A model that can click/type may
  follow them. The allowlist limits *where* it can act, but not *what* it
  does inside an allowed app. Treat all on-screen text as untrusted input.
- **Password managers / authentication prompts**: never allowlist password
  managers, Keychain, SecurityAgent, or banking apps. macOS password prompts
  are system apps and are denied, but a password manager inside an allowed
  app is still dangerous. ARIA should not be used to type passwords or 2FA
  codes.
- **Terminal / iTerm**: allowing these effectively grants shell execution
  beyond the existing `computer_shell` safeguards and can bypass its
  command banlist. Keep them off the allowlist unless specifically required.
- **Destructive UI**: the shortcut ban list is not exhaustive. Delete
  buttons, "Empty Trash" dialogs, send buttons, purchases and account
  settings are all clickable inside an allowed app.
- **Audit limits**: JSONL is local, append-only by convention, and not
  tamper-proof. The preview can still reveal the first few characters of
  something sensitive; avoid typing secrets entirely.
- **Permissions are broad**: macOS Accessibility applies to the host process,
  not to ARIA's allowlist. The allowlist and gates are enforced by ARIA's
  code; a bug or a different process with the same permission could do more.
- **In-flight actions**: panic revokes the grant for future actions. An event
  already handed to macOS cannot be recalled.
- **Local mode**: with `ARIA_AUTH_MODE=local`, anyone who can call the local
  API can use whatever the operator enabled. Keep the backend bound to
  localhost and use accounts mode for shared machines.

Recommended posture: leave `computer_use_enabled` off until needed, allowlist
the smallest possible set of non-sensitive apps, grant short sessions, watch
the chat/audit while ARIA works, and panic/disable when done.

## Troubleshooting

- `available: false` → install `pyobjc-framework-Cocoa`,
  `pyobjc-framework-Quartz`, `pyobjc-framework-ApplicationServices` and
  restart the backend.
- `permissions.accessibility: false` → add the host app under Accessibility
  and restart it.
- `permissions.screen_recording: false` → add the host app under Screen
  Recording and restart it.
- `403 ... not allowlisted` → add the app's bundle ID to
  `computer_use_allow_apps`, then grant a new session if needed.
- `403 ... no active ... grant` → call `/api/computer/grant` with scope
  `computer_use` (or tap Allow in the chat).
- `403 ... destructive` → use the app's own menu/shortcut deliberately; the
  system-level shortcut is permanently blocked.
- `504 ... did not become frontmost` → the app may be minimised, on another
  Space, or showing a modal. Focus it manually and retry.
