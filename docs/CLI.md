# ARIA CLI

<!-- cspell:ignore NDJSON REPL SSE TTY httpx symlink loopback localhost allowlist allowlisted stdout stderr Ctrl macOS metacharacters returncode -->

`aria` is a small command-line client for the ARIA study assistant. It talks to
the **existing local backend** — no separate server, no new Python packages and
no changes to the backend routers.

What it can do:

- stream answers from `POST /api/chat` token by token,
- keep one conversation going from an interactive chat REPL,
- diagnose the backend, Ollama, configured models and computer grants,
- grant or revoke expiring computer-access sessions,
- run allowlisted commands through the guarded agent terminal.

Answers are printed to stdout; status and conversation ids go to stderr, so
`aria ask ... > answer.md` stays clean.

## Requirements

- The ARIA backend running locally (normally `http://127.0.0.1:8000`).
- Python 3.11 or newer with the backend's dependencies installed. `httpx` is
  already part of `backend/requirements.txt`; the CLI adds nothing else.

The launcher uses `<repo>/.venv/bin/python` when it exists and falls back to
`python3` on `PATH`.

## Install the `aria` command

From the repository root:

```bash
ln -s "$PWD/bin/aria" ~/.local/bin/aria
# make sure ~/.local/bin is on PATH, then:
aria --help
```

`bin/aria` resolves symlinks, so the link keeps working when the checkout moves
as long as it is updated. You can also run it in place:

```bash
./bin/aria ask "What is 2 + 2?"
```

Or without the launcher, from `backend/`:

```bash
python -m aria_cli --help
```

## Quick start

```bash
# Accounts mode only: sign in once; the token is stored with mode 0600.
aria login --username you@example.com
aria whoami

# One answer; the conversation id is printed to stderr.
aria ask "Explain photosynthesis in two sentences"

# Continue that conversation (copy the id from the previous output).
aria ask --conversation 7f3c... "Now give me a quiz question"

# Interactive session with continuity.
aria chat

# Is everything healthy?
aria doctor

# What can ARIA see and do on this computer right now?
aria computer status

# Run a command through the agent (local callers only).
aria run "ls -la" --cwd ~/Documents

# Optional: install tab completion for your shell.
aria completion bash >> ~/.bashrc     # or:
aria completion zsh > ~/.zsh/completions/_aria
aria completion fish > ~/.config/fish/completions/aria.fish
```

## Global options and environment

Global options work before or after the subcommand, for example
`aria --json ask hi` and `aria ask hi --json` are equivalent.

| Option | Meaning |
| --- | --- |
| `--base-url URL` | Backend origin. Default: `$ARIA_API_URL` or `http://127.0.0.1:8000`. |
| `--token TOKEN` | Bearer token for the backend. Default: `$ARIA_API_TOKEN`, then `~/.aria_cli_token` from `aria login`. Optional in local mode. |
| `--agent-token TOKEN` | `X-Agent-Token` for agent calls. Default: `$ARIA_AGENT_TOKEN`. |
| `--json` | Machine-readable output where supported (see below). |
| `--no-color` | Disable ANSI colour. `NO_COLOR` is also honoured. |
| `--debug` | Show a traceback for unexpected failures. |

| Environment variable | Used for |
| --- | --- |
| `ARIA_API_URL` | Default backend origin. |
| `ARIA_API_TOKEN` | Bearer token (the backend's server password, or a session token in accounts mode). Overrides the stored token. |
| `ARIA_CLI_TOKEN_FILE` | Alternate token path (default: `~/.aria_cli_token`); useful for tests. |
| `ARIA_AGENT_TOKEN` | Shared token required by the agent endpoints when the backend has one configured. |
| `OLLAMA_URL` | Ollama origin used by `aria doctor`. Default: `http://127.0.0.1:11434`. |
| `ARIA_DATA_DIR` | Data directory containing `config.json`. Default: `~/.aria_data`. |
| `NO_COLOR` | Disable ANSI colour when set. |

## Signing in (accounts mode)

If the backend runs with `ARIA_AUTH_MODE=accounts` (the default for the
installed app), most endpoints need a signed-in session. Sign in once:

```bash
aria login --username you@example.com
# Password prompt; nothing is written to argv or shell history.
aria whoami
```

`aria login` stores the session token in `~/.aria_cli_token` with mode `0600`.
`--token` can import an existing token instead of prompting. `ARIA_API_TOKEN`
takes precedence over the file. `aria logout` revokes the session server-side
when possible and deletes the stored token.

Admin/operator mutations such as `aria run` require a recent step-up. The CLI
supports it directly:

```bash
aria unlock
# Re-enter your password; valid for 15 minutes.
aria run "ls -la" --cwd ~/Documents
```

Passwords are read from a terminal prompt or from the first stdin line with
`--password-stdin`; they are never accepted as command-line arguments. Local
mode (`ARIA_AUTH_MODE=local`) does not need any of these commands.

## Commands

### `aria ask`

Ask one question and stream the answer.

```bash
aria ask "Why is the sky blue?"
aria ask --mode think "Prove that the square root of 2 is irrational"
aria ask --mode fast --conversation "$CONVERSATION_ID" "One-line summary?"
aria ask --temp "Do not save this turn"
aria ask --verbose "Search the web for tomorrow's weather"
```

- `--mode normal|think|fast|socratic|hype` selects the backend response style.
  The backend falls back to `normal` for unknown values; the CLI rejects them
  early with a usage error.
- `--conversation ID` continues an existing conversation. Without it, the
  backend starts a new one.
- `--temp` asks the backend not to persist the turn (incognito).
- `--verbose` prints progress, tool, permission and status frames to stderr.
- The final `conversation: <id>` line is printed to stderr.
- An SSE `error` frame is printed to stderr and makes the command exit `1`.
  Partial text already streamed stays on stdout.
- Ctrl-C closes the stream and exits `130` without a traceback.

### `aria chat`

Interactive REPL with conversation continuity.

```bash
aria chat
aria chat --mode socratic
aria chat --conversation "$CONVERSATION_ID"
```

REPL commands:

| Input | Effect |
| --- | --- |
| `/new` | Forget the current id; the next message starts a new conversation. |
| `/id` | Print the current conversation id, if any. |
| `/help` | Show the command list. |
| `/exit`, `/quit` | Leave the REPL. |
| Ctrl-D | Leave the REPL. |
| Ctrl-C | Interrupt the current prompt or answer and stay in the REPL. |

Blank lines are ignored — they are never sent to the model. The first answer
prints its new conversation id to stderr; later messages send that id back to
the backend.

### `aria doctor`

Checks, in order:

1. backend `GET /api/health`,
2. the local config file (`$ARIA_DATA_DIR/config.json`, default
   `~/.aria_data/config.json`),
3. Ollama `GET /api/tags`,
4. the configured main, hard and embedding models are installed,
5. computer access and active grants (`GET /api/computer/status`).

```bash
aria doctor
aria doctor --ollama-url http://127.0.0.1:11434
aria doctor --json
```

Every check prints `✓` or `✗` with a short explanation. The command exits `0`
only when all checks pass and `1` otherwise. A missing config file is normal
(the built-in defaults are checked); a corrupt config file is a failed check.

Model matching is exact when the config includes a tag (`qwen3.5:9b`), while a
tag-less config name such as `nomic-embed-text` also matches
`nomic-embed-text:latest`.

In accounts mode `GET /api/computer/status` is self-serve for signed-in users,
but operator surfaces can still reject student accounts. Pass an admin session
token (or a server password in local mode) if the computer check reports `403`.

### `aria computer`

Manage the backend's in-memory, expiring computer-access grants.

```bash
aria computer status
aria computer grant                                  # computer scope, 120 minutes
aria computer grant --scope computer --minutes 60
aria computer grant --scope computer_shell --minutes 30
aria computer grant --scope computer_use --minutes 15
aria computer revoke --scope computer
aria computer revoke --scope computer_shell
aria computer revoke --scope computer_use
```

- `status` shows the master switches, allowed roots and live grants with the
  time remaining.
- `grant --scope computer` allows screen/browser-style access.
- `grant --scope computer_shell` also allows shell commands. The backend
  returns `403` unless **Shell Commands** is enabled in Admin → Features.
- `grant --scope computer_use` allows permission-gated clicks, typing and app
  focus, subject to the admin's `computer_use_enabled` switch and allowlist.
  In accounts mode the action endpoints are operator/admin-only.
- `--minutes` must be between `5` and `240`; the backend also clamps values.
- Grants expire automatically and only affect the current backend process.
- `revoke` removes an active grant; revoking an absent grant is not an error.

### `aria run`

Run one allowlisted command through `POST /api/agent/terminal`.

```bash
aria run "pwd"
aria run "ls -la" --cwd ~/Documents
aria run "git status" --cwd ~/Projects/ARIA/aria-2 --timeout 60
aria run --json "wc -l README.md"
```

- The command is sent as one string. Quote it so your own shell does not expand
  it; use `--cwd` for the working directory.
- The backend's allowlist currently includes `ls`, `pwd`, `echo`, `cat`, `head`,
  `tail`, `wc`, `grep`, `find`, `python3`, `git`, `npm`, `node` and `ollama`.
  The backend remains the authority and may change this list.
- Shell metacharacters are rejected by the backend; no shell is used.
- `--cwd` must be inside the backend's data directory or the directory the
  backend was started from.
- `--timeout` is `1`–`120` seconds.
- stdout and stderr from the command are printed to the same streams, then the
  command's return code becomes the CLI exit code (signals map to `128 + N`,
  capped at `255`).
- Requests always carry `X-Agent-Request: 1`. If `ARIA_AGENT_TOKEN` is set on
  the backend, export the same value or pass `--agent-token`; otherwise the
  request is rejected.
- The CLI refuses a non-loopback `--base-url` for `run` before sending
  anything. This mirrors the backend's local-only agent policy.

### `aria completion`

Print a static completion script for bash, zsh or fish. No extra Python
package is required.

```bash
aria completion bash >> ~/.bashrc
# zsh (create the directory first):
aria completion zsh > ~/.zsh/completions/_aria
# fish:
aria completion fish > ~/.config/fish/completions/aria.fish
```

The script completes top-level commands, `computer status|grant|revoke`,
chat modes and the common options. Completion works through the same symlinked
`bin/aria` launcher.

## JSON output

`--json` is intended for scripting. Human diagnostics continue to go to stderr.

- `aria ask --json` prints one compact JSON object per line for every SSE frame
  (`text`, `done`, `error`, … in arrival order), followed by a final
  `{"type": "meta", "conversation_id": "...", "mode": "normal"}` object. The
  answer is not duplicated outside the frames.
- `aria chat --json` does the same for each turn. Prompts, the banner and
  `/new`/`/id`/`/help` output go to stderr, so stdout remains valid NDJSON.
- `aria doctor --json` prints one JSON object with `ok`, `base_url`,
  `ollama_url`, `config_path` and a `checks` array.
- `aria computer status|grant|revoke --json` prints the backend response as
  indented JSON.
- `aria run --json` prints the backend response as indented JSON (including
  `stdout`, `stderr` and `returncode`); the exit code still follows the command.

Example:

```bash
aria ask --json "Say hi" | jq -r 'select(.type == "text") | .content'
```

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Success (for `run`, the command exited `0`). |
| `1` | Request failed, a check failed, an SSE error arrived, or the remote command failed. |
| `2` | Usage error or empty question/command. |
| `130` | Interrupted with Ctrl-C. |
| other | `aria run` forwards the remote command's exit status. |

## Safety notes

- ARIA's local mode needs no authentication and binds to loopback. Do **not**
  expose the backend to a network you do not control; the CLI's optional bearer
  token is not a substitute for a firewall or a proper accounts deployment.
- `/api/agent/*` is a local operator surface. The backend accepts only
  loopback callers and requires `X-Agent-Request: 1` as drive-by protection.
  If `ARIA_AGENT_TOKEN` is configured, every agent request must also carry the
  matching `X-Agent-Token`.
- `aria run` is not a general remote shell: the backend enforces its allowlist,
  rejects shell metacharacters, jails the working directory and caps timeouts.
- `aria computer grant` only creates a time-limited session grant. The master
  switches (`computer_access_enabled`, `computer_allow_shell`) remain admin
  settings and are never changed by the CLI.
- The CLI unit tests use in-memory fakes only. They never contact a live
  backend, Ollama or a model.

## Troubleshooting

**`Cannot reach ARIA at http://127.0.0.1:8000`** — start the backend (or the
whole app) and confirm the URL with `--base-url` or `ARIA_API_URL`.

**`HTTP 401`** — the backend wants a token. Run `aria login`, export
`ARIA_API_TOKEN`, or pass `--token` (in local mode the server password works).

**`HTTP 403` from an agent endpoint** — the caller is not loopback, the
`ARIA_AGENT_TOKEN` does not match, or the backend is in accounts mode without an
operator role. In accounts mode the agent endpoints also require a recent admin
unlock; run `aria unlock` and re-enter your password first.

**`HTTP 403` when granting `computer_shell`** — enable **Shell Commands** in
Admin → Features first.

**`aria doctor` reports missing models** — install them from Admin → Models, or
run `ollama pull <model>` for each missing name.

**`aria doctor` reports an invalid config** — fix or remove the JSON file named
in the output. The CLI and backend fall back to built-in defaults while it is
unreadable.

## Development

From `backend/`:

```bash
python -m pytest tests/test_cli.py -q
ruff check aria_cli tests/test_cli.py
ruff format --check aria_cli tests/test_cli.py
```

The CLI package lives in `backend/aria_cli/` and is launched by `bin/aria`.
