"""Tests for the orchestrator: intent routing, model selection, streaming flow.

The intent router (detect_intents) is ARIA's front door — every message is
classified here, so these tests pin down the exact expected behaviour and
guard against regressions. The full orchestrate() flow is tested with
fakes for every service so no network/model is needed.
"""

import asyncio
import json
import time

import pytest

import services.orchestrator as orch
from services.orchestrator import (
    _build_system_prompt,
    _generate_suggestions,
    _sse,
    _verified_math_notes,
    choose_models,
    detect_intents,
    detect_message_language,
    orchestrate,
)

# ═══════════════════════ 1. Intent routing ══════════════════════════════════


def test_intents_default_to_chat():
    assert detect_intents("Hello there!") == ["chat"]
    assert detect_intents("") == ["chat"]


def test_intent_quiz():
    assert "quiz" in detect_intents("quiz me on World War 2")
    assert "quiz" in detect_intents("give me practice questions on fractions")
    assert "quiz" in detect_intents("olympiad question on geometry")


def test_intent_flashcards():
    assert "flashcard" in detect_intents("make flashcards for science")
    assert "flashcard" in detect_intents("create flash cards for the water cycle")
    assert "flashcard" in detect_intents("memorize these key terms")


def test_intent_mindmap_routes_to_diagram():
    # Standalone mindmap generator removed — mind-map requests use the
    # chat diagram generator (which supports a mindmap visual type).
    assert "diagram" in detect_intents("make a mind map of the water cycle")
    assert "diagram" in detect_intents("create a concept map about cells")
    assert "diagram" in detect_intents("visualise photosynthesis as a branch diagram")
    assert "mindmap" not in detect_intents("make a mind map of the water cycle")


def test_intent_exam_sim():
    assert "exam_sim" in detect_intents("create an exam simulation on algebra")
    assert "exam_sim" in detect_intents("mock exam for photosythesis")


def test_intent_audio_overview():
    assert "audio_overview" in detect_intents(
        "give me an audio overview of photosynthesis"
    )
    assert "audio_overview" in detect_intents("create audio guide for WW2")


def test_intent_study_intel():
    assert "study_intel" in detect_intents("what are my weak topics")
    assert "study_intel" in detect_intents("what should I study next")


def test_intent_math():
    assert "math" in detect_intents("solve 3x + 5 = 20")
    assert "math" in detect_intents(
        "what is the area of a triangle with base 8 and height 5"
    )
    assert "math" in detect_intents("calculate 2 + 2 * 3")


def test_intent_explain():
    assert "explain" in detect_intents("explain photosynthesis")
    assert "explain" in detect_intents("what is a black hole")
    assert "explain" in detect_intents("how does a battery work")


def test_intent_summary():
    assert "summary" in detect_intents("summarise the key points of the chapter")
    assert "summary" in detect_intents("give me a tldr of this topic")


def test_intent_coding():
    assert "coding" in detect_intents("debug this python code")
    assert "coding" in detect_intents("write a function in javascript")
    assert "coding" in detect_intents("what does this html do")


def test_intent_web_search():
    assert "web_search" in detect_intents(
        "search for the latest discoveries about black holes"
    )
    assert "web_search" in detect_intents("what happened in the news today")


def test_intent_youtube_url():
    assert "youtube" in detect_intents(
        "https://www.youtube.com/watch?v=abc123 explain it"
    )


def test_intent_translate():
    assert "translate" in detect_intents("translate bonjour to english")
    assert "translate" in detect_intents("traducir esta frase al ingles")


def test_intent_image_added_with_image():
    assert "image_analysis" in detect_intents("what does this say", has_image=True)


def test_intent_doc_chat_added_with_doc():
    assert "doc_chat" in detect_intents(
        "what are the quotes about diversity", has_doc=True
    )


def test_intent_worksheet_solver():
    assert "worksheet_solver" in detect_intents(
        "help me with question 3 on the worksheet"
    )
    assert "worksheet_solver" in detect_intents("solve this homework")


def test_intent_essay_feedback():
    assert "essay_feedback" in detect_intents("review my essay please")
    assert "essay_feedback" in detect_intents("improve this essay")


def test_intent_quote_extraction():
    assert "quote_extraction" in detect_intents(
        "find quotes about diversity in this pdf"
    )


def test_intent_geography():
    assert "geography" in detect_intents("what is the capital city of France")
    assert "geography" in detect_intents("explain how rivers erode the land")


def test_intent_formula():
    assert "formula" in detect_intents("what is the formula for area of a circle")


def test_intent_timeline():
    assert "timeline" in detect_intents("make a timeline of world war 2")


def test_intent_image_gen():
    assert "image_gen" in detect_intents("draw the solar system")
    assert "image_gen" in detect_intents("generate an image of a volcano")


def test_intent_multiple_intents():
    intents = detect_intents("quiz me on fractions and make flashcards")
    assert "quiz" in intents and "flashcard" in intents


def test_intent_no_false_positive_math():
    # "equation" in a biology context must not trigger maths
    intents = detect_intents("explain the equation for photosynthesis")
    assert "math" not in intents
    assert "explain" in intents


# ═══════════════════════ 2. Language detection ═══════════════════════════════


def test_language_detection():
    assert detect_message_language("안녕하세요") == "Korean"
    assert detect_message_language("こんにちは") == "Japanese"
    assert detect_message_language("你好") == "Chinese"
    assert detect_message_language("مرحبا") == "Arabic"
    assert detect_message_language("नमस्ते") == "Hindi"
    assert detect_message_language("vanakkam வணக்கம்") == "Tamil"
    assert detect_message_language("привет") == "Russian"
    assert detect_message_language("por favor ayúdame") == "Spanish"
    assert detect_message_language("bonjour merci") == "French"
    assert detect_message_language("danke schön bitte") == "German"
    assert detect_message_language("grazie per favore") == "Italian"


def test_language_detection_english_is_none():
    assert detect_message_language("hello how are you") is None
    assert detect_message_language("") is None


# ═══════════════════════ 3. Model selection ═════════════════════════════════

CONFIG = {
    "model": "gemma3:12b",
    "reasoning_model": "gemma3:12b",
    "vision_model": "gemma3:12b",
    "coding_model": "gemma3:12b",
    "fallback_model": "gemma3:12b",
}

# Legacy config — should still route but migrate to gemma for vision
LEGACY_CONFIG = {
    "reasoning_model": "qwen3:8b",
    "vision_model": "qwen2.5vl:3b",
    "coding_model": "qwen2.5-coder:7b",
    "fallback_model": "llama3.2:3b",
}

# Task-based 16 GB config: 4B normal, 9B hard, one at a time
HARD_CONFIG = {
    "model": "qwen3.5:4b",
    "reasoning_model": "qwen3.5:4b",
    "hard_model": "qwen3.5:9b",
    "vision_model": "qwen3.5:4b",
    "coding_model": "qwen3.5:4b",
    "fallback_model": "qwen3.5:9b",
}


def test_choose_models_plain_chat():
    # New single-model routing: all generation uses gemma
    assert choose_models(["chat"], CONFIG) == {
        "reasoning": "gemma3:12b",
        "fallback": "gemma3:12b",
    }
    # A different fallback_model is HONOURED — that's the offline safety net
    # (e.g. local qwen3.5 covering for a cloud main on a blocked network).
    assert choose_models(["chat"], LEGACY_CONFIG) == {
        "reasoning": "qwen3:8b",
        "fallback": "llama3.2:3b",
    }


def test_choose_models_coding_uses_coder():
    # Single model: coding uses same main model (no separate coder needed)
    assert choose_models(["coding"], CONFIG) == {
        "reasoning": "gemma3:12b",
        "fallback": "gemma3:12b",
    }
    # Coding specialist is OPT-IN: a distinct coding_model routes coding
    # messages to it, with the configured fallback as the safety net. This is
    # how a cloud coding model (e.g. openrouter:poolside/laguna-s-2.1:free)
    # takes coding work while the local model stays as the offline net.
    specialist = dict(CONFIG)
    specialist["coding_model"] = "openrouter:poolside/laguna-s-2.1:free"
    assert choose_models(["coding"], specialist) == {
        "reasoning": "openrouter:poolside/laguna-s-2.1:free",
        "fallback": "gemma3:12b",
    }
    # Non-coding intents ignore the specialist entirely
    assert choose_models(["chat"], specialist) == {
        "reasoning": "gemma3:12b",
        "fallback": "gemma3:12b",
    }
    # Legacy configs set coding_model explicitly — coding maps to the coder
    assert choose_models(["coding"], LEGACY_CONFIG) == {
        "reasoning": "qwen2.5-coder:7b",
        "fallback": "llama3.2:3b",
    }


def test_choose_models_vision():
    # Gemma is multimodal — vision points to same main model
    m = choose_models(["image_analysis", "explain"], CONFIG)
    assert m["vision"] == "gemma3:12b"
    assert m["reasoning"] == "gemma3:12b"
    # Legacy vision model is migrated to legacy main (or gemma if main is gemma)
    m2 = choose_models(["image_analysis", "explain"], LEGACY_CONFIG)
    assert m2["vision"] == "qwen3:8b"  # migrated to legacy main
    assert m2["reasoning"] == "qwen3:8b"


def test_choose_models_quiz():
    assert choose_models(["quiz"], CONFIG) == {
        "reasoning": "gemma3:12b",
        "fallback": "gemma3:12b",
    }


def test_choose_models_no_intent_is_empty():
    # New behaviour: empty intents still returns a default reasoning model (gemma)
    # so orchestrator never has zero models
    assert choose_models([], CONFIG) == {
        "reasoning": "gemma3:12b",
        "fallback": "gemma3:12b",
    }


def test_choose_models_hard_mode_switches_to_9b():
    # Normal chat stays on the fast 4B; fallback is the 9B safety net.
    assert choose_models(["chat"], HARD_CONFIG) == {
        "reasoning": "qwen3.5:4b",
        "fallback": "qwen3.5:9b",
    }
    # Deep thinking runs the 9B and falls back to the 4B, never itself.
    assert choose_models(["chat"], HARD_CONFIG, mode="think") == {
        "reasoning": "qwen3.5:9b",
        "fallback": "qwen3.5:4b",
    }
    # Coding follows hard mode when no distinct specialist is configured.
    assert (
        choose_models(["coding"], HARD_CONFIG, mode="think")["reasoning"]
        == "qwen3.5:9b"
    )


def test_choose_models_image_routing():
    # Ordinary image analysis uses the 4B multimodal model.
    m = choose_models(["image_analysis", "explain"], HARD_CONFIG)
    assert m["vision"] == "qwen3.5:4b"
    assert m["reasoning"] == "qwen3.5:4b"
    # Dense worksheet/OCR images upgrade to the 9B for both vision and solving.
    dense = choose_models(["image_analysis", "worksheet_solver"], HARD_CONFIG)
    assert dense["vision"] == "qwen3.5:9b"
    assert dense["reasoning"] == "qwen3.5:9b"
    assert dense["fallback"] == "qwen3.5:4b"
    # Hard mode uses the 9B for both image and answer.
    hard = choose_models(["image_analysis", "explain"], HARD_CONFIG, mode="think")
    assert hard["vision"] == "qwen3.5:9b"
    assert hard["reasoning"] == "qwen3.5:9b"
    # A stale qwen3-vl config is ignored in favour of the multimodal main.
    stale = dict(HARD_CONFIG, vision_model="qwen3-vl:4b-thinking")
    assert choose_models(["image_analysis"], stale)["vision"] == "qwen3.5:4b"
    # Text-only worksheet generation is also a hard task.
    ws = choose_models(["worksheet_generator"], HARD_CONFIG)
    assert ws["reasoning"] == "qwen3.5:9b"
    assert ws["fallback"] == "qwen3.5:4b"


def test_verified_math_notes_catch_algebra_sign_error():
    text = (
        "1) Solve for x:  3x + 5 = 20\n"
        "2) Solve for x:  7x - 4 = 2x + 21\n"
        "5) Solve for x:  (x/3) + 4 = 9"
    )
    notes = _verified_math_notes(text)
    assert "3x + 5 = 20 → x = 5" in notes
    assert "7x - 4 = 2x + 21 → x = 5" in notes
    assert "(x/3) + 4 = 9 → x = 15" in notes


# ═══════════════════════ 4. Streaming flow (all fakes) ══════════════════════


class FakeStream:
    """Streams a fixed token sequence then finishes."""

    def __init__(self, tokens, errors=None):
        self._tokens = tokens
        self._errors = errors or []

    async def __call__(self, model, system, message, context_window=4096, **kwargs):
        for i, t in enumerate(self._tokens):
            if i in self._errors:
                raise RuntimeError("ollama down")
            yield t


class FakeOllama:
    def __init__(self, tokens=("Hello", " world")):
        self.stream = FakeStream(tokens)
        self.complete_calls = 0

    async def complete(
        self,
        model,
        prompt,
        system="",
        max_tokens=2048,
        timeout=300.0,
        think=None,
        json_mode=False,
        context_window=4096,
    ):
        self.complete_calls += 1
        return '{"verified": true, "notes": "ok"}' if "fact" in prompt else ""

    async def unload_model(self, model):
        return True


class FakeMemory:
    async def retrieve(self, conversation_id, query, k=4):
        return []

    async def save(self, conversation_id, user_msg, ai_msg):
        return None

    async def get_profile(self):
        return {"subjects": {}, "last_active": None}


class FakeKB:
    async def search(self, message, n_results=5):
        return []


class FakeResearch:
    async def search(self, message, max_results=4):
        return []


class FakeYouTube:
    async def process(self, url):
        return {"title": "Test", "transcript": "hello"}


class FakeStudy:
    async def generate_quiz(self, topic, level, count, model):
        return None


class FakeCitation:
    def __init__(self):
        self.sources = []

    def register_sources(self, **kw):
        self.sources.append(kw)

    def parse_citations(self, text):
        return [], []

    def get_source_list(self):
        return []


@pytest.fixture
def fakes(monkeypatch):
    fake = {
        "ollama": FakeOllama(),
        "memory_svc": FakeMemory(),
        "_kb_svc": lambda: FakeKB(),
        "research_svc": FakeResearch(),
        "youtube_svc": FakeYouTube(),
        "study_svc": FakeStudy(),
        "citation_svc": FakeCitation(),
    }
    for name, obj in fake.items():
        monkeypatch.setattr(orch, name, obj)
    return fake


def _collect(agen):
    return [json.loads(c[6:]) for c in agen]


async def test_orchestrate_plain_chat_flow(fakes):
    events = _collect([c async for c in orchestrate("hello", "c1", config={})])
    types = [e["type"] for e in events]
    assert types[0] == "intent"
    assert "text" in types
    assert "done" in types
    assert "error" not in types
    assert types.count("text") == 2  # "Hello" + " world"


async def test_orchestrate_emits_intents_event(fakes):
    events = _collect(
        [c async for c in orchestrate("quiz me on maths", "c1", config={})]
    )
    intent_ev = events[0]
    assert "quiz" in intent_ev["content"]


async def test_citation_state_is_isolated_per_request(fakes, monkeypatch):
    instances = []

    class TrackingCitation(FakeCitation):
        def __init__(self):
            super().__init__()
            instances.append(self)

    monkeypatch.setattr(orch, "citation_svc", TrackingCitation())
    instances.clear()  # drop the template instance; count per-request clones

    async def _run(message):
        return _collect(
            [event async for event in orchestrate(message, "c1", config={})]
        )

    await asyncio.gather(_run("hello"), _run("hello again"))

    assert len(instances) == 2
    assert instances[0] is not instances[1]


async def test_orchestrate_image_generation_is_a_background_job(fakes, monkeypatch):
    from services import image_jobs as jobs_mod

    class FakeJobs:
        async def submit(self, prompt, **kwargs):
            return {
                "id": "img-job-1",
                "status": "queued",
                "prompt": prompt,
                "alt": "AI illustration: draw a volcano",
                "image": None,
            }

    monkeypatch.setattr(jobs_mod, "image_jobs", FakeJobs())
    events = _collect(
        [
            c
            async for c in orchestrate(
                "draw a volcano", "c1", config={"image_gen_enabled": True}
            )
        ]
    )
    job_events = [e for e in events if e["type"] == "image_job"]
    assert job_events and job_events[0]["content"]["id"] == "img-job-1"
    # The stream must finish without waiting for diffusion: no image frame
    # is emitted inline for a queued job.
    assert not [e for e in events if e["type"] == "image"]
    assert events[-1]["type"] == "done"


async def test_orchestrate_grounds_pending_diagram_without_waiting(fakes, monkeypatch):
    from services import diagram_service as diagram_mod

    class FakeDiagram:
        refine_called = False

        async def instant(self, prompt, visual_type=None):
            return {
                "type": "napkin",
                "prompt": prompt,
                "spec": {
                    "visual_type": "mindmap",
                    "title": "Unknown topic",
                    "nodes": [],
                    "edges": [],
                    "pending": True,
                },
            }

        def from_text(self, answer, prompt, visual_type=None):
            return {
                "type": "napkin",
                "prompt": prompt,
                "spec": {
                    "visual_type": "mindmap",
                    "title": "Grounded answer",
                    "nodes": [
                        {"id": "n1", "label": "First idea", "sub": ""},
                        {"id": "n2", "label": "Second idea", "sub": ""},
                        {"id": "n3", "label": "Third idea", "sub": ""},
                    ],
                    "edges": [],
                },
            }

        async def refine(self, *_args, **_kwargs):
            FakeDiagram.refine_called = True

    monkeypatch.setattr(diagram_mod, "DiagramService", FakeDiagram)

    started = time.monotonic()
    events = _collect(
        [
            c
            async for c in orchestrate(
                "draw a diagram of an imaginary quantum flux",
                "c1",
                config={},
            )
        ]
    )
    elapsed = time.monotonic() - started

    diagrams = [e for e in events if e["type"] == "diagram"]
    assert diagrams
    final_spec = diagrams[-1]["content"]["spec"]
    assert final_spec["nodes"]
    assert final_spec.get("pending") is not True
    assert not FakeDiagram.refine_called
    assert elapsed < 2.0
    assert events[-1]["type"] == "done"


async def test_orchestrate_uses_fallback_when_primary_fails(fakes):
    # Primary model stream raises, fallback works
    def _bad_stream(model, system, message, context_window=4096, **kwargs):
        raise RuntimeError("down")

    async def _good_stream(model, system, message, context_window=4096, **kwargs):
        yield "recovered"

    fake_ollama = fakes["ollama"]
    fake_ollama.stream = _bad_stream
    # Second attempt (fallback) succeeds
    calls = {"n": 0}

    async def _flaky_stream(model, system, message, context_window=4096, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("down")
        yield "recovered"

    fake_ollama.stream = _flaky_stream
    events = _collect([c async for c in orchestrate("hello", "c1", config={})])
    assert events[-1]["type"] == "done"
    assert "recovered" in [e.get("content", "") for e in events if e["type"] == "text"]
    assert "error" not in [e["type"] for e in events]


async def test_orchestrate_emits_friendly_error_when_all_models_fail(fakes):
    def _fail_stream(model, system, message, context_window=4096, **kwargs):
        async def _gen():
            raise RuntimeError("ollama is down")
            yield

        return _gen()

    fakes["ollama"].stream = _fail_stream
    events = _collect([c async for c in orchestrate("hello", "c1", config={})])
    types = [e["type"] for e in events]
    assert "error" in types
    assert types[-1] == "done"
    error_text = next(e["content"] for e in events if e["type"] == "error")
    assert "AI engine" in error_text


async def test_orchestrate_saves_memory(fakes, monkeypatch):
    saved = []

    class Mem:
        async def retrieve(self, *a, **k):
            return []

        async def save(self, cid, user, ai, model=None):
            saved.append((cid, user, ai))

    monkeypatch.setattr(orch, "memory_svc", Mem())
    _collect(
        [c async for c in orchestrate("hello", "c1", config={"memory_enabled": True})]
    )
    assert saved and saved[0][0] == "c1"
    assert saved[0][1] == "hello"
    assert saved[0][2] == "Hello world"


async def test_orchestrate_skips_extras_when_response_short(fakes):
    fakes["ollama"] = FakeOllama(tokens=("hi",))
    events = _collect([c async for c in orchestrate("hello", "c1", config={})])
    kinds = [e["type"] for e in events]
    assert "extras" not in kinds
    assert "suggestions" not in kinds


async def test_orchestrate_image_flow(fakes, monkeypatch):
    seen = {}

    class Img:
        async def analyse(self, data, mime, model):
            seen["model"] = model
            return "DESCRIPTION: a worksheet about fractions"

    monkeypatch.setattr(orch, "image_svc", Img())
    events = _collect(
        [
            c
            async for c in orchestrate(
                "answer this", "c1", image_data=b"x", image_mime="image/png", config={}
            )
        ]
    )
    types = [e["type"] for e in events]
    assert "image_analysis" in events[0]["content"]
    # Model-agnostic: whatever the configured main model is (qwen3.5:9b today)
    assert seen["model"] == orch.MODELS["main"]
    assert "tool" in types


# ═══════════════════════ 5. System prompt building ══════════════════════════


def test_build_system_prompt_contains_student_name():
    p = _build_system_prompt(
        ["chat"], None, None, None, "", None, {"student_name": "Amy", "student_age": 12}
    )
    assert "Amy" in p


def test_build_system_prompt_quiz_mode():
    p = _build_system_prompt(["quiz"], None, None, None, "", None, {})
    assert "QUIZ MODE" in p


def test_build_system_prompt_math_mode():
    p = _build_system_prompt(["math"], None, None, None, "", None, {})
    assert "MATHS MODE" in p


def test_build_system_prompt_think_mode():
    p = _build_system_prompt(["chat"], None, None, None, "", None, {})
    # mode adjustments are appended by orchestrate(), not the builder
    assert "THINK MODE" not in p


def test_build_system_prompt_deep_mode_suppresses_mastery_loop():
    p = _build_system_prompt(
        ["math", "explain"], None, None, None, "", None, {}, mode="think"
    )
    assert "SOLVE THE ACTUAL QUESTION" in p
    assert "What next?" in p  # only in the negative instruction
    assert "MASTERY LOOP" not in p
    assert "SVG" in p  # explicit "do not draw" instruction


def test_build_system_prompt_doc_text():
    p = _build_system_prompt(
        ["doc_chat"], None, None, "Chapter text here", "", None, {}
    )
    assert "Chapter text here" in p


def test_build_system_prompt_web_results():
    results = [{"title": "T1", "snippet": "S1"}]
    p = _build_system_prompt(["web_search"], results, None, None, "", None, {})
    assert "T1" in p


# ═══════════════════════ 6. Parsers & helpers ═══════════════════════════════


def test_sse_format():
    assert _sse({"type": "done"}) == 'data: {"type": "done"}\n\n'


async def test_generate_suggestions_parses_numbered_lines():
    async def _fake_complete(
        model,
        prompt,
        system="",
        max_tokens=2048,
        timeout=300.0,
        think=None,
        json_mode=False,
        context_window=4096,
    ):
        return "1. What happens next?\n2. Why is the sky blue?\n3. Can you show me an example?"

    import services.orchestrator as o

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(o.ollama, "complete", _fake_complete)
    try:
        sugg = await _generate_suggestions("q", "a")
        assert sugg is not None and len(sugg) == 3
        assert all(not s[0].isdigit() for s in sugg)  # numbering stripped
    finally:
        monkeypatch.undo()


async def test_generate_suggestions_fails_gracefully():
    async def _boom(
        model,
        prompt,
        system="",
        max_tokens=2048,
        timeout=300.0,
        think=None,
        json_mode=False,
        context_window=4096,
    ):
        raise RuntimeError("nope")

    import services.orchestrator as o

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(o.ollama, "complete", _boom)
    try:
        assert await _generate_suggestions("q", "a") is None
    finally:
        monkeypatch.undo()


# ═════════════ 7. Visual tool routing + copied-example SVG guard ════════════
# Regression: "can you generate more questions based on this concept but alot
# harder" came back as a verbatim copy of the diagram example that used to
# live in the system prompt (60°/15° "ANGLES FROM ONE VERTEX") instead of an
# answer — and an explicit "generate an image" ask was swapped for a vector
# diagram.


COPIED_EXAMPLE_SVG = (
    '<svg width="520" height="340" viewBox="0 0 520 340" '
    'xmlns="http://www.w3.org/2000/svg" style="background:#fafafa;border-radius:16px">'
    '<rect width="100%" height="100%" fill="#fafafa" rx="16"/>'
    '<g transform="translate(260,180)"><circle r="3" fill="#7c6af7"/>'
    '<path d="M 100 0 A 100 100 0 0 0 50 -86.6" fill="none" stroke="#7c6af7" '
    'stroke-width="2.5"/><text x="70" y="-35" font-size="13" font-weight="700" '
    'fill="#7c6af7">60°</text>'
    '<path d="M 80 0 A 80 80 0 0 0 56.5 -56.5" fill="none" stroke="#f59e0b" '
    'stroke-width="2.5" stroke-dasharray="6 4"/>'
    '<text x="45" y="-15" font-size="11" fill="#f59e0b">15°</text></g>'
    '<text x="260" y="30" text-anchor="middle" font-size="11" '
    'letter-spacing="0.1em" fill="#5f6368">ANGLES FROM ONE VERTEX</text></svg>'
)


def test_intent_image_gen_phrases():
    for ask in (
        "generate an image of a volcano",
        "make me an image of a black hole",
        "create a picture of the water cycle",
        "draw the solar system",
        "can you sketch a poster of the lungs",
    ):
        assert "image_gen" in detect_intents(ask), ask


def test_intent_text_only_request_is_not_visual():
    # The request that produced the bogus SVG — no image/diagram was asked for.
    intents = detect_intents(
        "can you generate more questions based on this concept but alot harder"
    )
    assert "image_gen" not in intents
    assert "diagram" not in intents


def test_pick_visual_tool_image_ask_beats_diagram():
    message = "generate an image of a diagram of the water cycle"
    intents = detect_intents(message)
    assert "image_gen" in intents and "diagram" in intents
    picked = orch._pick_visual_tool(list(intents), message, has_image=False)
    assert "image_gen" in picked
    assert "diagram" not in picked


def test_pick_visual_tool_diagram_ask_beats_image_gen():
    message = "draw a diagram of the water cycle"
    intents = detect_intents(message)
    assert "image_gen" in intents and "diagram" in intents
    picked = orch._pick_visual_tool(list(intents), message, has_image=False)
    assert "diagram" in picked
    assert "image_gen" not in picked


def test_pick_visual_tool_never_regenerates_an_attached_photo():
    intents = orch._pick_visual_tool(
        ["image_analysis", "image_gen"], "draw this photo", has_image=True
    )
    assert "image_gen" not in intents
    assert "image_analysis" in intents


def test_prompt_has_no_finished_example_to_copy():
    p = _build_system_prompt(["chat"], None, None, None, "", None, {})
    assert "ANGLES FROM ONE VERTEX" not in p  # old worked example, removed
    assert "M 100 0 A 100 100 0 0 0 50 -86.6" not in p
    # Diagrams are now opt-in via the specialist, not hand-drawn on every reply
    assert "ALWAYS include a clear visual diagram" not in p
    assert "Never output SVG, mermaid, HTML or box-drawing yourself" in p


def test_svg_filter_swallows_the_copied_example():
    filt = orch._SvgFenceFilter()
    out = (
        filt.feed(f"Answer first.\n```svg {COPIED_EXAMPLE_SVG}```\nDone.")
        + filt.flush()
    )
    assert "ANGLES FROM ONE VERTEX" not in out
    assert "Answer first." in out and "Done." in out


def test_svg_filter_keeps_a_real_diagram():
    real = '<svg width="520" height="280"><text>Q = 255°</text></svg>'
    filt = orch._SvgFenceFilter()
    out = filt.feed(f"```svg {real}```") + filt.flush()
    assert out == f"```svg {real}```"


def test_svg_filter_streams_prose_token_by_token():
    # Prose must never be held back while waiting for a fence that may come.
    filt = orch._SvgFenceFilter()
    pieces = [filt.feed(c) for c in "Hello there, student."]
    got = "".join(pieces) + filt.flush()
    assert got == "Hello there, student."


def test_svg_filter_handles_arbitrary_chunking():
    # Tokens may split the fence marker itself: "```" then "svg …```" (and the
    # closing marker may straddle two tokens too).
    stream = f"Look:\n```svg {COPIED_EXAMPLE_SVG}```\nHope that helps."
    filt = orch._SvgFenceFilter()
    got = ""
    for i in range(0, len(stream), 7):
        got += filt.feed(stream[i : i + 7])
    got += filt.flush()
    assert "ANGLES FROM ONE VERTEX" not in got
    assert "Look:" in got and "Hope that helps." in got


def test_svg_filter_releases_an_unclosed_fence():
    filt = orch._SvgFenceFilter()
    filt.feed("```svg <svg><text>keep me</text></svg>")
    assert filt.flush() == "```svg <svg><text>keep me</text></svg>"


def test_svg_filter_releases_held_backticks_at_end_of_stream():
    filt = orch._SvgFenceFilter()
    held = filt.feed("inline code `x`")
    assert held + filt.flush() == "inline code `x`"  # nothing lost, just delayed
    assert not held.endswith("`")  # a lone trailing backtick is held back


def test_flashcard_image_ask_keeps_both_intents():
    """'make a flashcard image' must not error: flashcards AND a real image.

    Regression: combined asks used to collide — the visual-tool chooser or an
    intent clash surfaced an error instead of generating both.
    """
    message = "make a flashcard image of the heart"
    intents = detect_intents(message)
    assert "flashcard" in intents, intents
    assert "image_gen" in intents, intents

    picked = orch._pick_visual_tool(list(intents), message, has_image=False)
    # explicit "image" wording → the real image generator runs…
    assert "image_gen" in picked
    # …and flashcards are untouched by the visual-tool filter
    assert "flashcard" in picked


@pytest.mark.parametrize(
    "ask",
    [
        "quiz me on fractions and make an image of a fraction wall",
        "make a worksheet with images of triangles",
        "flashcards with pictures of the solar system",
    ],
)
def test_content_intents_survive_the_visual_tool_filter(ask):
    intents = detect_intents(ask)
    assert intents, ask
    picked = orch._pick_visual_tool(list(intents), ask, has_image=False)
    # nothing but a visual tool may be dropped
    dropped = set(intents) - set(picked)
    assert dropped <= {"image_gen", "diagram", "image_analysis"}, dropped


# ═══════ 8. Combined asks: image + flashcard/quiz must not contradict ════════
# Regression: "make a flashcard image" activated FLASHCARD MODE and IMAGE
# GENERATION MODE at once — the model then answered "which would you prefer?"
# or "I can't generate images" while an image job ran anyway.


def test_prompt_image_mode_is_primary_and_last():
    p = _build_system_prompt(
        ["worksheet_generator", "flashcard", "image_gen"],
        None,
        None,
        None,
        "",
        None,
        {},
    )
    # The image contract must override every earlier mode block.
    assert "IMAGE GENERATION MODE (PRIMARY DELIVERABLE)" in p
    assert "never say you cannot create or generate images" in p
    assert "NEVER ask the student to choose" in p
    # Conflicting widget contracts are suppressed so the caption has one job.
    assert "FLASHCARD MODE" not in p
    assert "QUIZ MODE" not in p
    # Small models weight the last instruction most — image mode must come
    # after the other mode blocks and before the always-on accuracy rules.
    assert p.index("IMAGE GENERATION MODE") > p.index("WORKSHEET GENERATOR MODE")
    assert p.index("IMAGE GENERATION MODE") < p.index("ACCURACY RULES")


def test_prompt_image_mode_alone_has_no_other_format_note():
    p = _build_system_prompt(["image_gen"], None, None, None, "", None, {})
    assert "PRIMARY DELIVERABLE" in p
    assert "FLASHCARD MODE" not in p
    assert "QUIZ MODE" not in p


def test_default_config_matches_resolved_models():
    # Every code path that reads MODELS directly must point at the same model
    # the config routes to — otherwise call sites dial a model that isn't
    # installed and Ollama answers 404 ("ARIA's AI engine isn't responding").
    from models.database import DEFAULT_CONFIG, MODELS

    assert DEFAULT_CONFIG["model"] == MODELS["main"]
    assert DEFAULT_CONFIG["reasoning_model"] == MODELS["main"]
    assert DEFAULT_CONFIG["hard_model"] == MODELS["hard"]
    assert DEFAULT_CONFIG["vision_model"] == MODELS["main"]
    assert DEFAULT_CONFIG["embedding_model"] == MODELS["embedding"]


def test_prompt_image_ask_suppresses_conflicting_widget_modes():
    # Regression: "make a flashcard image" kept FLASHCARD MODE in the prompt,
    # so the reply asked "which would you prefer?" / "I can't generate images"
    # while an image job ran anyway. The intent survives (extras parser is
    # untouched) but its prompt contract is suppressed.
    for intents, widget in (
        (["flashcard", "image_gen"], "FLASHCARD MODE"),
        (["quiz", "image_gen"], "QUIZ MODE"),
        (["notes", "image_gen"], "NOTES MODE"),
        (["exam_sim", "image_gen"], "EXAM SIMULATION MODE"),
    ):
        p = _build_system_prompt(intents, None, None, None, "", None, {})
        assert "PRIMARY DELIVERABLE" in p, intents
        assert widget not in p, (intents, widget)

    # Without an image, widgets are still emitted as before.
    p = _build_system_prompt(["flashcard"], None, None, None, "", None, {})
    assert "FLASHCARD MODE" in p
    assert "IMAGE GENERATION MODE" not in p


def test_pick_visual_tool_keeps_content_intents_for_combined_asks():
    # The visual filter only ever drops visual tools — widget intents stay so
    # the extras parser and history summaries keep working.
    msg = "make a flashcard image"
    intents = detect_intents(msg)
    assert "image_gen" in intents and "flashcard" in intents
    picked = orch._pick_visual_tool(list(intents), msg, has_image=False)
    assert "image_gen" in picked
    assert "flashcard" in picked


def test_pick_visual_tool_keeps_widgets_when_no_image_asked():
    msg = "make flashcards about the water cycle"
    picked = orch._pick_visual_tool(detect_intents(msg), msg, has_image=False)
    assert "flashcard" in picked


def test_prompt_never_ships_a_copyable_svg_skeleton():
    # Regression: the chat prompt carried a full SVG example + "FORMAT
    # PREFERENCE: 1. ```svg". The 4B model pasted recipes like it instead of
    # answering, even when the student asked for a generated image. Diagrams
    # are rendered by the specialist, so the chat prompt must carry no SVG.
    for intents in (["chat"], ["image_gen"], ["diagram"], ["flashcard", "image_gen"]):
        p = _build_system_prompt(intents, None, None, None, "", None, {})
        assert "<svg width=" not in p, intents
        assert "```svg" not in p, intents
        assert "```mermaid" not in p, intents
        assert "FORMAT PREFERENCE (in order)" not in p, intents
