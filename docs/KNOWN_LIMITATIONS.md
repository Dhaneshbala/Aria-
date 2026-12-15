# Known limitations & honest feature status

Last updated: 2026-10-18 (working-tree state, uncommitted work preserved).

This file exists so nobody can assume a feature works just because it appears
in the interface. Every item was established by reading code or running the
relevant tests — not from filenames.

## Verified working (tested today)

* Backend boots; `/api/health` returns ok with Ollama live (tested).
* 204 automated backend tests pass (`make fast` equivalent).
* 11 Playwright e2e checks pass on desktop **and** mobile viewports
  (`npx playwright test`, live backend + frontend).
* Live model E2E suite: 41/41 pass (Ollama + qwen3.5:9b running) — includes
  chat, quiz streaming, flashcards, exam plans, docs, memory.
* Chat streaming with usage accounting (tokens recorded per model call).
* Usage endpoints `/api/v2/usage/{summary,today}` (integration-tested).
* Anthropic adapter logic + consent gate (unit-tested with fakes — no live
  Anthropic call was made; no credentials available in this environment).
* Docs upload/ask, KB upload/search, backups create/download/restore
  (test-suite verified; live e2e also covers docs/KB/backup flows).

## Partial / needs bigger scope (documented, not done)

* **Conversation rename** — implemented in the sidebar and API; title
  read/write, empty-title, missing-id, and 60-character cap tests were added
  2026-12-15 (`backend/tests/test_conversation_titles.py`). Pin/search are
  still separate UI paths with lighter test coverage.
* **Offline story** — the PWA shell works offline, and KaTeX maths/fonts now
  ship in the bundle, but AI answers (and most pages) need the Mac + backend
  reachable. Flashcard *reviews* queue offline; nothing else does.
* **Quotas/budgets (Stage D)** — usage is recorded and visible, but there is
  no enforced per-day/per-user cap yet. Concurrency is bounded (≤2 local
  inference tasks). If Anthropic is enabled, cost accrues uncapped.
* **Android / Google Play (Stage O/P)** — the frontend is an installable PWA
  only. There is no Capacitor wrapper, no signed Android project, no Billing
  integration, no Play data-safety paperwork. Everyone uses it via browser
  install today. See the "Android readiness" section in the README.
* **Multi-user accounts (Stage K)** — implemented opt-in in Section 13
  (Stages 1–2): `ARIA_AUTH_MODE=accounts` adds registration (students by
  default), CLI-bootstrapped admins, step-up-protected admin APIs, and
  per-account stores for chats, usage, wallets, todos, mistakes, exam
  plans, maths progress, study profile, notebooks, knowledge base and
  prompt caches; system/backup/agent tools are admin-only. Email-first
  signup validates and stores an email for login, but email ownership
  verification and password reset are follow-ups. Honest edges that
  remain: card payments (Stripe / Play Billing) are not implemented
  — the wallet accepts verified manual `payment` records only;
  `config.json` (model choice, cloud consent) stays a global operator
  setting; and the default `local` mode remains the recommended posture
  on a family machine until the pilot validates accounts mode.
* **Voice TTS voices** — macOS `say` uses the system default voice; no voice
  picker.
* **Research** — Google scrape → Wikipedia → DDG chain, no paid search API.
  TLS-verify fallback exists for school proxies (kill switch:
  `ARIA_SEARCH_STRICT_TLS=1`).
* **Image generation** — Pollinations.ai only (free, needs internet). No SD
  backend is configured by default.

## Accepted risks (documented trade-offs)

* `verify=False` SSL fallback on research requests — deliberate for
  TLS-intercepting school networks, logged each time, can be disabled with
  `ARIA_SEARCH_STRICT_TLS=1`.
* DOMPurify sanitises model-generated SVG in chat; mermaid runs at
  `securityLevel:'strict'`. Residual XSS risk is limited to unknown
  DOMPurify bypasses — acceptable for a single-family deployment, worth
  revisiting before any public/multi-user launch.
* The `aria_api_token` browser side is stored in `localStorage` (XSS-readable
  within the app's own origin). Fine for a 2-party trust domain; use a real
  auth system before multi-party hosting.

## Housekeeping

* `backend/data/example_rules.json` and `backend/data/chromadb/` (stale July
  snapshot) look orphaned — candidates for deletion after backup.
* One F401 lint warning in `idle_learner_service.py` (`Path` import) is
  pre-existing, unrelated to current changes.

## Stage system (§14A, 2026-10)

* In **accounts mode the grade is still shared**: `config.json` is app-wide
  (not a per-account store), so `student_grade` set in Admin → Student
  defines the *base* stage for every account on that server. Per-subject
  advances (Extension streams) ARE per-account files, so two kids can work
  at different stages per subject, but a grade change re-bases all of them.
  Partitioning config per account is a deliberate follow-up, not a bug.
* The Maths Accelerator's earliest two stages share one bank (an Early
  Stage 1 student gets the Stage 1 numeracy set). Stage 6 "extension" is
  an Extension 1 bridge bank — not full Ext 1/2 course coverage.
* Outcome codes are only filled in where verified (the original Stage 5
  bank's `MA5-*`). The stage 1–4 and 6 banks describe alignment in their
  `focus` text; inventing official codes was worse than omitting them.

## Country & language system (§14B, 2026-10)

What is fully real vs prompt-level, per student's own profile choice
(`au / us / uk / cn / intl` + teaching language):

* **Australia (NSW) is the only fully-sourced system**: curated outcome
  lists, NSW stage names, NESA context injection in chat prompts. AU
  accounts keep exactly the §14A behaviour (grade label "Year N", stage
  labels "Stage N", "Early Stage 1").
* **us / uk / cn / intl are first-class labels but prompt-level only**:
  grade labels (Grade 7 / Year 7 / 七年级（初一） / Reception), stage-band
  labels (middle-school / KS3 / 初中 / …), curriculum-system names
  (Common Core, England national curriculum, 中国课程标准（人教版风格）),
  currency + example + spelling hints in prompts. There is NO curated
  outcome list for these systems; the LLM aligns by system name + hard
  grade lock. That is honest prompt-level alignment, not a sourced
  syllabus — flagged in-product rather than invented.
* **Curriculum data honesty**: worksheet/chat NSW outcome context is
  injected ONLY for `country=au`; all other countries explicitly tell
  the model there is no curated outcome list yet.
* **Teaching language**: per-account (default follows country, e.g.
  cn → 中文（简体）). Chat replies in the language the student writes in
  and teaches in their chosen language on request; maths worksheets
  generate in the teaching language (Chinese keeps key terms bilingual).
  Verified live: chat + lessons render in Simplified Chinese end-to-end.
* **UI translation is stage-1 chrome only** (`frontend/src/i18n.js`,
  en + zh-Hans): login/register, onboarding, sidebar/mobile nav, common
  buttons. Page content, settings pages and toasts remain English —
  adding a language = dictionary here + `ui_ready` in the registry.
* Per-account profile file is `users/<name>/student_profile.json`
  (Stage-2 partitioned, purged with the account). Base fallback: admin
  can set family defaults `country`/`language` via Admin config — the
  same shared-config limitation as §14A's grade applies to those bases.
* Maths topic bank CONTENT is shared across countries (fractions are
  fractions); only labels/prompts localize. Topic strings inside
  generated material render country labels at generation time; static
  bank metadata strings remain English.
