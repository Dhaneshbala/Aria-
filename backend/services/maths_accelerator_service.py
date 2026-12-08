"""Maths Accelerator — stage-aware selective-school maths practice (§14A).

Banks for every NSW stage, resolution per account:

- The student's school grade resolves to a NSW stage (K→ES1 … 11-12→S6)
  via ``stage_service``; ES1/S1 share the S1 bank (same early-numeracy
  scope). A subject-level extension stream bumps the stage forward once,
  per the product rule: Stage N extension ⇒ Stage N+1 material.
- Within a bank: **Foundation** = fluency pace, **Selective** = exam
  style (multi-step, NESA verbs, one deliberate trap).
- **Extension** tier serves the NEXT stage's bank (Stage 5 student →
  Stage 6 bank; Stage 6 student → Extension 1 bridge bank) and is GATED:
  the student's maths outcomes at their current stage must all be
  'confident' in the Syllabus tracker first. Admins bypass.

Each generated question carries: question, marks, solution_steps[],
trap, shortcut, answer. Works offline: if the LLM is unavailable,
deterministic fallback sets are returned so the UI + tests never break.

Note on outcome codes: codes are only filled where verified (the
original Stage 5 bank kept its MA5-* codes). The other banks describe
alignment in ``focus`` text instead — invented outcome codes are worse
than none.
"""

import json
import logging
import os
import re
import tempfile
import threading
import uuid as _uuid
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger(__name__)

DATA_DIR = Path(os.environ.get("ARIA_DATA_DIR", Path.home() / ".aria_data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
MASTERY_FILE = DATA_DIR / "maths_mastery.json"  # legacy path; see _mastery_file()

_LOCK = threading.RLock()


def _mastery_file() -> Path:
    """One mastery file per account (stage 2); base path in local mode."""
    from services.scoping import store_path

    return store_path("maths_mastery.json")


def _load_mastery() -> dict:
    with _LOCK:
        mastery_file = _mastery_file()
        if mastery_file.exists():
            try:
                data = json.loads(mastery_file.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}
        return {}


def _save_mastery(data: dict) -> None:
    with _LOCK:
        mastery_file = _mastery_file()
        mastery_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_fd, tmp_path = tempfile.mkstemp(
            dir=str(mastery_file.parent), prefix=".maths_mastery.tmp."
        )
        try:
            with open(tmp_fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(data, indent=2, ensure_ascii=False))
                f.flush()
                os.fsync(f.fileno())
            Path(tmp_path).replace(mastery_file)
        finally:
            p = Path(tmp_path)
            if p.exists():
                try:
                    p.unlink()
                except Exception:
                    pass


TIERS = {
    "foundation": {
        "name": "Foundation",
        "desc": "Fluency pace — speed + accuracy, single method",
        "marks_hint": "1-2 marks each",
        "tier_stage": "current",
    },
    "selective": {
        "name": "Selective",
        "desc": "Exam style — multi-step, command verbs, one deliberate trap",
        "marks_hint": "2-4 marks each",
        "tier_stage": "current",
    },
    "extension": {
        "name": "Extension",
        "desc": "Next stage's material — unlocks when your syllabus outcomes are confident",
        "marks_hint": "3-5 marks each",
        "tier_stage": "next",
    },
}

READING_AGE = {
    "ES1": "5-6 y.o.",
    "S1": "6-8 y.o.",
    "S2": "8-10 y.o.",
    "S3": "10-12 y.o.",
    "S4": "12-14 y.o.",
    "S5": "14-16 y.o.",
    "S6": "16-18 y.o.",
}


def _topic(
    tid: str, name: str, code: str, prereq: str, focus: str, code_year: bool = True
) -> dict:
    return {
        "id": tid,
        "name": name,
        "stage_code": code,
        "stage": stage_label_for(code, code_year),
        "prereq": prereq,
        "focus": focus,
    }


def stage_label_for(code: str, with_years: bool = True) -> str:
    """Band label with the year range attached, e.g. 'Stage 4 · Years 7-8'.
    Labels that carry their own range (China, US bands) come back as-is."""
    from services.stage_service import stage_label, stage_years

    label = stage_label(code)
    if not with_years:
        return label
    years = stage_years(code)
    if years and "·" not in label:
        return f"{label} · Years {years}"
    return label


def _country_bits() -> tuple:
    """(language, country, examples, currency) for the practice-set prompt."""
    try:
        from services.profile_service import get_effective

        prof = get_effective()
        return (
            prof["language"],
            prof["country_name"],
            prof["examples_hint"],
            prof["currency"],
        )
    except Exception:
        return "en", "Australia (NSW)", "Australian places, sports and prices", "AUD"


# ── Topic banks (by stage code) ─────────────────────────────────────────────
# Stage 5 keeps the original verified-bank shape (codes included).

TOPICS_S5 = [
    {
        "id": "quadratics",
        "name": "Quadratics",
        "stage_code": "S5",
        "stage": "Stage 5.3",
        "prereq": "Expanding & factorising",
        "focus": "Factorise, complete square, quadratic formula, discriminant, worded max/min",
        "outcomes": ["MA5-7NA", "MA5-8NA"],
    },
    {
        "id": "surds_indices",
        "name": "Surds & Indices",
        "stage_code": "S5",
        "stage": "Stage 5.3",
        "prereq": "Index laws (integer)",
        "focus": "Simplify surds, rationalise denominator, fractional/negative indices",
        "outcomes": ["MA5-5NA", "MA5-6NA"],
    },
    {
        "id": "simultaneous",
        "name": "Simultaneous Equations",
        "stage_code": "S5",
        "stage": "Stage 5.3",
        "prereq": "Linear graphs",
        "focus": "Elimination/substitution, linear+non-linear pairs, worded problems",
        "outcomes": ["MA5-7NA"],
    },
    {
        "id": "inequalities",
        "name": "Inequalities & Regions",
        "stage_code": "S5",
        "stage": "Stage 5.3",
        "prereq": "Solving linear equations",
        "focus": "Solve + graph, compound regions, sign-flip traps",
        "outcomes": ["MA5-8NA"],
    },
    {
        "id": "functions_graphs",
        "name": "Functions & Graphs",
        "stage_code": "S5",
        "stage": "Stage 5.3",
        "prereq": "Linear + quadratic graphs",
        "focus": "Parabola shifts, intercepts, axis of symmetry, sketch from equation",
        "outcomes": ["MA5-9NA"],
    },
    {
        "id": "trig_advanced",
        "name": "Advanced Trigonometry",
        "stage_code": "S5",
        "stage": "Stage 5.3",
        "prereq": "SOHCAHTOA, Pythagoras",
        "focus": "Exact values, sine/cosine rule, bearings, 3D-ish worded drops",
        "outcomes": ["MA5-6MG"],
    },
    {
        "id": "circle_geometry",
        "name": "Circle Geometry Proofs",
        "stage_code": "S5",
        "stage": "Stage 5.3",
        "prereq": "Angle facts",
        "focus": "Angle in semicircle, cyclic quads, give-a-reason proofs",
        "outcomes": ["MA5-3MG"],
    },
    {
        "id": "probability_advanced",
        "name": "Advanced Probability",
        "stage_code": "S5",
        "stage": "Stage 5.3",
        "prereq": "Tree diagrams",
        "focus": "With/without replacement, Venn + conditional taste, expected value",
        "outcomes": ["MA5-4SP"],
    },
]

TOPICS_S4 = [
    _topic(
        "s4_integers",
        "Computation with Integers",
        "S4",
        "Place value",
        "Negative adds/subtracts/multiplies, order of operations with negatives, worded temperature/altitude",
    ),
    _topic(
        "s4_fdp",
        "Fractions, Decimals & Percentages",
        "S4",
        "Times tables",
        "Four operations with fractions, percentage increase/decrease, recurring decimals taste",
    ),
    _topic(
        "s4_ratios",
        "Ratios & Rates",
        "S4",
        "Equivalent fractions",
        "Simplify ratios, divide a quantity in a ratio, speed & unit-rate worded problems",
    ),
    _topic(
        "s4_algebra",
        "Algebraic Techniques",
        "S4",
        "Mental arithmetic",
        "Substitute values, expand & factorise simple expressions, solve one-step-to-two-step linear equations",
    ),
    _topic(
        "s4_linear",
        "Linear Relationships",
        "S4",
        "Coordinates",
        "Plot from a rule, gradient & intercepts, horizontal/vertical lines, distance on the plane",
    ),
    _topic(
        "s4_pythag",
        "Pythagoras & Measurement",
        "S4",
        "Squares & roots",
        "Check right angles, find unknown sides, composite area, surface area of prisms",
    ),
    _topic(
        "s4_stats",
        "Single Variable Statistics",
        "S4",
        "Basic graphs",
        "Mean/median/mode/range, stem-and-leaf, reading graphs without being misled",
    ),
]

TOPICS_S3 = [
    _topic(
        "s3_operations",
        "Operations & Worded Problems",
        "S3",
        "Times tables",
        "Multi-digit + - × ÷, estimate then exact, order-of-operations taste, multi-step worded problems",
    ),
    _topic(
        "s3_fractions",
        "Fractions, Decimals & Percentages",
        "S3",
        "Sharing equally",
        "Compare unlike-denominator fractions, fraction-of-a-collection, f↔d↔p conversions, % of an amount",
    ),
    _topic(
        "s3_patterns",
        "Patterns & Algebra",
        "S3",
        "Number facts",
        "Order of operations, missing-number sentences, growing/shift patterns, find the rule",
    ),
    _topic(
        "s3_area",
        "Length, Perimeter & Area",
        "S3",
        "Using a ruler",
        "Perimeter of composite shapes, area of rectangles & triangles, mm/cm/m conversions",
    ),
    _topic(
        "s3_volume",
        "Volume & Capacity",
        "S3",
        "Counting cubes",
        "mL↔L, layer-counting volume of prisms, cm³ conversions",
    ),
    _topic(
        "s3_geometry",
        "Angles & 2D Shapes",
        "S3",
        "Shape names",
        "Angle types & sizes, classify triangles/quadrilaterals, translations & reflections on grids",
    ),
    _topic(
        "s3_stats",
        "Statistics & Graphs",
        "S3",
        "Tally charts",
        "Column/line/dot plots, choose the right graph for the data, median & range taste",
    ),
    _topic(
        "s3_chance",
        "Chance & Probability",
        "S3",
        "Fractions",
        "List all outcomes, describe chance as fractions ('1 in 6'), expected vs observed results",
    ),
]

TOPICS_S2 = [
    _topic(
        "s2_mental",
        "Mental Addition & Subtraction",
        "S2",
        "Counting to 100",
        "Partitioning, friendly numbers, two-digit + two-digit with regrouping, worded problems",
    ),
    _topic(
        "s2_tables",
        "Multiplication & Division Facts",
        "S2",
        "Skip counting",
        "Tables to 10, sharing vs grouping, remainders taste, real-world equal groups",
    ),
    _topic(
        "s2_fractions",
        "Fractions Basics",
        "S2",
        "Halves & quarters",
        "Halves/quarters/eighths, fraction of a collection, placing fractions on a number line",
    ),
    _topic(
        "s2_time",
        "Time & Calendars",
        "S2",
        "Counting minutes",
        "o'clock → 5-minute times, elapsed time, reading calendars & months",
    ),
    _topic(
        "s2_measure",
        "Length, Area & Mass",
        "S2",
        "Comparing objects",
        "cm and m, area by covering with square units, comparing kg/g",
    ),
    _topic(
        "s2_chance",
        "Data & Chance",
        "S2",
        "Sorting",
        "Column graphs & pictographs, likely/unlikely experiments, simple fair/not-fair games",
    ),
]

TOPICS_S1 = [
    _topic(
        "s1_counting",
        "Counting & Place Value",
        "S1",
        "Recognising numbers",
        "Count forwards/backwards past 100, teen numbers, tens & ones, compare bigger/smaller",
    ),
    _topic(
        "s1_add_sub",
        "Addition & Subtraction",
        "S1",
        "Counting on",
        "Doubles & near doubles, friends of ten, fact families, simple worded stories",
    ),
    _topic(
        "s1_patterns",
        "Skip Counting & Patterns",
        "S1",
        "Counting",
        "Count by 2s, 5s, 10s, growing patterns, find what comes next and why",
    ),
    _topic(
        "s1_shapes",
        "Shapes & Objects",
        "S1",
        "Everyday shapes",
        "Name 2D shapes & 3D objects, sides/corners/faces, position words & simple maps",
    ),
    _topic(
        "s1_measure",
        "Hands-on Measurement",
        "S1",
        "Comparing sizes",
        "Length with informal units, comparing masses by hefting, day & night time language",
    ),
    _topic(
        "s1_chance",
        "Chance Language",
        "S1",
        "Everyday events",
        "Will happen / won't / might happen, ordering everyday events by likelihood",
    ),
]

TOPICS_S6 = [
    _topic(
        "s6_functions",
        "Functions & Graphs",
        "S6",
        "Quadratics & transformations",
        "Transformations of curves, composite/inverse taste, sketching with parameters",
    ),
    _topic(
        "s6_trig",
        "Trigonometry & Radians",
        "S6",
        "Sine/cosine rules",
        "Arc length & sectors in radians, exact values, ambiguous-case sine rule",
    ),
    _topic(
        "s6_calculus",
        "Differentiation",
        "S6",
        "Gradients & exponentials",
        "First principles, chain/product/quotient rules, tangents, optimisation worded",
    ),
    _topic(
        "s6_explog",
        "Exponentials & Logarithms",
        "S6",
        "Index laws fluent",
        "e and natural logs, exponential graphs, growth & decay modelling",
    ),
    _topic(
        "s6_integration",
        "Integration Basics",
        "S6",
        "Differentiation",
        "Antiderivatives, definite integrals, areas under & between curves",
    ),
    _topic(
        "s6_stats",
        "Statistical Analysis",
        "S6",
        "Mean/SD taste",
        "Data displays & summaries, normal distribution intro, expectation & fairness",
    ),
    _topic(
        "s6_seq",
        "Sequences & Finance",
        "S6",
        "Linear patterns",
        "Arithmetic & geometric sums, compound interest, annuity-style applications",
    ),
    # Kept from the original Ext-bridge bank so existing mastery rows still resolve.
    {
        "id": "polynomials_intro",
        "name": "Polynomials (Intro)",
        "stage_code": "S6",
        "stage": stage_label_for("S6"),
        "prereq": "Quadratics factorised",
        "focus": "Cubic factor by grouping, remainder/factor theorem taste",
    },
]

TOPICS_EXT = [  # Extension 1 bridge — for students already at Stage 6
    _topic(
        "ext_proof",
        "Proof & Inequalities",
        "S6",
        "Stage 6 Advanced confident",
        "Prove identities/general statements, harder inequality arguments, justify every step",
    ),
    _topic(
        "ext_comb",
        "Permutations & Combinations",
        "S6",
        "Counting fluent",
        "Counting with restrictions, arrangements & selections, binomial expansion intro",
    ),
    _topic(
        "ext_trig",
        "Advanced Trig Identities",
        "S6",
        "Radians fluent",
        "Harder identities, compound-angle taste, exact-value derivations",
    ),
    _topic(
        "ext_polys",
        "Polynomials Deep Dive",
        "S6",
        "Factor theorem",
        "Remainder/factor theorems, root multiplicity, roots-vs-coefficients reasoning",
    ),
    _topic(
        "ext_calculus",
        "Further Calculus",
        "S6",
        "Differentiation fluent",
        "Inverse functions, related rates, harder applied differential problems",
    ),
]

TOPIC_BANKS = {
    "S1": TOPICS_S1,
    "S2": TOPICS_S2,
    "S3": TOPICS_S3,
    "S4": TOPICS_S4,
    "S5": TOPICS_S5,
    "S6": TOPICS_S6,
    "EXT": TOPICS_EXT,
}

# ES1 students share the S1 bank (same early-numeracy scope).
_ES1_MERGES_INTO = "S1"

ALL_TOPICS: list[dict] = [t for bank in TOPIC_BANKS.values() for t in bank]


def get_topic(topic_id: str) -> dict | None:
    return next((t for t in ALL_TOPICS if t["id"] == topic_id), None)


def topic_bank(code: str) -> list[dict]:
    return TOPIC_BANKS.get(_ES1_MERGES_INTO if code == "ES1" else code, [])


# ── Stage resolution for THIS account ───────────────────────────────────────


def _maths_stage() -> str:
    from services.stage_service import effective_stage

    return effective_stage("mathematics")


def _next_bank_code(stage_code: str) -> str:
    """The bank the Extension tier serves; 'EXT' beyond Stage 6 advanced."""
    from services.stage_service import next_stage

    nxt = next_stage(stage_code)
    if stage_code == "S6":
        return "EXT"
    return nxt or "EXT"


# ── Offline fallback bank (deterministic, exam-sharp) ────────────────────────

_FALLBACK: dict[str, dict[str, list[dict]]] = {
    "quadratics": {
        "foundation": [
            {
                "question": "Factorise fully: $x^2 + 7x + 12$",
                "marks": 2,
                "solution_steps": [
                    "Find two numbers that multiply to 12 and add to 7 → 3 and 4",
                    "Write as $(x+3)(x+4)$",
                    "Quick check: expand to confirm $x^2+7x+12$",
                ],
                "trap": "Sign trap: +12 with +7 means BOTH signs positive — not (x-3)(x-4).",
                "shortcut": "For $x^2+bx+c$, list factor pairs of c first, then match b.",
                "answer": "$(x+3)(x+4)$",
            },
            {
                "question": "Solve: $x^2 - 5x + 6 = 0$",
                "marks": 2,
                "solution_steps": [
                    "Factorise: find numbers multiplying to 6, adding to -5 → -2, -3",
                    "$(x-2)(x-3) = 0$",
                    "$x = 2$ or $x = 3$",
                ],
                "trap": "Don't divide by x — factorise, don't cancel roots away.",
                "shortcut": "Sum/product check: roots sum to 5, product 6.",
                "answer": "$x=2$ or $x=3$",
            },
        ],
        "selective": [
            {
                "question": "The product of two consecutive positive integers is 132. Form a quadratic equation and find the integers. [3 marks]",
                "marks": 3,
                "solution_steps": [
                    "Let integers be $n$ and $n+1$: $n(n+1) = 132$",
                    "$n^2 + n - 132 = 0$ → factorise: $(n+12)(n-11) = 0$",
                    "$n = 11$ (positive) → integers 11 and 12. Check: $11 \\times 12 = 132$ ✓",
                ],
                "trap": "Reject $n=-12$ explicitly — question says positive. Selective markers dock for unexplained rejection.",
                "shortcut": "$\\sqrt{132} \\approx 11.5$ — answer sits either side, saves trial time.",
                "answer": "11 and 12",
            },
            {
                "question": "For $kx^2 - 4x + 1 = 0$ to have no real roots, find the range of $k$. Justify with the discriminant. [3 marks]",
                "marks": 3,
                "solution_steps": [
                    "Discriminant $\\Delta = b^2-4ac = 16 - 4k$",
                    "No real roots ⟺ $\\Delta < 0$: $16 - 4k < 0$",
                    "$k > 4$. (If $k=0$ it's linear — state assumption $k \\ne 0$.)",
                ],
                "trap": "Forgetting $k \\ne 0$: at $k=0$ it's not even quadratic. Mention it for full marks.",
                "shortcut": "Memorise: $\\Delta>0$ two roots, $=0$ one, $<0$ none — write the chain every time.",
                "answer": "$k > 4$",
            },
        ],
        "extension": [
            {
                "question": "Prove that $x^2 + 4x + 7 > 0$ for all real $x$, and find its minimum value. [4 marks]",
                "marks": 4,
                "solution_steps": [
                    "Complete the square: $x^2+4x+7 = (x+2)^2 + 3$",
                    "Since $(x+2)^2 \\ge 0$, expression $\\ge 3 > 0$ for all real $x$ ∎",
                    "Minimum 3 at $x = -2$.",
                ],
                "trap": "Discriminant-only argument ($\\Delta<0$) proves positivity but not the minimum — complete the square for both.",
                "shortcut": "Vertex form $a(x-h)^2+k$ reads the minimum straight off: $(-2, 3)$.",
                "answer": "Min 3 at $x=-2$, always positive",
            },
        ],
    },
}

_GENERIC_FALLBACK = {
    "foundation": [
        {
            "question": "State the key definition for this topic in one sentence, then give one worked example.",
            "marks": 2,
            "solution_steps": [
                "Define the core idea",
                "Work one basic example with every step",
                "Check by substitution",
            ],
            "trap": "Rushing step 1 — selective markers award method marks for setup lines.",
            "shortcut": "Write the formula first, then substitute — never do mental substitution in exams.",
            "answer": "See worked example",
        },
    ],
    "selective": [
        {
            "question": "Exam-style multi-step problem: set up equations from words, solve, then verify against the question conditions. [3 marks]",
            "marks": 3,
            "solution_steps": [
                "Define variables + write equations",
                "Solve with full working",
                "Verify + reject extraneous answers with a reason",
            ],
            "trap": "Unrejected extraneous answer = lost mark. Always state why you discard.",
            "shortcut": "Estimate the answer size first — catches algebra slips early.",
            "answer": "See full solution",
        },
    ],
    "extension": [
        {
            "question": "Prove-or-generalise task: solve the specific case, then state and justify the general rule. [4 marks]",
            "marks": 4,
            "solution_steps": [
                "Solve the numeric case",
                "Spot the pattern / conjecture",
                "Prove it (factorise, complete square, or contradiction)",
            ],
            "trap": "Example ≠ proof. One verified case earns at most 1 of 4 without general reasoning.",
            "shortcut": "Try small numbers to guess the pattern, then prove backwards from the answer.",
            "answer": "See proof",
        },
    ],
}


def _fallback_set(topic_id: str, tier: str, count: int) -> list[dict]:
    bank = _FALLBACK.get(topic_id, {}).get(tier) or _GENERIC_FALLBACK.get(tier, [])
    out = []
    i = 0
    while len(out) < count and bank:
        base = dict(bank[i % len(bank)])
        q = dict(base)
        if len(out) > 0:
            q = dict(q)
            q["question"] = f"(v{len(out) + 1}) {q['question']}"
        out.append(q)
        i += 1
    return out[:count]


# ── LLM generation ───────────────────────────────────────────────────────────

_TIER_STYLE = {
    "foundation": "{stage} fluency focus: single-method, accuracy, 1-2 marks, {age} reading level.",
    "selective": "{stage} exam style: multi-step, command verbs (solve, justify, explain, show), one deliberate trap per question, 2-4 marks with [n marks] shown, {age} reading level.",
    "extension": "{stage} stretch: prove/generalise/derive, one question should need insight beyond routine method, 3-5 marks, {age} reading level.",
}


def _build_prompt(topic: dict, tier: str, count: int) -> str:
    lang, country_name, examples, currency = _country_bits()
    try:
        from services.profile_service import get_effective

        system_name = get_effective()["curriculum_system"]
    except Exception:
        system_name = "NSW Syllabus (NESA)"
    lang_rule = (
        "Write every question, solution step and answer in Simplified "
        "Chinese, keeping key maths terms bilingual (English in brackets)."
        if lang == "zh-Hans"
        else "Write every question, solution step and answer in English."
    )
    style = _TIER_STYLE.get(tier, _TIER_STYLE["selective"]).format(
        stage=topic.get("stage", "current stage"),
        age=READING_AGE.get(topic.get("stage_code", "S5"), "14-16 y.o."),
    )
    # The band label follows the account's country, so a China student
    # also sees 初中-style labels in the material itself.
    try:
        stage_disp = (
            stage_label_for(topic.get("stage_code", ""), with_years=False)
            or topic["stage"]
        )
    except Exception:
        stage_disp = topic["stage"]
    return (
        f"You are an experienced senior maths teacher writing a practice set\n"
        f"for a student studying under the {system_name} ({country_name}).\n"
        f"TOPIC: {topic['name']} ({stage_disp}). Focus: {topic['focus']}\n"
        f"TIER: {tier} — {style}\n"
        f"COUNT: {count} questions.\n\n"
        f"STRICT FORMAT per question (repeat exactly):\n"
        f"Q[N]: <question text, use LaTeX $...$ for maths, end with [n marks]>\n"
        f"Marks: <integer>\n"
        f"Solution: <step 1> | <step 2> | <step 3>\n"
        f"Trap: <one exam trap + how to avoid it>\n"
        f"Shortcut: <fast method or check>\n"
        f"Answer: <final boxed answer>\n\n"
        f"RULES: {system_name}. Grade-locked to the stated level. Every step shown, "
        f"no skipped algebra. Use {currency} for money questions where money appears, "
        f"metric units, and everyday {examples} contexts. "
        f"Keep language suitable for "
        f"{READING_AGE.get(topic.get('stage_code', 'S5'), '14-16 y.o.')} students. "
        f"{lang_rule} Vary numbers so answers differ. No citations, no URLs."
    )


def _parse_set(text: str) -> list[dict]:
    blocks = re.split(r"(?m)^Q\s*\[?\d+\]?\s*[:\.\)]\s*", text)
    out = []
    for block in blocks[1:]:
        lines = [ln.strip() for ln in block.strip().split("\n") if ln.strip()]
        if not lines:
            continue
        q: dict = {
            "question": lines[0],
            "marks": 2,
            "solution_steps": [],
            "trap": "",
            "shortcut": "",
            "answer": "",
        }
        for line in lines[1:]:
            m = re.match(r"(?i)^marks\s*[:\-]\s*\[?(\d+)\]?", line)
            if m:
                try:
                    q["marks"] = max(1, min(6, int(m.group(1))))
                except Exception:
                    pass
                continue
            m = re.match(r"(?i)^solution\s*[:\-]\s*(.+)", line)
            if m:
                q["solution_steps"] = [
                    s.strip() for s in m.group(1).split("|") if s.strip()
                ][:8]
                continue
            m = re.match(r"(?i)^trap\s*[:\-]\s*(.+)", line)
            if m:
                q["trap"] = m.group(1).strip()
                continue
            m = re.match(r"(?i)^shortcut\s*[:\-]\s*(.+)", line)
            if m:
                q["shortcut"] = m.group(1).strip()
                continue
            m = re.match(r"(?i)^answer\s*[:\-]\s*(.+)", line)
            if m:
                q["answer"] = m.group(1).strip()
                continue
        if len(q["question"]) >= 8 and q["answer"]:
            if not q["solution_steps"]:
                q["solution_steps"] = [
                    "See answer — show full working for method marks."
                ]
            out.append(q)
    return out


def _extension_gate() -> dict | None:
    """None = allowed; else the 403-style error dict (§14A product rule)."""
    from services import stage_service

    stage = _maths_stage()
    cov = stage_service.completion("mathematics", stage)
    if stage_service.is_admin():
        return None
    if cov["total"] and not cov["complete"]:
        return {
            "error": {
                "type": "stage_locked",
                "message": (
                    f"Extension unlocks when every {stage_service.stage_label(stage)} "
                    f"maths outcome is confident ({cov['confident']}/{cov['total']}). "
                    f"Tick them off in the Syllabus tracker first."
                ),
            },
            "completion": cov,
        }
    return None


async def generate_set(
    topic_id: str,
    tier: str = "selective",
    count: int = 5,
    model: str | None = None,
) -> dict:
    topic = get_topic(topic_id)
    if not topic:
        raise ValueError(f"Unknown topic: {topic_id}")
    tier = tier if tier in TIERS else "selective"
    count = max(1, min(10, int(count or 5)))

    if TIERS[tier]["tier_stage"] == "next":
        gate = _extension_gate()
        if gate:
            return gate

    if model is None:
        try:
            from models.database import MODELS, get_config

            cfg = get_config()
            model = cfg.get("model") or cfg.get("reasoning_model") or MODELS["main"]
        except Exception:
            model = "qwen3.5:4b"

    try:
        from services.ollama_service import OllamaService

        raw = await OllamaService().complete(
            model,
            _build_prompt(topic, tier, count),
            system="You are a senior NSW school maths teacher. Output ONLY the formatted questions.",
            think=False,
            context_window=2048,
            max_tokens=2200,
            timeout=120,
        )
        parsed = _parse_set(raw or "")
        if len(parsed) >= max(1, count // 2):
            # Top up with fallback variants if LLM short-delivered
            while len(parsed) < count:
                parsed.extend(_fallback_set(topic_id, tier, 1))
            parsed = parsed[:count]
            return {
                "topic_id": topic_id,
                "topic": topic["name"],
                "stage": topic["stage"],
                "tier": tier,
                "questions": parsed,
                "source": "llm",
                "session_id": register_session(topic_id, tier, parsed),
            }
        logger.warning("Maths LLM under-delivered (%d), using fallback", len(parsed))
    except Exception as e:
        logger.warning("Maths generation failed, fallback: %s", e)

    fallback_qs = _fallback_set(topic_id, tier, count)
    return {
        "topic_id": topic_id,
        "topic": topic["name"],
        "stage": topic["stage"],
        "tier": tier,
        "questions": fallback_qs,
        "source": "fallback",
        "session_id": register_session(topic_id, tier, fallback_qs),
    }


def list_topics() -> list[dict]:
    """Current stage's plain topic list (back-compat for simple callers)."""
    return topic_bank(_maths_stage())


def topics_response() -> dict:
    """Everything the Maths Accelerator page renders, resolved per account."""
    from services import stage_service

    stage = _maths_stage()
    bank_code = stage if stage != "ES1" else _ES1_MERGES_INTO
    topics = topic_bank(bank_code)
    ext_code = _next_bank_code(bank_code)
    try:
        top_id = topics[0]["id"]
    except (IndexError, KeyError):
        top_id = "quadratics"
    response = {
        "stage_code": bank_code,
        "stage_label": stage_service.stage_label(bank_code),
        "stage_years": stage_service.stage_years(bank_code),
        "stream": stage_service.stream_for("mathematics"),
        "topics": topics,
        "tiers": TIERS,
        "default_topic": top_id,
    }
    gate = _extension_gate()
    response["extension_locked"] = bool(gate)
    if gate:
        response["extension_gate"] = gate
    response["extension_stage_label"] = (
        "Extension 1 bridge"
        if ext_code == "EXT"
        else stage_service.stage_label(ext_code or bank_code)
    )
    # Topics stay visible even when locked — the student sees what finishing
    # unlocks; the hard gate is the generation endpoint (403).
    response["extension_topics"] = TOPIC_BANKS.get(ext_code, [])
    return response


# ── Practice sessions (anti-spoofing) ───────────────────────────────────────
# A generated set registers server-side; submit scores against that real set
# so faked /api/maths/submit calls (correct=big, total=big) can't inflate
# mastery without a genuine generate first. Answers remain self-marked in
# the UI for open-response questions (honest limitation, not server grading).

_SESSIONS: dict[str, dict] = {}
_SESSIONS_LOCK = threading.RLock()
_SESSION_TTL_MIN = 240  # 4 hours should comfortably cover a study session
_MAX_SESSIONS = 100


def _prune_locked() -> None:
    """Drop expired sessions; hard-cap size (oldest first)."""
    cutoff = datetime.now(UTC).timestamp() - _SESSION_TTL_MIN * 60
    expired = [k for k, v in _SESSIONS.items() if v.get("created_ts", 0) < cutoff]
    for k in expired:
        _SESSIONS.pop(k, None)
    while len(_SESSIONS) > _MAX_SESSIONS:
        oldest = min(_SESSIONS, key=lambda k: _SESSIONS[k].get("created_ts", 0))
        _SESSIONS.pop(oldest, None)


def _session_owner() -> str | None | object:
    """The account this request runs under; _UNSET when none could be
    resolved (a bot/CLI call outside any request context) — such sessions
    stay ownerless and remain usable by their creator by luck of the
    random id, same as today."""
    try:
        from services.scoping import scoped_user

        return scoped_user()
    except Exception:
        return _UNSET


_UNSET = object()


def register_session(topic_id: str, tier: str, questions: list[dict]) -> str:
    """Persist the generated set; returns the session id to pass to submit."""
    sid = _uuid.uuid4().hex
    owner = _session_owner()
    payload = {
        "owner": None if owner is _UNSET else owner,
        "topic_id": topic_id,
        "tier": tier,
        "created_ts": datetime.now(UTC).timestamp(),
        "questions": [
            {
                "i": i,
                "marks": int(q.get("marks", 2) or 2),
                "q": str(q.get("question", ""))[:200],
            }
            for i, q in enumerate(questions)
        ],
        "count": len(questions),
    }
    with _SESSIONS_LOCK:
        _SESSIONS[sid] = payload
        _prune_locked()
    return sid


def get_session(sid: str) -> dict | None:
    """The session for THIS account. Another account's session id simply
    does not exist for them (403-equivalent, without the extra tuple)."""
    with _SESSIONS_LOCK:
        session = _SESSIONS.get(sid)
        if session is None:
            return None
        owner = _session_owner()
        stored = session.get("owner")
        if owner is _UNSET or stored is None:
            return session  # legacy/anonymous session — creator-only by luck of the random id
        return session if owner == stored else None


def record_session_result(sid: str, marks: list[bool] | None = None) -> dict:
    """Score a session server-side from per-question marks.

    Raises ValueError when the session is unknown/expired so the caller can
    return a 400 instead of trusting a client-fabricated score.
    """
    session = get_session(sid)
    if not session:
        raise ValueError("Unknown or expired maths session — generate a new set")

    questions = session["questions"]
    mark_list = list(marks or [])
    # Pad or trim to the real set size — never let the client invent attempts.
    if len(mark_list) < len(questions):
        mark_list = mark_list + [False] * (len(questions) - len(mark_list))
    mark_list = mark_list[: len(questions)]

    correct = sum(1 for m in mark_list if bool(m))
    total = len(questions)
    return record_attempt(session["topic_id"], session["tier"], correct, total, None)


# ── Mastery ──────────────────────────────────────────────────────────────────


def record_attempt(
    topic_id: str,
    tier: str,
    correct: int,
    total: int,
    mistakes: list[dict] | None = None,
) -> dict:
    data = _load_mastery()
    entry = data.get(
        topic_id, {"attempts": 0, "correct": 0, "by_tier": {}, "mistakes": []}
    )
    total = max(1, int(total or 1))
    correct = max(0, min(total, int(correct or 0)))
    entry["attempts"] = int(entry.get("attempts", 0)) + total
    entry["correct"] = int(entry.get("correct", 0)) + correct
    by_tier = entry.setdefault("by_tier", {})
    t = by_tier.get(tier, {"attempts": 0, "correct": 0})
    t["attempts"] = int(t.get("attempts", 0)) + total
    t["correct"] = int(t.get("correct", 0)) + correct
    by_tier[tier] = t
    if mistakes:
        ml = entry.setdefault("mistakes", [])
        for m in mistakes[:10]:
            ml.append({**m, "ts": datetime.now(UTC).isoformat()})
        entry["mistakes"] = ml[-30:]
    entry["accuracy"] = (
        round(entry["correct"] / entry["attempts"] * 100) if entry["attempts"] else 0
    )
    data[topic_id] = entry
    _save_mastery(data)
    return {"topic_id": topic_id, **entry}


def get_mastery() -> dict:
    data = _load_mastery()
    out = {}
    for t in ALL_TOPICS:
        e = data.get(
            t["id"], {"attempts": 0, "correct": 0, "accuracy": 0, "by_tier": {}}
        )
        out[t["id"]] = {
            "name": t["name"],
            "stage": t["stage"],
            "attempts": e.get("attempts", 0),
            "correct": e.get("correct", 0),
            "accuracy": e.get("accuracy", 0),
            "by_tier": e.get("by_tier", {}),
        }
    return out
