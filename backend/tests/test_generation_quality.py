"""Regression tests for clean, Claude-style generation.

Covers the flashcard/quiz duplication bug (raw machine lines were streamed
into the chat *and* rendered as a widget) plus the output-polish contract.
"""

import asyncio

from services.orchestrator import (
    _build_system_prompt,
    _FullwidthCitationFilter,
    _generate_extras,
    _TextPolishFilter,
)
from services.study_service import StudyService

S = StudyService()


def _polish(raw: str, modes: set[str] | None = None) -> str:
    f = _TextPolishFilter(modes or set())
    return f.feed(raw) + f.flush()


# ── Flashcards ───────────────────────────────────────────────────────────────


def test_parse_flashcards_accepts_new_and_legacy_formats():
    raw = (
        "FLASHCARD: What is H2O? ||| Water.\n"
        "FLASHCARD: What is CO2? ||| Carbon dioxide.\n"
        "FRONT: What is NaCl? | BACK: Sodium chloride.\n"
        "**FRONT:** What is O2? | **BACK:** Oxygen.\n"
        "**FRONT**: What is N2? | **BACK**: Nitrogen.\n"
    )
    cards = S._parse_flashcards(raw)
    fronts = [c["front"] for c in cards]
    assert len(cards) == 5
    assert "What is H2O?" in fronts
    assert "What is O2?" in fronts
    assert cards[0] == {"front": "What is H2O?", "back": "Water."}


def test_parse_flashcards_json_fallback_and_dedupe():
    raw = '[{"front": "Q1", "back": "A1"}, {"front": "q1", "back": "A1 again"}]'
    cards = S._parse_flashcards(raw)
    assert cards == [{"front": "Q1", "back": "A1"}]


def test_parse_flashcards_schema_object():
    raw = '{"cards":[{"front":"What is H2O?","back":"Water."},{"front":"What is CO2?","back":"Carbon dioxide."}]}'
    cards = S._parse_flashcards(raw)
    assert cards == [
        {"front": "What is H2O?", "back": "Water."},
        {"front": "What is CO2?", "back": "Carbon dioxide."},
    ]


def test_parse_flashcards_recovers_malformed_local_json():
    # Actual Qwen 4B output when Ollama lacks schema-constrained decoding:
    # a stray bare token before the closing brace. Recover the real cards.
    raw = (
        '{"cards":[{"front":"What is H2O?","back":"Water."},'
        '{"front":"What is CO2?","back":"Carbon dioxide.","forward"},'
        '{"front":"What is O2?","back":"Oxygen."}]}'
    )
    cards = S._parse_flashcards(raw)
    assert len(cards) == 3
    assert cards[1] == {"front": "What is CO2?", "back": "Carbon dioxide."}


def test_parse_flashcards_strips_json_fences():
    raw = '```json\n{"cards":[{"front":"Q1","back":"A1"}]}\n```'
    assert S._parse_flashcards(raw) == [{"front": "Q1", "back": "A1"}]


def test_parse_quiz_schema_object():
    raw = (
        '{"questions":[{"question":"2+2?","options":["3","4","5","6"],'
        '"correct":"B","explanation":"2+2=4"}]}'
    )
    qs = S._parse_quiz(raw)
    assert qs == [
        {
            "question": "2+2?",
            "options": ["3", "4", "5", "6"],
            "correct": "B",
            "explanation": "2+2=4",
        }
    ]


def test_parse_quiz_strips_fences_and_trailing_commas():
    raw = (
        "```json\n"
        '{"questions":[{"question":"2+2?","options":["3","4","5","6"],'
        '"correct":"B","explanation":"2+2=4"},]}\n'
        "```"
    )
    qs = S._parse_quiz(raw)
    assert len(qs) == 1
    assert qs[0]["correct"] == "B"


def test_quiz_numeric_repair_uses_explanation_value():
    from services.study_service import _repair_quiz_numeric

    questions = [
        {
            "question": "If 10% of energy is transferred, how much energy reaches the eagle?",
            "options": ["25000", "2500", "250", "25"],
            "correct": "",
            "explanation": "Eagle gets 2.5 kJ, so the producers captured 2500 kJ.",
        },
        {
            "question": "How much energy reaches the osprey?",
            "options": ["480", "48", "4.8", "0.48"],
            "correct": "",
            "explanation": "Small fish 480 J, large fish 48 J, osprey receives 4.8 J.",
        },
    ]
    fixed = _repair_quiz_numeric(questions)
    assert fixed[0]["correct"] == "B"
    assert fixed[1]["correct"] == "C"


def test_quiz_numeric_repair_solves_energy_transfer_questions():
    from services.study_service import _repair_quiz_numeric

    questions = [
        {
            "question": (
                "In a food chain of grass, rabbit, and fox, the producer contains "
                "10,000 J. How much energy is available to the secondary consumer (fox)?"
            ),
            "options": ["250 J", "10", "4,000 J", "8,000 J"],
            "correct": "B",
            "explanation": "Energy transfer follows a 10% rule.",
        },
        {
            "question": (
                "A hawk eats 500 J of food from a snake. How much energy does it "
                "gain for growth and metabolism?"
            ),
            "options": ["25 J", "10", "450 J", "980 J"],
            "correct": "B",
            "explanation": "Only about 10% of consumed energy is transferred.",
        },
    ]
    fixed = _repair_quiz_numeric(questions)
    assert fixed[0]["correct"] == "B"
    assert "100 J" in fixed[0]["options"]
    assert "100 J" in fixed[0]["explanation"]
    assert fixed[1]["correct"] == "B"
    assert "50 J" in fixed[1]["options"]
    assert "50 J" in fixed[1]["explanation"]


def test_parse_quiz_repairs_options_closed_after_first_item():
    from services.study_service import StudyService

    text = """{
"questions":[
{"question":"What is the primary product of photosynthesis?","options":["Glucose"],"Oxygen","Carbon Dioxide","Water"],"correct":"A","explanation":"Glucose is the sugar produced."},
{"question":"Which gas do plants absorb for photosynthesis?","options":["Nitrogen"],"Oxygen","Carbon Dioxide","Hydrogen"],"correct":"C","explanation":"Carbon dioxide is the raw material."}
]
}"""
    qs = StudyService()._parse_quiz(text)
    assert len(qs) == 2
    assert qs[0]["options"] == ["Glucose", "Oxygen", "Carbon Dioxide", "Water"]
    assert qs[1]["correct"] == "C"


def test_quiz_quality_rejects_self_correcting_explanation():

    from services.study_service import _quiz_quality_problem

    bad = {
        "question": "Grass has 50 kJ. How much energy reaches the fox after two transfers?",
        "options": ["5", "25", "45", "6"],
        "correct": "D",
        "explanation": (
            "Wait, 10% of 50 is 0.5, so none of the options match. "
            "Let's adjust the producer to 600 kJ so the fox gets 6 kJ."
        ),
    }
    assert _quiz_quality_problem(bad) == "self-correction in explanation"

    good = {
        "question": "Grass has 600 kJ. How much energy reaches the fox after two transfers?",
        "options": ["5", "25", "45", "6"],
        "correct": "D",
        "explanation": "Grass 600 kJ gives rabbits 60 kJ and foxes 6 kJ.",
    }
    assert _quiz_quality_problem(good) == ""


def test_quiz_math_repair_fixes_wrong_letter_and_missing_option():
    from services.study_service import _repair_quiz_math

    questions = [
        {
            "question": "Solve for y: 2y + 9 = 23",
            "options": ["8", "10", "7", "6"],
            "correct": "B",
            "explanation": "2y = 14, so y = 7.",
        },
        {
            "question": "Solve for x: 3x - 5 = 10",
            "options": ["2", "4", "6", "7"],
            "correct": "B",
            "explanation": "3x = 15, so x = 5.",
        },
    ]
    fixed = _repair_quiz_math(questions)
    assert fixed[0]["correct"] == "C"
    assert fixed[1]["correct"] in {"A", "B", "C", "D"}
    assert fixed[1]["options"][ord(fixed[1]["correct"]) - 65] == "5"


def test_flashcard_stream_hides_raw_cards_but_extras_still_parse():
    raw = (
        "The water cycle moves water through evaporation, condensation, "
        "precipitation and collection.\n\n"
        "FLASHCARD: What is evaporation? ||| Liquid water turns into vapour.\n"
        "FLASHCARD: What is condensation? ||| Vapour cools into droplets.\n"
        "Next: try drawing the cycle.\n"
    )
    visible = _polish(raw, {"flashcard"})
    assert "The water cycle moves water" in visible
    assert "FLASHCARD" not in visible
    assert "Next:" not in visible

    extras = asyncio.run(
        _generate_extras(["flashcard"], "water cycle", raw, "test-model", {})
    )
    assert len(extras["flashcards"]) == 2
    assert extras["flashcards"][0]["front"] == "What is evaporation?"


def test_flashcard_only_output_gets_a_fallback_visible_line():
    # The orchestrator adds this line when the whole answer was the now-hidden
    # machine block; verify the block really does disappear.
    raw = "FLASHCARD: What is A? ||| A thing.\n"
    assert _polish(raw, {"flashcard"}).strip() == ""


# ── Quizzes ──────────────────────────────────────────────────────────────────


def test_next_as_prose_transition_is_kept():
    raw = (
        "Water evaporates. Next, the vapour cools into clouds.\n"
        "Next: try drawing the cycle.\n"
    )
    visible = _polish(raw, {"flashcard"})
    assert "Next, the vapour cools into clouds." in visible
    assert "Next: try drawing" not in visible


def test_image_caption_is_short_and_has_no_next_footer():
    raw = (
        "A fluffy red panda sits at a desk with a pencil and notebook.\n"
        "Next: try drawing just the face.\n"
    )
    visible = _polish(raw, {"image_gen"})
    assert "fluffy red panda" in visible
    assert "Next:" not in visible

    prompt = _build_system_prompt(["image_gen"], [], None, None, "", [], {})
    assert "describe what the image shows in 1-2 sentences" in prompt
    assert "Do not narrate the generation process" in prompt
    assert "never say you cannot create or generate images" in prompt


def test_quiz_stream_hides_questions_and_answers():
    raw = (
        "This quiz checks the water cycle.\n\n"
        "Q1: What is evaporation?\n"
        "A) Liquid to gas\n"
        "B) Gas to liquid\n"
        "C) Freezing\n"
        "D) Melting\n"
        "Correct Answer: A\n"
        "Explanation: Heat gives molecules energy.\n"
        "Next: try the next quiz.\n"
    )
    visible = _polish(raw, {"quiz"})
    assert "This quiz checks the water cycle." in visible
    for banned in ("Q1:", "A)", "B)", "Correct Answer", "Explanation:", "Next:"):
        assert banned not in visible


# ── General Claude-style polish ──────────────────────────────────────────────


def test_filler_openers_and_tails_removed():
    raw = (
        "Sure! Here is a clear answer.\n\n\n\n"
        "It has two paragraphs.\n\n"
        "I hope this helps!\n"
    )
    visible = _polish(raw)
    assert visible.startswith("Here is a clear answer.")
    assert "Sure" not in visible
    assert "I hope this helps" not in visible
    assert "\n\n\n" not in visible


def test_indentation_inside_code_fences_is_preserved():
    raw = "Here is code:\n\n```python\ndef f():\n    return 1\n```\n"
    visible = _polish(raw)
    assert "    return 1" in visible


def test_fullwidth_citation_brackets_are_normalised():
    raw = "The sky is blue【[5]】 and scatters【2】 light.\n"
    visible = _polish(raw)
    assert "【" not in visible and "】" not in visible
    assert "[5]" in visible
    assert "[2]" in visible


def test_fullwidth_citation_filter_is_streaming_safe():
    f = _FullwidthCitationFilter()
    # Normal prose is not buffered.
    assert f.feed("Hello") == "Hello"
    assert f.feed(" world") == " world"
    # A split wrapper is held only while it could still become a citation.
    assert f.feed(" 【[") == " "
    assert f.feed("5]】") == "[5]"
    assert f.flush() == ""
    # Full wrapper in one token.
    f2 = _FullwidthCitationFilter()
    assert f2.feed("A 【2】 B") == "A [2] B"


def test_filter_is_boundary_safe_for_any_token_split():
    raw = "FLASHCARD: What is A? ||| A thing.\nA clear explanation.\nNext: nope.\n"
    expected = _polish(raw, {"flashcard"})
    for size in (1, 2, 3, 7, 100):
        f = _TextPolishFilter({"flashcard"})
        out = ""
        for i in range(0, len(raw), size):
            out += f.feed(raw[i : i + size])
        out += f.flush()
        assert out == expected


# ── Prompt contract ──────────────────────────────────────────────────────────


def test_flashcard_prompt_uses_machine_format_and_skips_mastery_loop():
    prompt = _build_system_prompt(["flashcard"], [], None, None, "", [], {})
    assert "FLASHCARD: <front> ||| <back>" in prompt
    assert "STRUCTURED GENERATION MODE" in prompt
    assert "MASTERY LOOP" not in prompt
    assert "FINAL STYLE CONTRACT" in prompt


def test_factual_lookup_prompt_skips_mastery_loop():
    prompt = _build_system_prompt(["factual_lookup"], [], None, None, "", [], {})
    assert "FACTUAL LOOKUP MODE" in prompt
    assert "MASTERY LOOP" not in prompt
    assert "FINAL STYLE CONTRACT" in prompt


def test_direct_explanation_prompt_skips_mastery_loop():
    prompt = _build_system_prompt(
        ["explain"], [], None, None, "", [], {}, direct_answer=True
    )
    assert "DIRECT ANSWER MODE" in prompt
    assert "MASTERY LOOP" not in prompt
    assert "FINAL STYLE CONTRACT" in prompt


def test_full_tutoring_prompt_keeps_mastery_loop():
    prompt = _build_system_prompt(["explain"], [], None, None, "", [], {})
    assert "DIRECT ANSWER MODE" not in prompt
    assert "MASTERY LOOP" in prompt


def test_image_mode_drops_fabricated_image_links():
    # The real generated image is attached by the app after the text. A link
    # invented by the model would show a broken or unrelated picture instead.
    raw = (
        "A fluffy red panda sits at a desk.\n"
        "https://fake.example/rp.png\n"
        "![red panda](https://fake.example/rp2.jpg)\n"
    )
    visible = _polish(raw, {"image_gen"})
    assert "fluffy red panda" in visible
    assert "fake.example" not in visible
