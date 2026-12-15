# ARIA QA agent

ARIA has a local, unattended quality loop that runs every 30 minutes. It is a
**regression and smoke-test agent**, not an LLM fine-tuning job: it exercises
the real repository, reports failures, and can prepare isolated fixes for
review.

## What runs every 30 minutes

- primary-checkout cleanliness
- backend Ruff lint
- focused backend tests (agents, CLI, computer-use, auth, online guards,
  quotas, serving, desktop window, RBAC, hardening)
- frontend unit tests and ESLint
- online status, the non-secret live doctor, local health, and public tunnel
  health
- an isolated **student app session** through the built UI: sign in/create an
  account, chat about a study topic, generate and answer a quiz, review
  flashcards, and check spaced repetition
- every fourth run: the full backend suite, production frontend build, and
  desktop bundle report

The cycle is serialized with a file lock. If a full run is still in progress
when the next launchd interval fires, the new invocation exits instead of
overlapping it.

## Learner app simulation

`scripts/qa_learner.py` starts a temporary ARIA backend with **its own data
directory and accounts database**, then drives the built frontend in headless
Google Chrome through Playwright. It behaves like an ordinary student:

1. signs in, or creates the isolated QA student on the first run
2. asks a Year 10 biology question in chat
3. verifies the conversation was persisted through the API
4. asks for a three-question quiz, answers what the model returned, and files
   any missed questions for revision
5. generates five flashcards, reviews them, and sends them to spaced repetition
6. opens the spaced-repetition page and verifies the resulting cards render

A cold 9B quiz generation can take several minutes on a 13–16 GB Mac (the
learner allows up to ten minutes per workflow). The isolated instance listens
on a random loopback port. It never uses the online account, the admin
password, the live `~/.aria_data` directory, or the public online data
directory. The persistent learner profile lives at:

```text
~/.aria_qa/learner_data
```

The login email is `aria.qa.learner@example.com`; its generated password is
stored only in mode-`600` `~/.aria_qa/learner_credentials.json`. Screenshots,
JSON results, and the backend log for each session are under
`~/.aria_qa/learner/`. A one-line history is appended to
`~/.aria_qa/learner_history.jsonl` so you can see latency and quiz/card trends
over time.

The browser records unexpected console errors as failures. Expected auth
probes (the pre-login `/auth/me` 401 and the non-admin `/admin/config` 403)
are recorded separately in `expected_console_errors` so they do not hide real
errors. The backend log, result JSON, and screenshots are the evidence if a
student workflow fails.

This is **not model fine-tuning**. It is a real-user regression pass plus a
behaviour journal. Run it manually with:

```bash
cd ~/Projects/ARIA/aria-2
.venv/bin/python scripts/qa_learner.py --headed   # watch it use the app
.venv/bin/python scripts/qa_learner.py --reset    # start with a fresh student
```

Use `./scripts/qa_agent.py --no-learner --no-fix` for a fast QA cycle without
the browser session.

## Reports and notifications

Each run writes a Markdown report to:

```text
~/.aria_qa/reports/latest.md
```

Dated reports are kept beside it. The run also posts a macOS notification with
the pass/fail count. The private log is `~/.aria_qa/qa.log`.

## Automatic fixes

When a **code** check fails and the primary checkout is clean, the supervisor:

1. creates an isolated git worktree under `~/.aria_qa/worktrees/`
2. creates a branch named `qa/auto-<timestamp>-<run>`
3. asks a non-interactive OpenCode agent to reproduce the failure, add a
   regression test, make the smallest fix, run the relevant tests, and commit
   on that branch
4. records the branch, worktree, commit, and output in the report

It **never** merges, pushes, deploys, or edits the live checkout. Online and
desktop keep running the committed `main` checkout until you review and merge a
fix branch yourself. If the primary checkout has uncommitted files, auto-fix is
skipped.

Infrastructure failures (ngrok, health, launchd) are reported but are not sent
to the code fixer.

## Install or remove

```bash
cd ~/Projects/ARIA/aria-2

# install and start the every-30-minute LaunchAgent
./scripts/install_qa_agent.sh

# inspect a report now
cat ~/.aria_qa/reports/latest.md

# run one cycle manually
.venv/bin/python scripts/qa_agent.py --no-fix

# remove the schedule; existing reports are kept
./scripts/install_qa_agent.sh --uninstall
```

The LaunchAgent is `~/Library/LaunchAgents/com.aria.qa.plist`. It runs at login
and then every 1800 seconds. `launchd` can coalesce intervals while the Mac is
asleep; this is not a guarantee of wall-clock execution during sleep.

## Configuration

Environment variables can be set in the LaunchAgent if you need to change the
defaults:

| Variable | Default | Purpose |
| --- | --- | --- |
| `ARIA_QA_MODEL` | `opencode/deepseek-v4.1-flash-free` | model used by the isolated fixer |
| `ARIA_QA_FULL_EVERY` | `4` | run the full suite/build every N cycles |
| `ARIA_QA_HOME` | `~/.aria_qa` | reports, lock, logs, and worktrees |

Use `--no-fix` for a report-only run. Use `--full` to force the deep checks.
Use `--no-learner` to skip the browser session when you need a fast CI-style
cycle.

## Limits

- It is not model training and does not improve model weights.
- It can only find failures covered by tests, health checks, lint, or the build.
- It needs the Mac awake to run; online uptime is handled separately by the
  `com.aria.online` LaunchAgent and `caffeinate`.
- The fixer is an LLM and is not trusted to merge its own work. Treat every
  `qa/auto-*` branch as a patch proposal that needs review.
