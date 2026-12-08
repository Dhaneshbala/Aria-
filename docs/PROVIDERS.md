# AI Providers — how ARIA routes model work

ARIA is **local-first by design**: every AI feature runs on your Mac through
Ollama. No study content leaves the machine unless you explicitly opt in to a
cloud provider. This document explains the routing rules, the opt-in process,
and all guarantees and limits.

## Current providers

| Provider | Models (ID form) | Where it runs | When it's used | Cost |
|---|---|---|---|---|
| **Ollama** (default) | `qwen3.5:9b` (main), `nomic-embed-text` (embeddings) | Your Mac (Metal GPU) | Always — chat, quizzes, flashcards, notes, vision, exams | Free |
| **Anthropic** (opt-in) | `anthropic:claude-haiku-5-5`, `anthropic:claude-sonnet-5-5`, … | api.anthropic.com | Only on explicit `anthropic:` model IDs | Per-token (see pricing) |
| **OpenRouter** (opt-in) | `openrouter:<vendor>/<model>`, e.g. `openrouter:anthropic/claude-haiku-4.5` | openrouter.ai | Only on explicit `openrouter:` model IDs | Per-token |
| **Google** (opt-in) | `google:gemma-4-26b-a4b-it`, `google:gemma-4-31b-it` | generativelanguage.googleapis.com (OpenAI-compat) | Only on explicit `google:` model IDs | Per-token (AI Studio free tier available) |
| **NVIDIA** (opt-in) | `nvidia:nvidia/nemotron-3.5-lightning`, `nvidia:nvidia/nemotron-3-nano-omni-30b-a3b-reasoning` | integrate.api.nvidia.com (OpenAI-compat) | Only on explicit `nvidia:` model IDs | Per-token (build.nvidia.com) |
| **Poolside** (opt-in) | `poolside:poolside/laguna-s-2.1`, `poolside:poolside/laguna-xs-2.1` | inference.poolside.ai (OpenAI-compat) | Only on explicit `poolside:` model IDs | Per-token |

Every cloud vendor has its OWN credential and activates only when that key
is set: `GOOGLE_API_KEY` (aistudio.google.com), `NVIDIA_API_KEY`
(nvapi-…, build.nvidia.com), `POOLSIDE_API_KEY` (Poolside Platform → API
Keys), plus `OPENROUTER_API_KEY` / `ANTHROPIC_API_KEY` as above. All are
gated by the same `ARIA_CLOUD_CONSENT=1` and explicit prefixes.

Anthropic model IDs were verified against Anthropic's docs in October 2026
(platform.claude.com/docs). Anthropic keeps a documented retirement schedule;
check before long-term reliance on a specific ID. Vendor model IDs come from
each vendor's own docs/catalogue — copy the exact string their models list
returns (Poolside: `https://inference.poolside.ai/v1/models`).

## Routing rules

1. **No silent provider switching.** A plain model name (e.g. `qwen3.5:9b`)
   always runs on Ollama — never on the cloud. Ollama being down produces a
   clear error, not a hidden cloud request.
2. **Cloud requires an explicit prefix.** A request only goes to Anthropic
   when the model name is exactly `anthropic:<claude-model-id>`, e.g.
   `anthropic:claude-haiku-5-5` — or to OpenRouter only when it is exactly
   `openrouter:<vendor>/<model>`.
3. **Cloud requires consent + the vendor's own credential, server-side.**
   Even with the prefix, the request is refused with a clear error unless
   BOTH are set in the backend environment:
   - the CHOSEN vendor's key (`ANTHROPIC_API_KEY=…`, `OPENROUTER_API_KEY=…`,
     `GOOGLE_API_KEY=…`, `NVIDIA_API_KEY=…`, or `POOLSIDE_API_KEY=…`), and
   - `ARIA_CLOUD_CONSENT=1` (explicit confirmation that student messages go
     to that cloud provider).
4. **System-prompt safety carries over.** The orchestrator's grade-locked
   profanity/safety prompts are only applied at Ollama-level layers today.
   When you opt into a cloud model through `complete()`/`stream()`, the
   `system` prompt is still sent to Anthropic, but verify output suitability
   yourself before handing a device to a child.

## What is sent to the cloud provider when enabled

* The `system` prompt text and the single user `message` that ARIA passes to
  `complete()` / `stream()` for that request — to Anthropic, OpenRouter, or
  whichever provider the prefix names.
* Conversation history is NOT attached automatically by the provider adapter
  (`stream_chat`, which notebooks use, stays Ollama-only).
* No documents, images, embeddings, or stored memory are uploaded.
* With OpenRouter the request also passes through openrouter.ai's relay to
  the vendor you named — OpenRouter sees the prompt content too. The
  `HTTP-Referer`/`X-Title` attribution headers say only "ARIA" / localhost.
* The provider's own data-retention policies then apply to the prompt
  content — consult their documentation; ARIA controls only what is
  transmitted.

## Where each cloud model plugs in (feature wiring)

| Job in ARIA | Configured at | Notes |
|---|---|---|
| Main assistant (chat, quizzes, plans, exams) | Admin → AI Models → Main Model | Accepts `openrouter:<vendor/model>` typed directly |
| Coding specialist | Admin → AI Models → Coding Model (Advanced) | OPT-IN: set something different from Main; coding-intent messages route there, Main remains the automatic fallback |
| Photo reading (vision) | Admin → AI Models → Vision Model (Advanced) | Provider adapters attach inline image parts (OpenAI `image_url` data-URLs / Anthropic base64 blocks). Default stays the local multimodal main model |
| RAG embeddings | local `nomic-embed-text` only | OpenRouter has no embeddings; document chunks never leave the machine |
| Voice | local (Whisper STT + built-in TTS) | Not a chat-model job |
| Content moderation | not wired | Would require a moderation hook — not present in ARIA today |

## Timeouts, retries and cancellation

| Path | Timeout | Retry policy |
|---|---|---|
| `OllamaService.complete()` via Anthropic | min(requested, 120 s) | one retry after 1 s on 429/5xx; no further retries |
| `OllamaService.stream()` via Anthropic | 120 s | no retry once tokens have streamed (student already saw output) |
| Any Ollama path | 300 s (config `TIMEOUT`) | unchanged — no automatic retry (post-timeout requests are destroyed, payloads may be large) |

## Usage & cost accounting (server-side)

Every model call is written to `~/.aria_data/usage.json` via
`services/usage_service.py`:

* provider + model + date
* provider-reported token counts — these are **exact** counts (Ollama reports
  `prompt_eval_count`/`eval_count`; Anthropic reports `usage.input_tokens`/
  `usage.output_tokens`). Nothing is read from the frontend.
* failures and cache hits, wall time
* an **estimate-of-cost** field computed from `config/pricing.py` (never
  computed inline elsewhere). Local inference is priced at $0. Anthropic
  prices here are the documented base rates (verified 2026-10):
  Haiku 5.5 $0.10/$0.50, Sonnet 5.5 $2/$10, Opus 5.5 $4/$20,
  Fable 5.1 $10/$50 per million input/output tokens.

View totals in the app: **Admin → AI Usage** (last-30-day rollup), or
programmatically:

```
GET /api/v2/usage/summary?days=30
GET /api/v2/usage/today
```

Limits: the ledger is an accounting record. It is not yet a quota system —
per-request concurrency is bounded by OllamaService's semaphore (≤2
concurrent tasks on the local machine), but there is no per-day spend cap
yet. If you enable Anthropic, budget accordingly (or add a `max_tokens` cap
per call).

## Entering keys in the app (Admin → AI Provider Keys)

The `.env` file stays the command-line home for keys, but you can also paste
keys straight into the UI — no file editing, no restart:

1. Open **Admin → AI Provider Keys** (above "AI Models").
2. Paste a key into the row for its vendor and press **Save**. It applies
   immediately — the next request uses it.
3. Flip the **Cloud consent** toggle in the same card (same effect as
   `ARIA_CLOUD_CONSENT=1`).

Behaviour worth knowing:

- A key saved in the UI **overrides** the `.env` value. Removing it (trash
  icon) restores the `.env` value after the next restart.
- Values are stored per-instance (`secrets.json` inside the instance's data
  directory, `0600` perms) — main and pilot keep separate keys.
- Keys never render in full anywhere in the app and never appear in logs or
  ledgers — only the last 4 characters.
- Setting keys needs the admin step-up (the same 15-minute password re-verify
  as other admin changes), and every change is audit-logged by field name.

## Setting Anthropic up (only if you want it)

1. Get an API key from console.anthropic.com.
2. Append to `.env` (which is gitignored):
   ```
   ANTHROPIC_API_KEY=sk-ant-...
   ARIA_CLOUD_CONSENT=1
   ```
3. Restart ARIA (`./start.sh`), then pick `anthropic:claude-haiku-5-5` as the
   model in **Admin → model settings** (type it in), or call the API with
   that model string.
4. Check **Admin → AI Usage** after some requests to see tokens/cost.

To disable again: remove the two lines (or unset `ARIA_CLOUD_CONSENT`) and
restart — cloud routing refuses immediately once consent is gone.

## Setting OpenRouter up (one key, many vendors)

1. Get a key from openrouter.ai/keys (`sk-or-v1-…`).
2. Append to `.env` (which is gitignored):
   ```
   OPENROUTER_API_KEY=sk-or-v1-...
   ARIA_CLOUD_CONSENT=1
   ```
3. Restart ARIA, then address any OpenRouter model with the `openrouter:`
   prefix in **Admin → model settings** or the API, e.g.
   `openrouter:anthropic/claude-haiku-4.5`.
4. Check **Admin → AI Usage** — token counts are provider-reported; the cost
   column stays $0 until you record prices for the models you use (add
   `("vendor/model", ($in, $out))` rows to `OPENROUTER_MODEL_PRICES` in
   `config/pricing.py`, checked against openrouter.ai — prices vary per
   model), blanket-estimate via `OPENROUTER_PRICE_INPUT_MTOK` /
   `OPENROUTER_PRICE_OUTPUT_MTOK`, or leave it off entirely.

Note on credits: in accounts mode the prepaid wallet deducts only when a
price is actually configured — unmapped OpenRouter models record tokens but
never silently spend credits.

## Direct vendor keys (no middleman)

Google / NVIDIA / Poolside sign their own keys; traffic goes vendor-direct
to their OpenAI-compatible endpoints (base URLs in the provider table).
Same two-line pattern — key + consent:

```
GOOGLE_API_KEY=…            # AI Studio key
NVIDIA_API_KEY=…            # nvapi-…
POOLSIDE_API_KEY=…          # Poolside Platform → API Keys
ARIA_CLOUD_CONSENT=1
```

Then use `google:gemma-4-26b-a4b-it`,
`nvidia:nvidia/nemotron-3-nano-omni-30b-a3b-reasoning`,
`poolside:poolside/laguna-s-2.1` in Admin → model settings (the `vendor:`
prefix plus the vendor's own model ID — Poolside IDs happen to also start
with `poolside/`, so that one reads `poolside:poolside/…`).

Main/coding/vision wiring works identically for every vendor. Voice (cloud
TTS) and cloud embeddings are NOT wired — Fish Audio and NIM embedding keys
have a reserved home in `.env` for a future build; ARIA's voice stays local
(Whisper STT + built-in TTS) and RAG keeps local `nomic-embed-text`.

## Tests

`backend/tests/test_ai_providers.py` covers the routing, the consent gate,
provider-reported token recording, cost estimation, retry bounds, and the
TLS kill switch — all with faked clients; no real API or Ollama calls.
