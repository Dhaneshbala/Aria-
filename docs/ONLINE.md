<!-- cspell:ignore authtoken caffeinate dimsu pmset bootout siteverify tunneled yourname -->
# ARIA Online — public pilot on this Mac (ngrok + Turnstile)

This is the **separate online instance**: accounts mode, its own data
directory, Cloudflare Turnstile on public sign-up, and an ngrok tunnel.
The local family app on **127.0.0.1:8000** keeps running exactly as it
does today and is never exposed by this profile.

```
student browser
   │  HTTPS (ngrok)
   ▼
ngrok static domain ──► 127.0.0.1:8001 (uvicorn, loopback only)
                           │  accounts mode · Turnstile · signup throttle
                           ▼
                     ~/.aria_data_online (separate SQLite + per-user files)
```

## Security posture (read this first)

- **Online instance only.** The launcher binds `127.0.0.1:8001`; it
  refuses port 8000, so the local app and its data are not reachable
  through the tunnel.
- **Accounts mode is mandatory.** Every `/api` call except health, auth
  config, register and login needs a session. Public sign-ups are always
  students.
- **Email-first student sign-up.** Registration requires a normalized
  email (max 254 characters, must contain `@`); students can sign in with
  that email or their generated username. Email ownership verification
  and password reset are not implemented yet, so treat the email as a
  login identifier, not a trusted recovery channel.
- **Local tools are disabled** by the launcher's environment
  (`ARIA_LOCAL_TOOLS=0`, `ARIA_COMPUTER_DISABLED=1`,
  `ARIA_COMPUTER_USE_DISABLED=1`). The desktop computer-use stream
  enforces its own hard-off switch; tunneled requests must never reach
  the Mac's shell, files, screen or terminal.
- **Bot protection is fail-closed.** When Turnstile is configured, a
  missing/invalid token is rejected, and a Cloudflare outage returns a
  clear `503` — ARIA never silently accepts an unverified sign-up.
- **Sign-up throttling** limits completed registrations per client IP per
  hour (`ARIA_SIGNUP_HOURLY_LIMIT`, template value `3`). Exceeding it
  returns `429` with `Retry-After`; the window persists across launcher
  restarts in `$ARIA_DATA_DIR/signup_claims.json`.
- **Secrets stay outside git.** All live settings live in
  `~/.aria_online.env` (mode 600). No keys belong in this repo or in the
  launchd plist.

## 1. Prerequisites (one-time, browser + adult)

### ngrok static domain

1. Create a free account at <https://dashboard.ngrok.com>.
2. **Domains** → claim the free static domain, e.g.
   `aria-yourname.ngrok-free.app`.
3. Copy the authtoken from **Getting started → Your Authtoken**, then
   either:
   - run `ngrok config add-authtoken <TOKEN>` once, or
   - put `NGROK_AUTHTOKEN=<TOKEN>` in `~/.aria_online.env`.
4. Install ngrok if needed (`brew install ngrok/ngrok/ngrok`) so the
   command is on `PATH`.

The free plan shows a one-time browser interstitial ("You are about to
visit…") per visitor; that is normal and not an ARIA error. Click **Visit
Site** to continue.

### Cloudflare Turnstile

1. Cloudflare dashboard → **Turnstile** → **Add site**.
2. Widget name: anything (`ARIA online`).
3. **Hostname:** the ngrok host **without** `https://`, exactly as
   claimed above (`aria-yourname.ngrok-free.app`). Add `localhost` only
   if you also want to test the widget locally; production sign-up needs
   the ngrok host.
4. Widget mode: **Managed** is fine. Copy the **Site Key** and **Secret
   Key**.
5. Put both in `~/.aria_online.env`. The launcher refuses to start with
   open registration when either key is missing or looks truncated.
6. If the ngrok domain ever changes, update the Turnstile hostname and
   the env file together.

Cloudflare's always-pass test keys work for a dry run, but do not use
them for a real pilot: they accept every bot.

### Local runtime

- Ollama must be running with the configured models (`ollama serve`;
  the online profile uses `OLLAMA_URL=http://127.0.0.1:11434`).
- Build the frontend once, because the online instance serves it from
  the same origin (`ARIA_SERVE_UI=1`):

  ```bash
  cd frontend && npm run build
  ```

- The repo venv is `../.venv` relative to `backend/` (override with
  `ARIA_PYTHON` if yours lives elsewhere).

## 2. Configure the env file

```bash
cd /Users/Dhanesh/Projects/ARIA/aria-2
cp deploy/online.env.example ~/.aria_online.env
chmod 600 ~/.aria_online.env
$EDITOR ~/.aria_online.env
```

Fill in at least:

| Variable | Purpose |
|---|---|
| `ARIA_DATA_DIR` | Separate data dir (default `~/.aria_data_online`) |
| `ARIA_AUTH_MODE=accounts` | Required for the online instance |
| `ARIA_OPEN_REGISTRATION` | `1` while the pilot signs up, `0` to close |
| `TURNSTILE_SITE_KEY` / `TURNSTILE_SECRET_KEY` | Bot protection (required while registration is open) |
| `NGROK_DOMAIN` | Static domain host only, e.g. `aria-yourname.ngrok-free.app` |
| `NGROK_AUTHTOKEN` | Optional if `ngrok config add-authtoken` was used |
| `ARIA_ONLINE_ADMIN_USER` | First admin username (default `admin`) |
| `ARIA_ONLINE_ADMIN_PASSWORD` | Strong first-run password (never printed) |
| `ARIA_SIGNUP_HOURLY_LIMIT` | Registrations per IP per hour (`3` in the template) |
| `ARIA_CHAT_HOURLY_QUOTA` / `ARIA_CHAT_DAILY_QUOTA` | Load control |

The template also pins `ARIA_ONLINE_PORT=8001`, `ARIA_SERVE_UI=1` and the
local-tool hard-off flags. The launcher forces the safety flags even if
they are missing.

## 3. First admin

The launcher bootstraps the online admin before uvicorn starts, using the
same accounts core as `backend/tools/superadmin.py`:

- new username + strong password (`10+` characters, letters and digits)
  → creates a **superadmin**;
- an active admin/superadmin with that username already exists → no-op
  (safe re-runs; the env password is not applied to an existing account);
- the username exists as a student, or is suspended/deleted → refuses
  instead of silently promoting it — choose another
  `ARIA_ONLINE_ADMIN_USER`;
- missing/weak password for a new admin → refuses and the instance does
  not start;
- the password is never printed or logged.

To change an existing admin's password later, use the established CLI:

```bash
cd backend && ../.venv/bin/python -m tools.superadmin <username>
```

## 4. Start, stop, status

```bash
bin/aria-online start              # default; starts backend + ngrok + caffeinate
bin/aria-online start --no-tunnel  # loopback only (local smoke test)
bin/aria-online status
bin/aria-online doctor             # non-secret safety/health checklist
bin/aria-online backup             # private offline snapshot (safe while running)
bin/aria-online stop
```

With another env file:

```bash
bin/aria-online start --env /path/to/aria-online.env
```

What `start` does:

1. validates the env file, accounts mode, port, Turnstile/ngrok settings,
   the frontend build and the venv;
2. refuses port 8000 and an already-occupied 8001;
3. bootstraps the admin idempotently;
4. starts `caffeinate -dimsu` (Mac stays awake);
5. starts uvicorn on `127.0.0.1:8001` with
   `--proxy-headers --forwarded-allow-ips=127.0.0.1`, so the real client
   IP arrives from ngrok rather than an untrusted `X-Forwarded-For`;
6. waits for `/api/health`, starts ngrok unless `--no-tunnel`, and prints
   the public URL;
7. writes `pids/` and `logs/` under the online data dir and cleans up
   every child on `INT`/`TERM`.

Logs: `~/.aria_data_online/logs/backend.log` and `ngrok.log`.

## 5. Kill switch — close public sign-up

Two independent brakes:

1. **Stop accepting new accounts** — edit `~/.aria_online.env`:

   ```bash
   ARIA_OPEN_REGISTRATION=0
   ```

   then restart (`bin/aria-online stop && bin/aria-online start`). New
   registrations get `403`; existing students keep working. (The page
   still shows the register tab, but the server refuses every attempt.)
2. **Take the whole instance offline** — `bin/aria-online stop`.

You can also close registration first, verify students are in, then stop
the tunnel. The local app on :8000 is unaffected throughout.

## 6. Mac-awake behaviour

`caffeinate -dimsu` prevents idle, disk and system sleep while the
launcher runs. It does **not** override a manually closed lid or a
forced sleep; on battery, macOS may still suspend. For a pilot:

- keep the Mac on power;
- allow "Prevent automatic sleeping when the display is off" in
  **System Settings → Energy** (or use `sudo pmset -a sleep 0` carefully);
- expect the tunnel to drop if the Mac sleeps or the network changes.

`caffeinate` is stopped automatically by `bin/aria-online stop` or
`Ctrl+C`.

## 7. Run it at login (launchd)

`deploy/com.aria.online.plist.example` is a template — no secrets inside.

```bash
cp deploy/com.aria.online.plist.example ~/Library/LaunchAgents/com.aria.online.plist
$EDITOR ~/Library/LaunchAgents/com.aria.online.plist   # replace YOUR_USERNAME paths
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.aria.online.plist
launchctl kickstart -k gui/$(id -u)/com.aria.online
```

`KeepAlive` restarts the launcher after a crash. To unload it:

```bash
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.aria.online.plist
```

Use `bin/aria-online status` for health. Stop the service through
launchd before editing the env file, otherwise `KeepAlive` restarts the
old configuration.

## 8. Troubleshooting

| Symptom | Meaning / fix |
|---|---|
| `503 Human verification is temporarily unavailable` | Cloudflare siteverify was unreachable or answered badly. ARIA fails closed; try again. Check outbound internet/DNS. |
| `400 Human verification failed` | Token missing, expired or reused. Refresh the page and complete the widget again. Tokens are single-use. |
| `429 Too many sign-ups from this address` | Per-IP hourly limit reached; wait for `Retry-After` seconds or raise `ARIA_SIGNUP_HOURLY_LIMIT`. |
| Widget does not appear | You are on the **Sign in** tab (it renders only on **New account**), `TURNSTILE_SITE_KEY` is empty, or the backend is unreachable. Check `/api/auth/config`. |
| Widget never loads | Script blocked offline/firewall. The page shows a clear error and the **Sign in** tab still works. |
| `backend did not become healthy within 60s` | Read `~/.aria_data_online/logs/backend.log` (Ollama down, port conflict, bad env). |
| ngrok exits immediately | Check `ngrok.log`: wrong/absent authtoken, domain already reserved, or the wrong static host. |
| Port 8001 already in use | Another online instance or process is running. `bin/aria-online status`, stop it, or free the port. |
| Visitors see a Cloudflare/ngrok warning page | The free ngrok interstitial; click **Visit Site**. |
| Turnstile rejects the ngrok host | The widget hostname must exactly match `NGROK_DOMAIN` (no scheme, no path). |

## 9. Data, backups and boundaries

- The online instance stores everything under `~/.aria_data_online`
  (SQLite `app.db`, per-user folders, logs, pid files). The local
  `~/.aria_data` is a different directory and is not migrated or shared.
- Back up the online data dir with `bin/aria-online backup`. It uses
  SQLite's online backup API, so it is safe while the backend is running;
  the archive goes to `~/.aria_backups/online` by default with mode `600`,
  a SHA-256 sidecar, and ten-archive retention. `/api/backup*` and
  `/api/system*` are blocked through the tunnel; restore is an offline
  operator action. The archive contains accounts and student data, so keep
  it private.
- Never commit `~/.aria_online.env`, ngrok tokens, Turnstile secrets or
  the online data dir.
- The tunnel exposes only the online instance. Port 8000, local Ollama
  (`11434`) and the rest of the Mac must stay loopback-only.
- No card payments exist in ARIA; the online pilot is manual credits
  only, as documented in `docs/OPERATIONS.md`.
