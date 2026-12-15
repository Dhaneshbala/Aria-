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
- every fourth run: the full backend suite, production frontend build, and
  desktop bundle report

The cycle is serialized with a file lock. If a full run is still in progress
when the next launchd interval fires, the new invocation exits instead of
overlapping it.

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

## Limits

- It is not model training and does not improve model weights.
- It can only find failures covered by tests, health checks, lint, or the build.
- It needs the Mac awake to run; online uptime is handled separately by the
  `com.aria.online` LaunchAgent and `caffeinate`.
- The fixer is an LLM and is not trusted to merge its own work. Treat every
  `qa/auto-*` branch as a patch proposal that needs review.
