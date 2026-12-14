# Background agents

Long-running AI tasks ("agents") that run in the background while the user
keeps chatting, studying or leaves the page. The **Agents** page (`/agents`)
lists every task as a tab, shows live steps, and links to the saved
conversation when the task finishes.

## Why one at a time

ARIA targets a **16 GB M4**. A single local generation model already fills a
large part of unified memory; running two agent prompts concurrently would
force Ollama to load/page two models and make both jobs slower (and can push
the machine into swap). The service therefore uses:

- one persistent worker thread,
- a FIFO queue of up to **10 waiting** tasks,
- exactly one task executing at a time.

Submitting returns immediately with a `queued` task. A task that is waiting
can be cancelled instantly; a running task is asked to stop at the next SSE
frame (see [Cancellation](#cancellation)).

## API

Base path: `/api/agent-tasks`. Auth follows the normal app conventions: the
gate middleware resolves the account in accounts mode; local mode uses
`local-owner`. Tasks are filtered by owner, so one account never sees
another account's agents.

### Create

```bash
curl -X POST http://localhost:8000/api/agent-tasks \
  -H 'Content-Type: application/json' \
  -d '{
    "prompt": "Build a 5-day study plan for my maths exam with worked examples",
    "title": "Maths exam plan",
    "mode": "think"
  }'
```

- `prompt` — required, 1–8000 characters after trimming.
- `title` — optional, 1–80 characters; derived from the prompt when omitted.
- `mode` — `normal` (default), `think`, `fast`, `socratic`, `hype`.
- `plan_only` — optional boolean, default `false`. When `true`, ARIA writes a
  plan with computer/shell tools disabled and waits for explicit approval
  before execution. The UI enables this checkpoint by default.

Returns `201` with the full task (status `queued`). A new `conversation_id`
is allocated automatically and the turn is persisted like a normal chat when
the task finishes.

Responses:

- `400` invalid prompt/mode after service validation.
- `422` request validation failure (empty prompt, too long, unknown mode).
- `429` queue full — wait for a task to finish or cancel a queued one.

### List (summaries)

```bash
curl http://localhost:8000/api/agent-tasks
```

```json
{
  "tasks": [
    {
      "id": "b3d1…",
      "title": "Maths exam plan",
      "prompt_preview": "Build a 5-day study plan…",
      "mode": "think",
      "status": "running",
      "created_at": "2026-12-14T03:01:00+00:00",
      "started_at": "2026-12-14T03:01:00+00:00",
      "finished_at": null,
      "conversation_id": "8e2f…",
      "error": null,
      "log_count": 4,
      "has_result": false,
      "result_preview": ""
    }
  ]
}
```

Summaries deliberately omit `log` and the full `result` payload. Tasks are
returned oldest-first (queue order).

### Get one (full)

```bash
curl http://localhost:8000/api/agent-tasks/<task_id>
```

Includes the complete `prompt`, `log` (last 50 progress/tool/error entries)
and `result` text. `404` if the id is unknown or belongs to another account.

### Cancel

```bash
curl -X POST http://localhost:8000/api/agent-tasks/<task_id>/cancel
```

- `queued` → `cancelled` immediately (the worker skips it).
- `running` → sets a cooperative flag; the status becomes `cancelled` at the
  next SSE frame (or at the timeout). Calling cancel on a finished task is a
  no-op and returns the task unchanged.
- `404` for an unknown id.

### Approve a plan checkpoint

```bash
curl -X POST http://localhost:8000/api/agent-tasks/<task_id>/approve
```

Only a finished (`done`) `plan_only` task can be approved, and approval is
one-shot. It queues a new task whose prompt contains the original request and
the approved plan; the plan task records `approved_at` and `approved_task_id`.
The new task is a normal task (no second checkpoint) with a fresh conversation
id. `400` for a non-plan/empty/already-approved plan, `404` for an unknown id.

### Retry / resume a finished task

```bash
curl -X POST http://localhost:8000/api/agent-tasks/<task_id>/retry
```

A finished (`done`, `error` or `cancelled`) task can be retried as a fresh
attempt with the same prompt, title, mode and `plan_only` setting. The new
task carries `retry_of` and an incremented `attempt`; it gets a new
conversation id. Running/queued tasks return `409` — cancel first. This is the
supported resume path after a restart or a failed model call; in-flight
streams themselves cannot be resumed.

### Delete / clear

```bash
curl -X DELETE http://localhost:8000/api/agent-tasks/<task_id>
curl -X DELETE http://localhost:8000/api/agent-tasks
```

Only finished tasks (`done`, `error`, `cancelled`) can be deleted; deleting a
queued/running task returns `409` (cancel first). Deleting an agent removes
the task record only — the saved chat conversation stays in history.
`DELETE /api/agent-tasks` clears all finished tasks for the account and
returns `{"deleted": n}`.

## Task model

| Field | Meaning |
| --- | --- |
| `id` | Task id (uuid hex) |
| `title` | User title or the first ~60 chars of the prompt |
| `prompt` | Full instruction sent to `orchestrate()` |
| `mode` | Chat mode used for the turn |
| `status` | `queued` → `running` → `done` / `error` / `cancelled` |
| `plan_only` | `true` while waiting for plan approval; cleared on the execution clone |
| `attempt` | 1 for the first run, incremented by retry |
| `retry_of` | Original task id when this is a retry |
| `approved_from` / `approved_task_id` / `approved_at` | Links between a plan checkpoint and its execution task |
| `created_at`, `started_at`, `finished_at` | UTC ISO timestamps |
| `conversation_id` | Conversation created for this run |
| `result` | Final accumulated assistant text (partial on timeout/cancel) |
| `log` | Last 50 progress/tool/error entries (capped) |
| `error` | User-readable failure message, `null` otherwise |

## How it runs

The worker calls the normal orchestrator:

```python
orchestrate(
    message=prompt,
    conversation_id=conversation_id,
    config=get_config(),
    mode=mode,
    persist=True,
)
```

`config=get_config()` matches a normal chat turn: it enables memory/KB,
correct model routing, and — critically — lets `persist=True` actually save
the turn (`orchestrate` gates persistence on `memory_enabled`).

`persist=True` means the finished turn is saved exactly like a normal chat;
the UI's **Open conversation** button navigates to `/chat/<conversation_id>`.

For `plan_only` tasks the worker adds a plan-only instruction and forces
`computer_access_enabled`, `computer_use_enabled` and `computer_allow_shell`
to `false` in the copied config. The resulting plan is still saved as a chat
turn, but no execution task is queued until the user calls `/approve`.

The worker parses the orchestrator's SSE frames (`data: {...}\n\n`):

- `text` → appended to `result` (and visible while running),
- `progress` / `tool` → appended to the capped `log`,
- `error` → task becomes `error` (partial text is kept),
- `done` → task becomes `done`.

An exception raised by the generator is reported as `error` with the
exception text. A task that finishes without any text (and no error event)
is marked `error` rather than showing a blank "done".

### Timeout

Each task has a wall-clock timeout, default **900 s (15 min)**. Configure it
with:

```bash
ARIA_AGENT_TASK_TIMEOUT=600   # seconds, read when the service starts
```

On timeout the task becomes `error` with a message like
`Timed out after 600s…`; partial text is preserved and the worker immediately
accepts the next task.

## Cancellation semantics

Cancellation is cooperative and checked **between SSE frames**. A model call
already in flight is not forcibly killed (Ollama requests are not safely
interruptible from another thread); the task stops as soon as the next frame
arrives. A per-task timeout guarantees that no task can remain `running`
forever.

On process shutdown, queued tasks are marked `cancelled`; a running task is
asked to stop. On the next start any task still `queued` or `running` in the
persisted file is marked `error` with
`ARIA restarted before this task finished.` — its async event loop and model
stream are gone, so resume is not possible.

## Persistence

Tasks are stored as JSON at:

- `$ARIA_DATA_DIR/agent_tasks.json`, or
- `~/.aria_data/agent_tasks.json` when `ARIA_DATA_DIR` is unset.

Writes use the app's atomic temporary-file + rename pattern under an
`RLock`. The file is loaded when `routers.agent_tasks` is imported (app
startup once the router is registered), so orphaned tasks are marked before
the first request. It keeps all active tasks plus the **last 50 finished**
tasks (older finished tasks are pruned on completion/load).

## UI wiring

- Route: `/agents` in `frontend/src/App.jsx` (lazy import, like other pages).
- Sidebar: an **Agents** item in `frontend/src/components/Sidebar.jsx`.
- API client: `frontend/src/services/agentTasks.js`.
- Page: `frontend/src/pages/AgentsPage.jsx` — tabs per task, new-agent form,
  live timestamped timeline, result, Cancel / Approve & run / Retry /
  Open conversation / Delete. The **Review plan before running** checkbox is
  on by default.
- Polling: every 2 s **only while a queued/running task exists**; the
  interval is cleared on unmount and when everything is finished.
- `/agents` is intentionally not added to the global `N` new-chat shortcut.

## Wiring the router into `main.py` (integrator)

The router is **not registered** in this stream to avoid conflicts. Apply:

```python
# backend/routers/__init__.py
from routers.agent_tasks import router as agent_tasks_router
```

```python
# backend/main.py — import block
from routers import (
    ...,
    agent_tasks_router,
)
```

```python
# backend/main.py — for router in [...]
for router in [
    ...,
    agent_tasks_router,
]:
    app.include_router(router)
```

No other backend file needs changes. Startup is lazy: importing the router
does not start the worker thread or import the orchestrator; the thread and
model stack start on the first submission.

## Limitations

- **Single-turn generation.** An agent runs one normal chat turn with the
  prompt. It is not a multi-step autonomous tool loop yet: tools run exactly
  as they would in a normal chat answer (search, docs, diagrams, etc.), but
  the agent does not plan, call a tool, inspect the result and continue on
  its own.
- **One at a time** by design on 16 GB. A larger machine could raise the
  worker count, but the UI and cancellation model assume serial execution.
- **Shared local model.** A normal chat running while an agent is active
  still competes for the same 4B/9B model and unified memory — the queue only
  serialises agents, it does not block live chat.
- **No image/document input** — `prompt` is text only. Attachments would need
  a storage step before queueing.
- **No live token streaming to the browser.** The page polls the task log
  every 2 s; the full SSE stream lives in the worker thread.
- **Cannot be resumed.** A restart marks in-flight tasks as errors; finished
  conversations remain available in Chat.
- Delete removes the agent record, not the saved conversation.
