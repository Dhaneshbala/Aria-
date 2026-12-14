# Online safety and load control

ARIA's public profile is a **separate backend process** on `127.0.0.1:8001`
with its own data directory. The local app on `:8000` is never exposed
through the tunnel.

## Why loopback checks are not enough

ngrok (and any local tunnel) terminates on this Mac and forwards to
`127.0.0.1`. From the backend's point of view, every public request looks like
a local caller: `request.client.host` is loopback. The agent router's loopback
exemptions would therefore allow file/shell calls if the online process were
the same process as the local app.

The online profile uses an **environment boundary**, not an IP boundary. The
launcher exports these before starting uvicorn:

| Variable | Effect |
| --- | --- |
| `ARIA_LOCAL_TOOLS=0` | Hard-disables every local-tool/operator surface: `/api/computer*`, `/api/agent*` (including `/api/agent-tasks`), `/api/intelligence/agents*`, `/api/system*`, and `/api/backup*`. |
| `ARIA_COMPUTER_DISABLED=1` | Disables file/browser/computer context in the orchestrator even for in-process callers. |
| `ARIA_COMPUTER_USE_DISABLED=1` | Disables pointer/keyboard/app-focus actions. |
| `ARIA_SERVE_UI=1` | Serves the built SPA during dev; required by the desktop shell, optional on the online instance. |

The guard is registered **before** CORS so its JSON `403` keeps CORS headers.
It runs per request, so no restart is needed for tests, but production should
restart after changing the env file.

## Defence in depth

1. **HTTP middleware** — `services/online_guard.py` rejects blocked paths with
   `403 {"detail": "Local tools are disabled on this instance."}` before the
   router runs.
2. **Orchestrator** — `computer_allowed()` is checked before every browser or
   computer branch. When local tools are off, the model is also given an
   explicit "online instance, no computer/files/shell" system note, so it does
   not pretend to have done a local action.
3. **Service guards** — `computer_service` and `computer_use_service` also
   check the environment, so a future code path that forgets the orchestrator
   gate still cannot act.
4. **Config is not authoritative online** — even if an admin toggles
   `computer_access_enabled` or `computer_use_enabled` in the online instance,
   the environment flags win. The flags cannot be overridden from the UI.

Background agents (`/agents`, `/api/agent-tasks`, `/api/agent`) are local-only
and are blocked on the online instance. System diagnostics and backup
list/download/restore (`/api/system*`, `/api/backup*`) are also blocked:
they expose machine paths, logs and archives. Use `bin/aria-online backup`
on the Mac instead. Online users get chat + study tools first; the queue is
not exposed publicly.

## Per-account chat quotas

Set in the online env file:

```bash
ARIA_CHAT_HOURLY_QUOTA=30
ARIA_CHAT_DAILY_QUOTA=100
```

- Sliding windows, keyed by the authenticated username.
- Counts persist in `$ARIA_DATA_DIR/chat_quota.json` across restarts.
- Signup throttling is also persistent (`$ARIA_DATA_DIR/signup_claims.json`),
  so restarting the launcher does not reset an abuser's hourly window.
- Unset or `0` disables a window; the local app leaves both unset.
- Exceeding a window returns HTTP `429` with `Retry-After` and a clear message.
- A corrupt/unwritable quota file **fails open** and logs a warning: a storage
  bug must not lock a student out of studying.
- Each accepted chat request consumes one slot, including generations that
  later fail or are cancelled. Tune the limits for your model speed.

## One generation at a time

```bash
ARIA_ONLINE_MAX_CONCURRENT=1
ARIA_ONLINE_QUEUE_WAIT=10
```

- The cap is a global async semaphore inside the single uvicorn worker.
- Requests wait up to `ARIA_ONLINE_QUEUE_WAIT` seconds, then get `429` with
  `Retry-After` instead of queueing forever.
- The slot is held for the whole SSE stream and released on completion,
  client disconnect, cancellation and exceptions (with a background-task
  fallback).
- Unset/`0` makes this a no-op, so the local app is unchanged.
- Do **not** run multiple uvicorn workers with this cap: each worker would
  have its own semaphore.

## Signup protection

Open registration should always run behind Cloudflare Turnstile plus the
per-IP signup throttle (`ARIA_SIGNUP_HOURLY_LIMIT`, default 3). The launcher
refuses to start when registration is open without both Turnstile keys.

## Verification

`bin/aria-online doctor` runs these checks without printing secrets: env
permissions, safety flags, Turnstile configuration, DB integrity, superadmin
presence, local/public health, blocked routes, disk space and backup
freshness.

With the online instance running:

```bash
curl -i http://127.0.0.1:8001/api/computer/status
# HTTP/1.1 403 Forbidden
# {"detail":"Local tools are disabled on this instance."}

curl -i http://127.0.0.1:8001/api/agent-tasks
curl -i -X POST http://127.0.0.1:8001/api/intelligence/agents/summarise-folder
curl -i http://127.0.0.1:8001/api/system/health
curl -i http://127.0.0.1:8001/api/backup/list
# same 403

curl -s http://127.0.0.1:8001/api/health   # 200
```

In the online chat, ask "take a screenshot of my Mac" — ARIA must say this
online instance cannot access the local computer, not claim success.

Check quotas by sending messages until the hourly/daily limit is reached; the
response should be `429` with `Retry-After`. Restart the online process and
confirm the count survived (quota file), while the local `:8000` app remains
unaffected because its env file does not set these variables.

## Kill switches

- **Stop public access:** `bin/aria-online stop` (stops the online uvicorn and
  ngrok; local `:8000` keeps running).
- **Close registration:** set `ARIA_OPEN_REGISTRATION=0` and restart the
  online instance; accounts can still log in.
- **Disable computer use everywhere:** keep `ARIA_LOCAL_TOOLS=0` in the online
  env; for the local app, set `computer_use_enabled: false` and clear the
  allowlist in Admin → Features, or stop the local backend.
- **Panic (local):** `POST /api/computer/use/panic` revokes all grants and
  stops accepting new ones until re-granted.

## Known limits

- One local model on a 16 GB M4: a live chat and a background agent compete
  for the same RAM. Background agents are deliberately not public.
- Per-IP limits behind ngrok depend on trusted proxy headers. The launcher
  binds uvicorn with `--proxy-headers --forwarded-allow-ips=127.0.0.1`; do not
  expose uvicorn directly to the LAN.
- The online instance shares the same Ollama daemon as the local app. Do not
  expose port `11434`.
