# ARIA desktop shell

The desktop shell turns ARIA into a normal Mac app: no Terminal window, no
separate Vite server. Double-clicking **Study Buddy.app** launches
`backend/aria_window.py`, which starts the FastAPI backend as a child process
on `127.0.0.1`, waits for `/api/health`, then opens a native window at the
same URL. The backend serves both the API and the built web UI (single-server
mode), so there is no CORS setup and only one port to manage.

The shell also works without the `.app` bundle — the bundle is just a thin
launcher that runs the same Python file.

## Requirements

- macOS 13 or newer on Apple Silicon (the bundled Python wheels are arm64).
- Ollama installed and running (`https://ollama.com`), plus the models ARIA
  is configured to use. On a fresh install the defaults are:
  - `qwen3.5:4b` — normal chat and study
  - `qwen3.5:9b` — hard tasks and deep thinking
  - `qwen3-embedding:0.6b` — memory and retrieval embeddings
- The Python virtual environment at the repository root with
  `backend/requirements.txt` installed.
- A built frontend (see below). The shell checks for it before opening a
  blank window and shows the build command if it is missing.

Pull the models once:

```bash
ollama pull qwen3.5:4b
ollama pull qwen3.5:9b
ollama pull qwen3-embedding:0.6b
```

`~/.aria_data/config.json` is the source of truth after the first run. Change
models in **Admin → Models** (keys `model`, `hard_model`, `embedding_model`).
The desktop shell reads those same keys with safe fallbacks, and a missing
model is only a warning — it never blocks the app from opening.

## Build the frontend

From the repository root:

```bash
cd frontend
npm install        # first time only
npm run build
cd ..
```

This writes `frontend/dist/` (git-ignored). Rebuild whenever frontend source
changes. The desktop shell never runs `npm run build` for you: a silent
multi-minute build behind an empty window looked like a hang, so the error
window now tells you the exact command instead.

## Launch

Preferred: double-click **Study Buddy.app** in the repository root. Its
launcher resolves the repository from the bundle location and starts:

```bash
<repo>/.venv/bin/python <repo>/backend/aria_window.py
```

Directly, from the repository root:

```bash
.venv/bin/python backend/aria_window.py
```

Startup sequence:

1. Extends `PATH` for Finder-launched apps, checks Ollama, and starts
   `ollama serve` if it is installed but not running.
2. Warns (does not block) if configured models are not pulled yet.
3. Checks `frontend/dist/index.html`; shows a setup error if it is missing.
4. Picks a port and starts uvicorn as a child process with
   `ARIA_SERVE_UI=1`, logging the child's output to
   `~/.aria_data/aria-server.log`.
5. Waits for `/api/health`, opens the window, and starts a watchdog that
   reports a sidecar crash inside the window.
6. Closing the window stops only the sidecar it started. If the app reused an
   already-running ARIA server (for example `./start.sh`), that server is left
   alone.

### Ports

`ARIA_PORT` (or the legacy `ARIA_BACKEND_PORT`) sets the preferred port;
default `8000`. The shell reuses an existing server only when it answers the
health check **and** serves HTML at `/`. A stale API-only server keeps its
port, and the app starts its own sidecar on the next free port. If the whole
range is busy, an in-window error explains the conflict.

## `ARIA_SERVE_UI`

`ARIA_SERVE_UI=1` is the single-server switch. When it is set, `backend/main.py`:

- mounts `frontend/dist/assets` at `/assets`;
- serves files that exist under `frontend/dist`;
- falls back to `frontend/dist/index.html` for client-side routes such as
  `/study/plan`;
- keeps `/api/*`, `/docs`, `/redoc`, and `/openapi.json` out of the SPA
  fallback (unknown API paths stay JSON `404`);
- logs a warning and skips UI serving if `frontend/dist` is missing — it never
  crashes boot.

The flag is **off by default**. Development with `npm run dev` on port 5173
is unchanged, and CI/API tests keep their original 404 behaviour. The desktop
shell sets `ARIA_SERVE_UI=1` for its sidecar automatically; you only need to
set it when running uvicorn by hand:

```bash
cd backend
ARIA_SERVE_UI=1 ../.venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

Caddy deployments (`deploy/Caddyfile`) continue to serve `frontend/dist`
themselves and do not need this flag.

## Headless check

No window, no model warmup, no real inference. This is safe to run while
another ARIA instance is using port 8000:

```bash
ARIA_WINDOW_TEST=1 ARIA_PORT=8091 .venv/bin/python backend/aria_window.py
```

Expected output:

```text
window-test: port=8091 own=True healthy
```

The process exits `0` for a healthy sidecar and `1` otherwise. In headless
mode the shell also sets `ARIA_WARM_EMBED=0` for the child so it does not load
an embedding model. You can set `ARIA_WARM_EMBED=0` yourself when starting
uvicorn if you need a boot without inference.

## Diagnostics report

For a support session or CI smoke test, print a secret-free JSON snapshot
without opening a window or starting Ollama:

```bash
ARIA_WINDOW_REPORT=1 .venv/bin/python backend/aria_window.py
```

It reports the architecture, macOS/Python versions, target port, whether
`frontend/dist/index.html` exists, the app bundle's identifier/version and
codesign status, configured vs installed models, Ollama reachability, and the
size/existence of both logs. It exits `0` when the UI build and app bundle are
present. The output contains no tokens, passwords or env-file contents.

Run the normal headless health check separately (above) to actually start and
stop a sidecar.

## Rebuild the app bundle

The bundle is generated and git-ignored; its launcher, `Info.plist` and icon
are tracked under `packaging/desktop/`. Recreate it after changing those files
or if it is missing:

```bash
scripts/build_desktop_app.sh
scripts/desktop_sign.sh
```

The script checks for `frontend/dist/index.html`, builds
`Study Buddy.app/Contents/{Info.plist,MacOS/StudyBuddy,Resources/StudyBuddy.icns}`
from the tracked sources, and never writes a Python runtime into the bundle.
Clean clones therefore do not need a checked-in binary bundle.

## Signing and notarization

The thin `Study Buddy.app` can be ad-hoc signed locally with no Apple account:

```bash
scripts/desktop_sign.sh
ARIA_WINDOW_REPORT=1 .venv/bin/python backend/aria_window.py  # bundle.signed=true
```

The script clears Finder/quarantine metadata that makes codesign fail with
“resource fork, Finder information, or similar detritus”, signs the bundle,
and verifies it. Ad-hoc signing is for this Mac only: it is **not** notarized
and cannot be distributed to another Mac without a Gatekeeper override.

Distribution requires an Apple Developer ID certificate and a stored
`notarytool` keychain profile (external credentials, never committed):

```bash
xcrun notarytool store-credentials aria-notary \
  --apple-id "$APPLE_ID" --team-id "$TEAM_ID" --password "$APP_SPECIFIC_PASSWORD"
scripts/desktop_sign.sh \
  --identity "Developer ID Application: Your Name (TEAMID)" \
  --notarize --profile aria-notary
```

The script adds the hardened runtime and timestamp, submits a temporary zip,
staples the ticket, and runs `spctl`. Without the certificate/profile this step
correctly remains blocked rather than being faked.

## Logs and data

All runtime data stays in `~/.aria_data/` (override with `ARIA_DATA_DIR`):

- `aria-app.log` — launcher phases, port choice, model warnings. Rotated to
  `aria-app.log.1` when it reaches 2 MB (one previous file is kept).
- `aria-server.log` — stdout/stderr from the uvicorn sidecar.
- `aria.log` — application log with request IDs.

Use **Settings → Send logs** in the UI, or attach these files to a bug report.

## Troubleshooting

**"ARIA's web UI hasn't been built yet."**
Run `cd frontend && npm run build` from the repository root, then reopen the
app. If `npm` is missing, install Node.js first.

**"Ollama needed."**
Install Ollama from `https://ollama.com`, open it once, then reopen ARIA. The
launcher can start `ollama serve`, but it cannot install the app.

**Models missing warning.**
The window still opens. Run `ollama pull <model>` for each warning, or pick
installed models in **Admin → Models**. Names must match `ollama list`
exactly. The check reads `~/.aria_data/config.json`; a missing or corrupt
config falls back to the defaults above.

**"Ports busy."**
Another program owns the ports near 8000. Find it with:

```bash
lsof -nP -iTCP:8000 -sTCP:LISTEN
```

Quit that program, or start ARIA on a different port with
`ARIA_PORT=8010 .venv/bin/python backend/aria_window.py`.

**Backend didn't start.**
Read `~/.aria_data/aria-server.log` and `~/.aria_data/aria-app.log`. Common
causes are missing Python packages in the root virtual environment, a broken
`frontend/dist`, or an Ollama crash during warmup.

**macOS permissions.**
- Microphone: macOS asks the first time voice input is used. If it was denied,
  re-enable it under **System Settings → Privacy & Security → Microphone**.
- Computer-use tools need **Screen Recording** and **Accessibility** for the
  app that launched ARIA (Study Buddy.app, or Terminal when running the script
  directly). Grant them in **Privacy & Security**, then relaunch.
- If the bundle was copied from another Mac and macOS blocks it, clear the
  quarantine flag:
  `xattr -dr com.apple.quarantine "Study Buddy.app"`.
- Do not run the app under Rosetta. The launcher forces `arch -arm64` because
  the virtual environment's compiled wheels are arm64-only.

**Native window does not appear.**
Run the headless check above. If it reports `healthy`, the backend is fine and
the problem is in the window layer; capture `aria-app.log` before retrying.
