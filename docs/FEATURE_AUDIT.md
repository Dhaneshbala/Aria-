# ARIA feature audit — 2026-12-15

This is a working audit, not a marketing page. It records what was tested,
what failed, what is already covered, and three concrete improvements for
each feature area (N=3 unless a limitation is externally blocked).

## Evidence from this pass

| Check | Result |
|---|---|
| Notes + KB fallback unit tests | 5 passed |
| Notes E2E (`test_study_notes`, 5s forced timeout) | 1 passed |
| Knowledge-base upload/search/ask E2E (5s forced timeout) | 1 passed |
| Frontend unit tests | 33 passed |
| Frontend lint | 0 errors (warnings cleaned up in this pass) |
| Full backend suite | **842 passed**, 2 warnings in 20:59 |
| Conversation title commands | 3 passed |
| QA run 5 (30-minute supervisor) | 11/11 GREEN; learner signed in on its second run; 716s |
| QA run 6 (new build + console filter) | 11/11 GREEN; learner signed in; 594.5s; quiz 3/3; no unexpected console errors |
| Conversation title tests (new) | 3 passed separately |

### Bugs found and fixed

1. **Study notes returned HTTP 500 after a model stall.** The router waited for
   the default 300s Ollama timeout and then let `httpx.ReadTimeout` escape.
   Notes now stop at a bounded timeout and return a clearly labelled study
   scaffold. See `backend/services/study_service.py` and
   `backend/tests/test_study_notes_fallback.py`.
2. **Knowledge-base answers could hang or return only an AI warning.** The RAG
   endpoint now has a bounded stream timeout and an extractive fallback built
   from the retrieved source chunks. The student still gets the evidence even
   when generation fails. See `backend/routers/kb.py` and
   `backend/tests/test_kb_ask_fallback.py`.
3. **The learner requested three quiz questions but received two.** This was
   observed in the first isolated learner run. The request is now documented
   honestly in the QA docs; the next improvement is to expose
   `requested/returned` counts and offer a top-up instead of silently returning
   a short quiz.

### QA evidence from run 5

Run 5 finished `11/11 GREEN`. The isolated learner's metrics show
`login_method: "signed-in"`, proving the second run reused the dedicated
student instead of creating a new account. It answered a generated quiz
(`1/1`), reviewed five flashcards, and reached ten spaced-repetition cards.
The old browser script reported the expected pre-login `401` and non-admin
`403` responses as console errors; the updated script now records those in
`expected_console_errors`. Run 6 confirmed the cleaner report: it was
`11/11 GREEN`, the learner logged in on its second run, answered a `3/3` quiz,
and reported no unexpected console errors.

## Improvement matrix

| Feature area | Existing safety net | Next tests | N=3 improvements |
|---|---|---|---|
| **Auth, accounts, online access** | `test_accounts_rbac.py`, `test_online_auth.py`, `test_signup_throttle.py`, `test_token_gate.py`, `test_secrets_admin.py` | Login-by-email and login-by-username parity; expired/revoked session; admin step-up expiry | 1. Email ownership verification and password reset (needs SMTP). 2. Per-account grade/language config instead of shared `config.json`. 3. Session/device revocation and lockout tests. |
| **Chat and streaming** | `test_orchestrator.py`, `test_stage_streams.py`, `test_grounded_research_browser.py`, E2E chat tests | Client disconnect/cancel test that proves the Ollama slot is released; retry after a mid-stream failure; rename/search/pin tests | 1. Add deterministic cancellation and semaphore-release tests. 2. Split stream errors into retryable vs terminal and test both in the UI. 3. Add search/pin regression tests; rename is now covered by `test_conversation_titles.py`. |
| **Study generation** | `test_quiz_stream.py`, `test_generation_quality.py`, `test_exam_plan.py`, `test_syllabus.py`, `test_mistakes.py` | Cold-model quiz count; notes/KB fallback paths; flashcard partial output; retry after fallback | 1. Preserve requested quiz count or return an explicit partial result with a Retry button. 2. Add retry/regenerate controls for notes, flashcards, and quizzes. 3. Emit quality/fallback metrics so the QA report can trend them. |
| **Study tracking** | `test_accuracy_deterministic.py`, `test_mistakes.py`, `test_syllabus.py`, `test_exam_plan.py`, learner spaced-repetition check | Due-date boundaries; duplicate mistakes; empty-profile readiness; streak timezone | 1. Test and fix spaced-repetition date boundaries around midnight/DST. 2. Deduplicate mistakes by question fingerprint. 3. Show an honest empty state for readiness/gaps instead of a synthetic score. |
| **Knowledge base, docs, notebooks** | `test_docs_router.py`, `test_kb_rebuild.py`, E2E KB/notebook tests | Embedding timeout/circuit breaker; source citation/page accuracy; delete then search | 1. Add an embedding timeout/retry budget and surface degraded search. 2. Test page-number and source-name citations against PDFs. 3. Add a delete/reindex consistency test across collections. |
| **Research and YouTube** | `test_research_router.py`, `test_grounded_research_browser.py` | CAPTCHA/login human-in-the-loop; stale/duplicate sources; YouTube transcript failure | 1. Add a browser verification E2E that resumes after a simulated CAPTCHA. 2. Rank by source freshness and deduplicate syndicated pages. 3. Cache transcript/metadata with an explicit stale indicator. |
| **Voice** | `test_voice_router.py` | Microphone permission denied; TTS cancellation; voice availability | 1. Test and communicate permission-denied states. 2. Add cancel/stop for long speech and a voice picker. 3. Test transcript failures and fallback to typing. |
| **Images and diagrams** | `test_diagram_service.py`, `test_image_service.py`, `test_imagegen_service.py`, `test_image_jobs.py` | Provider failure/fallback; unsafe prompt; job cancel/cleanup | 1. Add a deterministic provider-failure fallback test. 2. Add prompt safety checks and tests. 3. Test cancellation, timeout, and temp-file cleanup. |
| **Agents and computer use** | `test_agent_tasks.py`, `test_computer_use_*.py`, `test_aria_window.py`, `test_local_tools_env_guard.py` | Approval audit trail; timeout/cancel; real macOS permission E2E | 1. Test that every dangerous action has an approval and audit record. 2. Add deterministic timeout/cancel tests. 3. Finish the real Accessibility/Screen Recording E2E once the user grants permissions. |
| **CLI and desktop** | `test_cli.py`, `test_cli_auth.py`, `test_aria_window.py` | CLI timeout/error output; desktop health/update path; signed distribution | 1. Add CLI tests for timeouts and actionable error messages. 2. Add a desktop health/update smoke test. 3. Notarization remains blocked on an Apple Developer certificate. |
| **Admin, online, operations** | `test_online_guard.py`, `test_online_backup.py`, `test_online_chat_limits.py`, `test_online_quota.py`, online doctor | Per-user daily budget; backup restore drill; Turnstile failure modes | 1. Enforce and test per-user daily generation/cost caps. 2. Run a restore drill against a disposable data directory. 3. Add SMTP-backed email verification and reset. |
| **Frontend, PWA, accessibility** | 33 Vitest tests, Playwright smoke/mobile, learner browser flow | QuizPage/FlashcardsPage/KBPage/Notes error states; axe checks; offline queue | 1. Add page-level tests for the study pages and fallback banners. 2. Keep axe checks in CI and preserve the lint cleanup. 3. Extend the offline queue beyond flashcard reviews, with a clear offline badge. |
| **QA and reliability** | `test_qa_agent.py`, `test_qa_learner.py`, QA LaunchAgent, learner artifacts | Second-run learner login; feature matrix; live-test timeout policy | 1. Add a feature-matrix runner that can be run independently of the 30-minute cycle. 2. Verify the learner's second run uses login, not signup. 3. Mark live-model tests separately and give each a hard timeout so one stall cannot hold the full suite for 20 minutes. |

## Priority order

1. **P0:** Full-suite stability and the notes/KB fallback paths (started here).
2. **P0:** Learner second-run login and the 30-minute QA cycle.
3. **P1:** Quiz count/partial result and study retry controls.
4. **P1:** Embedding/search timeout budget and degraded-search banner.
5. **P1:** Per-user online quotas and restore drill.
6. **P2:** Email verification/reset, browser verification E2E, voice picker.
7. **Blocked:** notarization (certificate), real computer-use E2E (macOS
   permissions), SMTP delivery (provider decision).

## Verification commands

```bash
cd backend
../.venv/bin/python -m pytest -q tests/test_study_notes_fallback.py tests/test_kb_ask_fallback.py
ARIA_NOTES_TIMEOUT=5 ../.venv/bin/python -m pytest -q tests/test_e2e_features.py::test_study_notes
ARIA_KB_ASK_TIMEOUT=5 ../.venv/bin/python -m pytest -q tests/test_e2e_features.py::test_kb_upload_search_ask

cd ../frontend
npm test -- --reporter=dot
npm run lint
```

The full backend suite is **842 passed, 2 warnings in 20:59**. It ran from
the commit before the new `test_conversation_titles.py` file was added; those
three tests passed separately afterwards. QA run 5 already confirms the
learner's second-run login. QA run 6 should confirm the console-error filter
and the rebuilt frontend.
