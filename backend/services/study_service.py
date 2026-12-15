"""Study service — generates quizzes, flashcards, mind maps."""

import asyncio
import json
import logging
import os
import re
from difflib import SequenceMatcher

import httpx

from services.ollama_service import OllamaService

logger = logging.getLogger(__name__)


def _notes_timeout() -> float:
    """Maximum wait for local note generation before returning a scaffold.

    Long notes are optional; a cold 4B model should answer in well under a
    minute on the target Mac. Keeping this bounded prevents a stalled Ollama
    request from turning a study tool into a five-minute 500 error.
    """
    try:
        value = float(os.environ.get("ARIA_NOTES_TIMEOUT", "90"))
    except (TypeError, ValueError):
        value = 90.0
    return min(max(value, 10.0), 240.0)


def _flashcards_timeout() -> float:
    """Bound flashcard generation so a stalled model cannot hang the page."""
    try:
        value = float(os.environ.get("ARIA_FLASHCARDS_TIMEOUT", "90"))
    except (TypeError, ValueError):
        value = 90.0
    return min(max(value, 10.0), 240.0)


def _summary_timeout() -> float:
    """Bound document summaries; fall back to source sentences on timeout."""
    try:
        value = float(os.environ.get("ARIA_SUMMARY_TIMEOUT", "75"))
    except (TypeError, ValueError):
        value = 75.0
    return min(max(value, 10.0), 240.0)


def _summary_fallback(text: str) -> str:
    """Clearly-labelled extractive summary when the model is unavailable."""
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean:
        return "**AI summary is temporarily unavailable.** Add some text and try again."
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", clean) if s.strip()][:4]
    bullets = "\n".join(f"- {s[:260]}" for s in sentences)
    return (
        "> **AI summary is temporarily unavailable.** "
        "These are key sentences copied from your source, not an AI rewrite.\n\n"
        f"{bullets}"
    )


def _notes_fallback(topic: str, style: str) -> str:
    """Useful, clearly-labelled scaffold when the local model is unavailable."""
    topic = re.sub(r"\s+", " ", str(topic or "this topic")).strip()[:180]
    style = re.sub(r"[^a-z]", "", str(style or "structured").lower()) or "structured"
    return (
        f"# {topic}\n\n"
        "> **AI notes are temporarily unavailable.** This is a study scaffold, "
        "not generated notes. Try again in a minute for the full explanation.\n\n"
        "## Key ideas to research\n"
        f"- Define **{topic}** in your own words.\n"
        f"- Why does **{topic}** matter? List two causes, effects, or examples.\n"
        "- Write down three key terms and a one-line definition for each.\n"
        "- Draw a simple diagram or timeline that connects the main ideas.\n\n"
        "## Check your understanding\n"
        f"1. What is the most important idea in **{topic}**?\n"
        "2. What is one common mistake or misconception?\n"
        "3. How would you explain this topic to a classmate in 30 seconds?\n\n"
        f"## Study format: {style}\n"
        "- Add your class notes here, then turn each bullet into a flashcard.\n"
        "- Ask ARIA a specific follow-up question when the model is available.\n"
    )


def _strip_json_fences(text: str) -> str:
    """Remove ```json fences some local models add despite the prompt."""
    t = (text or "").strip()
    if t.startswith("```"):
        t = re.sub(r"^```[A-Za-z0-9_-]*\s*", "", t)
        t = re.sub(r"\s*```$", "", t).strip()
    return t


def _repair_json(s: str) -> str:
    """Small, safe repairs for the malformed JSON local models emit.

    Qwen sometimes adds a bare extra token before the closing brace
    (``...,"forward"}``) or a trailing comma. We only remove those, never
    invent values, so a repaired object still contains real model output.
    """
    s = re.sub(r",\s*([}\]])", r"\1", s)
    s = re.sub(r',\s*"(?:\\.|[^"\\])*"\s*\}', "}", s)
    return s


def _balanced_json_block(text: str, start: int) -> str | None:
    """Return the balanced {...}/[...] block starting at ``start``."""
    if start >= len(text) or text[start] not in "[{":
        return None
    opener = text[start]
    closer = "}" if opener == "{" else "]"
    depth = 0
    in_string = False
    escaped = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == opener:
            depth += 1
        elif ch == closer:
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


def _json_loads_lenient(text: str):
    """Parse model JSON, tolerating fences, surrounding prose and minor junk."""
    t = _strip_json_fences(text)
    if not t:
        return None
    candidates = [t]
    first = next((i for i, ch in enumerate(t) if ch in "[{"), None)
    if first is not None:
        block = _balanced_json_block(t, first)
        if block and block != t:
            candidates.append(block)
    for candidate in candidates:
        for attempt in (candidate, _repair_json(candidate)):
            try:
                return json.loads(attempt)
            except Exception:
                continue
    return None


def _extract_json_objects(text: str) -> list[dict]:
    """Extract every parseable JSON object from a malformed array/object."""
    t = _strip_json_fences(text)
    objects: list[dict] = []
    for i, ch in enumerate(t):
        if ch != "{":
            continue
        block = _balanced_json_block(t, i)
        if not block:
            continue
        data = _json_loads_lenient(block)
        if isinstance(data, dict):
            objects.append(data)
    return objects


def _fuzz_ratio(a: str, b: str) -> float:
    """Similarity ratio (0..1) between two short strings — used to match
    semantically-inflected tokens (evaporation vs evaporates)."""
    return SequenceMatcher(None, a, b).ratio()


def _safe_arith_eval(expr: str):
    """AST-based safe evaluator for simple arithmetic. Raises on unsafe input."""
    import ast as _ast
    import operator as _op

    if len(expr) > 100:
        raise ValueError("expression too long")
    tree = _ast.parse(expr, mode="eval")
    _allowed = (
        _ast.Expression,
        _ast.BinOp,
        _ast.UnaryOp,
        _ast.Constant,
        _ast.Add,
        _ast.Sub,
        _ast.Mult,
        _ast.Div,
        _ast.Mod,
        _ast.Pow,
        _ast.UAdd,
        _ast.USub,
        _ast.Load,
    )
    for node in _ast.walk(tree):
        if not isinstance(node, _allowed):
            raise ValueError(f"disallowed: {type(node).__name__}")  # noqa: TRY004 — ValueError is the contract surfaced to the student for invalid formulas
        if isinstance(node, _ast.Constant) and not isinstance(node.value, (int, float)):
            raise ValueError("only numbers allowed")  # noqa: TRY004
    # Guard pow explosion: base abs <= 1e6, exponent <= 100
    for node in _ast.walk(tree):
        import ast as _a2

        if isinstance(node, _a2.BinOp) and isinstance(node.op, _a2.Pow):
            try:
                exp = _a2.literal_eval(node.right)
                base = _a2.literal_eval(node.left)
                if abs(float(exp)) > 100 or abs(float(base)) > 1e6:
                    raise ValueError("pow out of bounds")
            except ValueError:
                raise
            except Exception:
                raise ValueError("non-constant pow")
    _ops = {
        _ast.Add: _op.add,
        _ast.Sub: _op.sub,
        _ast.Mult: _op.mul,
        _ast.Div: _op.truediv,
        _ast.Mod: _op.mod,
        _ast.Pow: _op.pow,
        _ast.UAdd: _op.pos,
        _ast.USub: _op.neg,
    }

    def _ev(n):
        import ast as _a3

        if isinstance(n, _a3.Expression):
            return _ev(n.body)
        if isinstance(n, _a3.Constant):
            return n.value
        if isinstance(n, _a3.BinOp):
            return _ops[type(n.op)](_ev(n.left), _ev(n.right))
        if isinstance(n, _a3.UnaryOp):
            return _ops[type(n.op)](_ev(n.operand))
        raise ValueError("disallowed node")

    return _ev(tree)


def _solve_simple_math(question: str, options: list[str]) -> str:
    """Directly solve simple arithmetic (45+23, '45 and 23 more total') -> letter.
    Returns 'A'-'D' or '' if not a simple math question or can't solve."""
    q_lower = question.lower()
    # Extract numbers from question (integers)
    q_nums = list(map(int, re.findall(r"\b\d+\b", question)))
    if len(q_nums) < 2 or len(options) < 2:
        return ""
    expected = None
    # Direct operator in question — any + - * / (not just +)
    if re.search(r"\d+\s*[\+\-\*/]\s*\d+", question):
        try:
            expr = re.findall(
                r"\d+\s*[\+\-\*/]\s*\d+(?:\s*[\+\-\*/]\s*\d+)*", question
            )[0]
            expected = _safe_arith_eval(expr)
            expected = (
                int(expected) if float(expected).is_integer() else float(expected)
            )
        except Exception:
            pass
    elif any(
        k in q_lower
        for k in (
            "more",
            "total",
            "altogether",
            "sum",
            "in all",
            "plus",
            "add",
            "combined",
            "together",
        )
    ):
        try:
            expected = q_nums[0] + q_nums[1]
        except Exception:
            pass
    elif any(
        k in q_lower
        for k in ("left", "fewer", "difference", "remain", "remaining", "less")
    ) or re.search(r"\b(minus|subtract|take away)\b", q_lower):
        try:
            expected = q_nums[0] - q_nums[1]
        except Exception:
            pass
    elif (
        re.search(r"\b(times|multiply|multiplied|product|of)\b", q_lower)
        and len(q_nums) >= 2
    ):
        try:
            expected = q_nums[0] * q_nums[1]
        except Exception:
            pass
    elif (
        re.search(r"\b(divide|divided|quotient|per|ratio)\b", q_lower)
        and len(q_nums) >= 2
        and q_nums[1] != 0
    ):
        try:
            expected = q_nums[0] / q_nums[1]
            expected = int(expected) if float(expected).is_integer() else expected
        except Exception:
            pass

    if expected is None:
        return _solve_equation_with_sympy(question, options)

    # Map expected numeric string to option letter (support float like 2.5)
    for i, opt in enumerate(options):
        m = re.search(r"-?\d+(?:\.\d+)?", opt.replace(",", ""))
        if m:
            try:
                if float(m.group()) == float(expected):
                    return chr(65 + i)
            except Exception:
                continue
    return ""


def _math_run_before(text: str, eq_pos: int) -> str:
    """Maximal math expression immediately before '=' (scans backwards).

    Stops at English words: a lowercase letter counts as part of a word when
    its neighbour inside the text is also a letter (e.g. 'when', 'If'), while
    variable letters bounded by digits/operators/space ('2x + 5') are kept.
    """
    allowed = set("0123456789.+-*/^()")
    out: list[str] = []
    i = eq_pos - 1
    while i >= 0:
        c = text[i]
        if c == " ":
            out.append(c)
            i -= 1
            continue
        if c in allowed:
            out.append(c)
            i -= 1
            continue
        if c.isalpha() and c.islower():
            nxt = text[i + 1] if i + 1 < len(text) else ""
            prev = text[i - 1] if i >= 1 else ""
            # Part of a multi-letter word ('when', 'If', 'solve') — stop.
            if nxt.isalpha() or prev.isalpha():
                break
            out.append(c)
            i -= 1
            continue
        break
    repaired = "".join(reversed(out)).strip()
    # Trim any leading space-isolated variable that lost its operator
    # (e.g. 'x 2x + 5' → keep '2x + 5' only when a word boundary occurred).
    return repaired


def _math_run_after(text: str, eq_pos: int) -> str:
    """Maximal math expression immediately after '=' (scans forwards)."""
    allowed = set("0123456789.+-*/^()")
    out: list[str] = []
    i = eq_pos + 1
    while i < len(text):
        c = text[i]
        if c == " ":
            # Only keep spaces sandwiched between math characters.
            if (
                out
                and i + 1 < len(text)
                and (text[i + 1] in allowed or text[i + 1].isalpha())
            ):
                out.append(c)
            i += 1
            continue
        if c in allowed:
            out.append(c)
            i += 1
            continue
        if c.isalpha() and c.islower():
            nxt = text[i + 1] if i + 1 < len(text) else ""
            # Part of a word ('what', 'more') — stop; single trailing var is ok.
            if nxt.isalpha():
                break
            out.append(c)
            i += 1
            continue
        break
    return "".join(out).strip()


def _solve_equation_with_sympy(question: str, options: list[str]) -> str:
    """Deterministic solve for algebraic questions the arithmetic evaluator
    cannot head: linear equations ("Solve for x: 2x + 5 = 13") and percent
    questions ("What is 15% of 80").

    Uses sympy (optional dependency) for symbolic solving; percent questions
    fall back to plain float math. Never raises — returns "" when no reliable
    answer can be computed, so verification behaves as if there were no
    math signal. This prevents LLM-only maths answers where possible
    (competitors like Intu AI run a full CAS; this is a pragmatic subset).
    """
    if not question or len(options) < 2:
        return ""

    try:
        # Percent: "15% of 80"
        pct = re.search(r"(\d+(?:\.\d+)?)\s*%", question)
        of = re.search(r"%\s*of\s*(\d+(?:\.\d+)?)", question)
        if pct and of:
            expected = float(pct.group(1)) / 100.0 * float(of.group(1))
            return _match_number_to_options(expected, options)
        # Simple percent-of without the word 'of': "15% off 80"? ambiguous — skip.
    except Exception:
        pass

    # Symbolic equations need sympy; bail out quickly otherwise.
    try:
        import sympy  # type: ignore[import-untyped]
        from sympy.parsing.sympy_parser import (
            convert_xor,
            implicit_multiplication_application,
            parse_expr,
            standard_transformations,
        )
    except Exception:
        return ""

    # Pull the equation-looking substring out of the question text.
    eq_match = re.search(
        r"[0-9a-zA-Z.x⁄+\-*/()^=\s]{2,80}=[0-9a-zA-Z.+\-*/()^x\s]{1,60}", question
    )
    if not eq_match:
        return ""
    matched = eq_match.group(0)
    eq_pos = matched.index("=")
    left = _math_run_before(matched, eq_pos)
    right = _math_run_after(matched, eq_pos)
    if not left or not right:
        return ""
    equation_text = f"{left}={right}"

    # Single-letter variables: standalone ("x") or as a coefficient ("2x",
    # "3y"). coefficient-letter patterns have no \b on the letter, so we use
    # a lookaround for math-context neighbours instead.
    vars_in_eq = sorted(
        set(
            re.findall(
                r"\b[a-z]\b|(?<=[0-9.\s()+\-*/^])[a-z](?=[0-9.\s()+\-*/^=]|$)",
                equation_text,
            )
        )
    )
    if not vars_in_eq:
        return ""
    if len(vars_in_eq) > 1:
        return ""  # simultaneous equations are out of scope — don't guess

    var = sympy.Symbol(vars_in_eq[0])
    try:
        transformations = standard_transformations + (
            implicit_multiplication_application,
            convert_xor,
        )
        side = re.split(r"=", equation_text)
        if len(side) != 2:
            return ""
        lhs = parse_expr(side[0], transformations=transformations)
        rhs = parse_expr(side[1], transformations=transformations)
        solutions = sympy.solve(sympy.Eq(lhs, rhs), var, dict=False)
        if not solutions:
            return ""
        # A polynomial may have several roots (e.g. x²-16=0 → ±4). Only accept
        # a letter when EXACTLY ONE root matches the options — otherwise the
        # "verification" would be guessing.
        matched_letters = []
        for sol in solutions:
            val = sympy.N(sol, 12)
            if not val.is_number:
                continue
            letter = _match_number_to_options(float(val), options)
            if letter and letter not in matched_letters:
                matched_letters.append(letter)
        if len(matched_letters) == 1:
            return matched_letters[0]
        return ""
    except Exception:
        return ""


def _solve_equation_value(question: str) -> float | None:
    """Return the single numeric solution for a one-variable equation."""
    if not question:
        return None
    try:
        import sympy  # type: ignore[import-untyped]
        from sympy.parsing.sympy_parser import (
            convert_xor,
            implicit_multiplication_application,
            parse_expr,
            standard_transformations,
        )
    except Exception:
        return None

    eq_match = re.search(
        r"[0-9a-zA-Z.x⁄+\-*/()^=\s]{2,80}=[0-9a-zA-Z.+\-*/()^x\s]{1,60}", question
    )
    if not eq_match:
        return None
    matched = eq_match.group(0)
    eq_pos = matched.index("=")
    left = _math_run_before(matched, eq_pos)
    right = _math_run_after(matched, eq_pos)
    if not left or not right:
        return None
    equation_text = f"{left}={right}"
    vars_in_eq = sorted(
        set(
            re.findall(
                r"\b[a-z]\b|(?<=[0-9.\s()+\-*/^])[a-z](?=[0-9.\s()+\-*/^=]|$)",
                equation_text,
            )
        )
    )
    if len(vars_in_eq) != 1:
        return None
    var = sympy.Symbol(vars_in_eq[0])
    try:
        transformations = standard_transformations + (
            implicit_multiplication_application,
            convert_xor,
        )
        side = equation_text.split("=")
        if len(side) != 2:
            return None
        lhs = parse_expr(side[0], transformations=transformations)
        rhs = parse_expr(side[1], transformations=transformations)
        solutions = sympy.solve(sympy.Eq(lhs, rhs), var, dict=False)
        if len(solutions) != 1:
            return None
        val = sympy.N(solutions[0], 12)
        return float(val) if val.is_number else None
    except Exception:
        return None


def _format_number(value: float) -> str:
    return str(int(value)) if abs(value - round(value)) < 1e-9 else f"{value:g}"


def _repair_quiz_math(questions: list[dict]) -> list[dict]:
    """Make generated algebra options self-consistent before verification.

    Small local models often solve the equation correctly in the explanation
    but then write options that omit that value, or label the wrong letter.
    When a deterministic one-variable solve (or the explanation's ``x = N``)
    gives a value, put it in the options and point ``correct`` at it.
    """
    for q in questions:
        options = q.get("options") or []
        if len(options) < 4:
            continue
        question = str(q.get("question") or "")
        if "=" not in question and not re.search(
            r"\b(solve|equation|value of|find)\b", question, re.IGNORECASE
        ):
            continue
        value = _solve_equation_value(question)
        deterministic = value is not None
        if value is None:
            m = re.search(
                r"(?:[A-Za-z]\s*=\s*)(-?\d+(?:\.\d+)?)",
                str(q.get("explanation") or ""),
            )
            if not m:
                continue
            value = float(m.group(1))
        letter = _match_number_to_options(value, options)
        if not letter:
            correct = str(q.get("correct") or "").upper()
            idx = ord(correct) - 65 if correct in {"A", "B", "C", "D"} else 3
            idx = min(max(idx, 0), len(options) - 1)
            options[idx] = _format_number(value)
            q["options"] = options
            letter = chr(65 + idx)
        q["correct"] = letter
        if deterministic:
            q["verified"] = "triple_verified"
            q["_deterministic_verified"] = True
    return questions


def _solve_energy_transfer(
    question: str, explanation: str = ""
) -> tuple[float, str, str] | None:
    """Deterministically solve the common "10% energy transfer" word problem.

    The local model repeatedly mistakes the 10% rule itself for the answer
    (e.g. returns 10 J when 10% of 10,000 J should pass through two levels).
    This narrow solver handles producer → primary → secondary → tertiary
    chains and a single "eats ... how much is gained" transfer. Anything
    ambiguous returns None so the normal validation/verification path runs.
    """
    q = (question or "").replace(",", "")
    q_lower = q.lower()
    if "energy" not in q_lower:
        return None
    combined = f"{q_lower} {(explanation or '').lower()}"
    if not re.search(
        r"\b10\s*%|\b10\s*percent\b|\b90\s*%|\b90\s*percent\b|\btrophic\b",
        combined,
    ):
        return None

    amount = re.search(
        r"(\d+(?:\.\d+)?)\s*(k?J|joules?|kilojoules?)\b", q, re.IGNORECASE
    )
    if not amount:
        return None
    base = float(amount.group(1))
    unit = "kJ" if amount.group(2).lower().startswith("k") else "J"

    if "tertiary" in q_lower:
        target = 3
    elif "secondary" in q_lower:
        target = 2
    elif "primary" in q_lower or (
        re.search(r"\b(?:gain|gains|gained|assimilat\w*|available to)\b", q_lower)
        and re.search(r"\b(?:eat|eats|ate|consumes?|consumed)\b", q_lower)
    ):
        target = 1
    else:
        return None

    if "producer" in q_lower:
        base_level = 0
    elif "primary consumer" in q_lower:
        base_level = 1
    elif "secondary consumer" in q_lower:
        base_level = 2
    else:
        base_level = 0
    if target <= base_level:
        return None

    labels = {1: "primary consumer", 2: "secondary consumer", 3: "tertiary consumer"}
    current = base
    steps: list[str] = []
    for level in range(base_level + 1, target + 1):
        nxt = current * 0.1
        steps.append(
            f"10% of {_format_number(current)} {unit} = "
            f"{_format_number(nxt)} {unit} for the {labels[level]}"
        )
        current = nxt
    if target == 1 and "gain" in q_lower:
        steps[-1] = steps[-1].replace(
            "for the primary consumer", "is transferred to the consumer"
        )
    return current, unit, "; ".join(steps) + "."


def _repair_quiz_numeric(questions: list[dict]) -> list[dict]:
    """Use deterministic energy arithmetic or the explanation's final numeric
    value to fix numeric MCQs.

    Energy/percentage word problems are the common failure: the model writes
    the 10% rule itself as the answer. Solve those exactly first. For other
    numeric questions, only fall back to the explanation's final number.
    """
    for q in questions:
        options = q.get("options") or []
        if len(options) < 4:
            continue
        if not all(
            re.search(r"-?\d+(?:\.\d+)?", str(o).replace(",", "")) for o in options
        ):
            continue
        question = str(q.get("question") or "")

        energy = _solve_energy_transfer(question, str(q.get("explanation") or ""))
        if energy:
            value, unit, explanation = energy
            letter = _match_number_to_options(value, options)
            if not letter:
                correct = str(q.get("correct") or "").upper()
                idx = ord(correct) - 65 if correct in {"A", "B", "C", "D"} else 3
                idx = min(max(idx, 0), len(options) - 1)
                options[idx] = f"{_format_number(value)} {unit}"
                q["options"] = options
                letter = chr(65 + idx)
            q["correct"] = letter
            q["explanation"] = explanation
            q["verified"] = "triple_verified"
            q["_deterministic_verified"] = True
            continue
        if not re.search(
            r"\b(how much|how many|calculate|energy|percent|solve|value|"
            r"difference|total|cost|speed|time|mass|distance)\b|%",
            question,
            re.IGNORECASE,
        ):
            continue
        explanation = str(q.get("explanation") or "").replace(",", "")
        nums = re.findall(r"-?\d+(?:\.\d+)?", explanation)
        if not nums:
            continue
        target = float(nums[-1])
        letter = _match_number_to_options(target, options)
        if not letter:
            correct = str(q.get("correct") or "").upper()
            idx = ord(correct) - 65 if correct in {"A", "B", "C", "D"} else 3
            idx = min(max(idx, 0), len(options) - 1)
            options[idx] = _format_number(target)
            q["options"] = options
            letter = chr(65 + idx)
        q["correct"] = letter
    return questions


_QUIZ_META_RE = re.compile(
    r"\b(?:wait|let'?s|let us|adjust(?:ed|ing)?|revis(?:e|ed|ing)|"
    r"re-?read|re-?calculat(?:e|ed|ing|ion)?|none of the options|"
    r"not (?:an|in the|one of the) options?|no option|mismatch|"
    r"try again|actually|hmm+|oops|i made|i need to|let me|"
    r"the question asks|the correct option|option [a-d]|"
    r"doesn'?t match|does not match|not listed|however)\b",
    re.IGNORECASE,
)


def _quiz_quality_problem(q: dict) -> str:
    """Return a short reason when a generated question is not usable.

    Local models sometimes write a sensible-looking option set and then
    "discover" in the explanation that the numbers do not fit, rewriting the
    scenario mid-answer. Those questions are worse than no question: the
    explanation contradicts the stem. Reject them and ask for a top-up.
    """
    if not isinstance(q, dict):
        return "not an object"
    question = str(q.get("question") or "").strip()
    options = [str(o).strip() for o in (q.get("options") or [])]
    correct = str(q.get("correct") or "").strip().upper()
    explanation = str(q.get("explanation") or "").strip()

    if len(question) < 4:
        return "missing question"
    if len(options) != 4 or any(not o for o in options):
        return "not four options"
    normalised = {re.sub(r"\s+", " ", o).lower() for o in options}
    if len(normalised) < 4:
        return "duplicate options"
    if correct not in {"A", "B", "C", "D"}:
        return "missing answer key"
    if len(explanation) < 4:
        return "missing explanation"

    words = re.findall(r"[A-Za-z0-9]+", explanation)
    if len(words) > 70 or len(explanation) > 480:
        return "rambling explanation"
    if _QUIZ_META_RE.search(explanation):
        return "self-correction in explanation"
    if "?" in explanation:
        return "question inside explanation"
    numbers = re.findall(r"-?\d+(?:\.\d+)?", explanation.replace(",", ""))
    if len(numbers) > 10:
        return "too many numbers in explanation"

    # If every option is numeric, the explanation's final number must point
    # at the same letter as the key. This catches a key that survived parsing
    # but contradicts the working.
    if (
        all(re.search(r"-?\d+(?:\.\d+)?", o.replace(",", "")) for o in options)
        and numbers
    ):
        target = float(numbers[-1])
        letter = _match_number_to_options(target, options)
        if letter != correct:
            return "numeric key mismatch"
    return ""


def _match_number_to_options(expected: float, options: list[str]) -> str:
    """Match a computed number to the first option whose first number equals it."""
    for i, opt in enumerate(options):
        m = re.search(r"-?\d+(?:\.\d+)?", opt.replace(",", ""))
        if m:
            try:
                if abs(float(m.group()) - expected) < 1e-6:
                    return chr(65 + i)
            except Exception:
                continue
    return ""


def _dedupe_questions(questions: list[dict], threshold: float = 0.80) -> list[dict]:
    """Drop duplicate quizzes questions.

    LLMs frequently emit near-identical questions in one batch (same stem
    re-worded, or verbatim repeats). Duplicate questions make quizzes feel
    broken and double-count mistakes in profile stats.

    Exact normalised matches always collapse; near-duplicates collapse above
    the similarity threshold. Order is preserved (first occurrence wins).
    """
    kept: list[dict] = []

    def _norm(s: str) -> str:
        return re.sub(r"[^a-z0-9 ]", "", (s or "").lower()).strip()

    exact_seen: set[str] = set()
    kept_norms: list[tuple[str, tuple[str, ...]]] = []
    for q in questions:
        norm = _norm(q.get("question", ""))
        if not norm:
            kept.append(q)  # keep malformed rows; parsers/tests rely on passthrough
            continue
        if norm in exact_seen:
            continue
        nums = tuple(re.findall(r"\d+(?:\.\d+)?", norm))
        duplicate = False
        for prev, prev_nums in kept_norms:
            # Numeric variants ("grass has 600 kJ" vs "grass has 800 kJ")
            # are distinct questions even when the wording is almost identical.
            if nums and prev_nums and nums != prev_nums:
                continue
            if SequenceMatcher(None, norm, prev).ratio() >= threshold:
                duplicate = True
                break
        if duplicate:
            continue
        exact_seen.add(norm)
        kept_norms.append((norm, nums))
        kept.append(q)
    if len(kept) < len(questions):
        logger.info(
            "Quiz dedupe: removed %d duplicate question(s)", len(questions) - len(kept)
        )
    return kept


ollama = OllamaService()


async def _ensure_generation_model(model: str) -> None:
    """Unload the other 4B/9B text model before a study generation call.

    Keeps one generation model resident on 16 GB Macs. Embedding models are
    left alone; they are small and used by memory/RAG.
    """
    try:
        from models.database import get_config

        cfg = get_config()
        known = {
            (cfg.get("model") or "").strip(),
            (cfg.get("hard_model") or "").strip(),
            (cfg.get("fallback_model") or "").strip(),
            (cfg.get("vision_model") or "").strip(),
        }
        known.discard("")
        if model not in known:
            return
        known.discard(model)
        if not known:
            return
        loaded = await ollama.running_models()
        for loaded_model in loaded:
            if loaded_model in known:
                try:
                    await ollama.unload_model(loaded_model)
                except Exception:
                    pass
        from services.memory_guard import enforce_memory_budget

        await enforce_memory_budget(model, ollama=ollama)
    except Exception:
        return


# Import central routing
try:
    from models.database import MODELS
except Exception:
    MODELS = {
        "main": "qwen3.5:4b",
        "hard": "qwen3.5:9b",
        "embedding": "qwen3-embedding:0.6b",
    }


def _default_model() -> str:
    try:
        from models.database import get_config

        return (
            get_config().get("model")
            or get_config().get("reasoning_model")
            or MODELS["main"]
        )
    except Exception:
        return MODELS["main"]


def _hard_model() -> str:
    """Hard/deep-thinking model, falling back to the normal model."""
    try:
        from models.database import get_config

        cfg = get_config()
        hard = (cfg.get("hard_model") or "").strip()
        if hard:
            return hard
        return cfg.get("model") or cfg.get("reasoning_model") or MODELS["main"]
    except Exception:
        return MODELS.get("hard", MODELS["main"])


def model_for_task(
    level: str | None = None, hard: bool = False, task: str | None = None
) -> str:
    """Pick 4B for normal study work, 9B for hard/exam/olympiad content.

    Quizzes use the 9B even at medium level: the 4B often solves the algebra
    correctly in the explanation but writes options that omit the solution,
    which is worse than a slower generation. Flashcards/notes/summaries stay
    on the 4B. Deep-thinking/exam levels always use the 9B.
    """
    if (
        hard
        or (task or "").strip().lower() in {"quiz", "exam"}
        or (level or "").strip().lower() in {"hard", "exam", "olympiad"}
    ):
        return _hard_model()
    return _default_model()


QUIZ_LEVELS = {
    "easy": "simple recall and basic understanding, single-step problems",
    "medium": "application and some analysis, two-step problems",
    "hard": "deep analysis, multi-step reasoning, challenging edge cases",
    "exam": "timed exam simulation — comprehensive coverage, varied question types, mark-scheme style answers",
    "olympiad": "competition-level (APSMO/AMC/IMO style), highly challenging, creative lateral thinking, proof-based",
}

# Constrained decoding: the small local models are good at JSON, but only when
# the decoder is held to a schema. Text parsing remains as a fallback for
# cloud models / older Ollama builds that ignore `format`.
QUIZ_SCHEMA = {
    "type": "object",
    "properties": {
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "question": {"type": "string"},
                    "options": {"type": "array", "items": {"type": "string"}},
                    "correct": {"type": "string", "enum": ["A", "B", "C", "D"]},
                    "explanation": {"type": "string"},
                },
                "required": ["question", "options", "correct", "explanation"],
            },
        }
    },
    "required": ["questions"],
}

FLASHCARD_SCHEMA = {
    "type": "object",
    "properties": {
        "cards": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "front": {"type": "string"},
                    "back": {"type": "string"},
                },
                "required": ["front", "back"],
            },
        }
    },
    "required": ["cards"],
}


def _grade_lock_line() -> str:
    """Grade-lock snippet for every study generator prompt.

    Reads the student's Settings grade so quizzes, flashcards, notes, etc.
    are always built ONLY for their year — never younger or older content.
    """
    try:
        from models.database import get_config, get_student_grade
        from services.nsw_curriculum_service import NSWCurriculumService

        grade = get_student_grade(get_config())
        stage = NSWCurriculumService().get_stage_for_grade(grade) or ""
    except Exception:
        grade, stage = "Year 7", ""
    try:
        from services.stage_service import stage_label as _band

        band_name = _band(stage) if stage else ""
    except Exception:
        band_name = stage
    stage_txt = f" ({band_name})" if band_name else ""
    try:
        from services.profile_service import get_effective as _get_effective

        profile = _get_effective()
        system_name = profile.get("curriculum_system") or "NSW Syllabus (NESA)"
        disp_grade = profile.get("grade_label") or grade
    except Exception:
        system_name = "NSW Syllabus (NESA)"
        disp_grade = grade
    return (
        f"GRADE LOCK: The student is in {disp_grade}{stage_txt}, following the "
        f"{system_name}. "
        f"Generate ONLY that level of content consistent with the {system_name}. "
        "Never include content from younger years or older years. "
        "Do not name any other year level (for example Year 8 or Year 9) in the output."
    )


class StudyService:
    @staticmethod
    def _build_quiz_prompt(
        topic: str,
        level: str,
        num_questions: int,
        avoid_questions: list[str] | None = None,
    ) -> str:
        """Shared prompt builder so generate_quiz and generate_quiz_stream
        ask for byte-identical formats (same parser downstream)."""
        # Typo correction for common biology terms (e.g. organelles)
        topic = re.sub(r"orangell", "organell", topic, flags=re.IGNORECASE)
        topic = re.sub(r"mitocondria", "mitochondria", topic, flags=re.IGNORECASE)
        topic = re.sub(r"ribosom", "ribosome", topic, flags=re.IGNORECASE)

        level_desc = QUIZ_LEVELS.get(level, QUIZ_LEVELS["medium"])
        prompt = (
            f"Generate {num_questions} multiple-choice quiz questions SPECIFICALLY about: {topic}\n"
            f"CRITICAL: Every question MUST be directly about {topic}. Do NOT generate unrelated math if topic is biology, or vice versa.\n"
            f"Difficulty: {level_desc}\n\n"
            "Return ONLY a JSON object in this exact shape (no markdown fences, no prose):\n"
            '{"questions":[{"question":"...","options":["...","...","...","..."],'
            '"correct":"A","explanation":"..."}]}\n\n'
            f"STRICT RULES:\n"
            f"- Generate exactly {num_questions} question objects; every object must have all four fields. Never truncate the array\n"
            "- Each option string must contain ONLY the answer text. Never put 'A)', 'A,' or the letter inside an option\n"
            "- Decide the correct answer and explanation BEFORE writing the options. The question, options and explanation must describe the same unchanged scenario\n"
            "- Solve each problem yourself first, then write four options so exactly one matches your solution. Substitute the chosen value back into the equation before answering\n"
            "- 'correct' MUST be a single capital letter A, B, C or D pointing to the option that actually contains the correct answer\n"
            f"- For maths, verify the arithmetic before marking: e.g. 45+23=68, so correct must be the letter with 68\n"
            "- For 10% energy-transfer questions, multiply the starting energy by 0.1 for each level; the answer is the energy value, not the number 10\n"
            "- Explanations must be 1-2 short sentences (max 45 words). Never revise numbers or say 'Wait', 'Let's', 'However', 'none of the options', or any self-correction\n"
            "- If the numbers do not produce a clean option, use a conceptual question with no numbers instead of forcing arithmetic\n"
            "- The explanation must just explain the solution, with no commentary about instructions, constraints or your reasoning process\n"
            "- Do NOT mention year levels, stages, syllabus names or curriculum codes\n"
            "- Do NOT invent citations, URLs, page numbers or sources — no [1], no http — quiz is closed-book\n"
            "- If you include a number in explanation, it MUST equal the number in the correct option\n"
            '- Example (do not copy): {"question":"Solve 2x + 1 = 11","options":["3","4","5","6"],"correct":"C","explanation":"2x = 10, so x = 5."}\n'
            f"- {_grade_lock_line()}"
        )
        if avoid_questions:
            prompt += (
                "\nDo NOT repeat or paraphrase any of these existing questions:\n"
                + "\n".join(f"- {q[:140]}" for q in avoid_questions[:6])
                + "\n"
            )
        return prompt

    async def _generate_clean_quiz(
        self,
        topic: str,
        level: str,
        num_questions: int,
        model: str,
    ) -> list[dict]:
        """Generate, validate and top-up quiz questions.

        One bad question in a batch used to poison the whole quiz (the 9B
        sometimes invents options first and then rewrites the scenario in the
        explanation to make them fit). Validate each item, drop the bad ones,
        and ask only for the missing questions.
        """
        num_questions = max(1, min(10, int(num_questions)))
        await _ensure_generation_model(model)
        questions: list[dict] = []
        is_fallback = model == _default_model()
        attempts = 2
        # 9B generation on a 13–16 GB Mac is routinely ~85–110s for a short
        # quiz once the model is loaded. The former 50s ceiling cancelled the
        # request after its first structured-output retry; the student then
        # saw "No questions generated" even though the model was healthy.
        attempt_timeout = 90 if is_fallback else 120

        for attempt in range(attempts):
            need = num_questions - len(questions)
            if need <= 0:
                break
            prompt = self._build_quiz_prompt(
                topic,
                level,
                need,
                avoid_questions=[q["question"] for q in questions],
            )
            try:
                response = await asyncio.wait_for(
                    ollama.complete(
                        model,
                        prompt,
                        think=False,
                        json_schema=QUIZ_SCHEMA,
                        context_window=3072,
                        temperature=0.0,
                        max_tokens=1400,
                        timeout=attempt_timeout + 5,
                        use_cache=False,
                    ),
                    timeout=attempt_timeout,
                )
            except Exception as e:
                logger.warning(
                    "Quiz generation attempt %s failed (%s): %s",
                    attempt + 1,
                    type(e).__name__,
                    e,
                )
                continue

            batch = self._parse_quiz(response)
            logger.info(
                "Quiz attempt %s: response=%s chars, parsed=%s questions",
                attempt + 1,
                len(response or ""),
                len(batch),
            )
            if not batch:
                continue
            batch = _dedupe_questions(batch)
            batch = _repair_quiz_math(batch)
            batch = _repair_quiz_numeric(batch)

            valid: list[dict] = []
            for q in batch:
                problem = _quiz_quality_problem(q)
                if problem:
                    logger.info(
                        "Dropping low-quality quiz question (%s): %s",
                        problem,
                        str(q.get("question") or "")[:90],
                    )
                    continue
                valid.append(q)
            logger.info("Quiz attempt %s: %s valid questions", attempt + 1, len(valid))
            if not valid:
                continue
            questions = _dedupe_questions(questions + valid)[:num_questions]

        if not questions and model != _default_model():
            # Quizzes normally run on the 9B. If it is unavailable (cold
            # runner, timeout, memory pressure), a 4B quiz is still better
            # than an empty screen; the validator applies the same rules.
            fallback = _default_model()
            logger.warning(
                "Quiz generation failed on %s; retrying with %s", model, fallback
            )
            return await self._generate_clean_quiz(
                topic, level, num_questions, fallback
            )
        return questions[:num_questions]

    async def generate_quiz_stream(
        self,
        topic: str,
        level: str = "medium",
        num_questions: int = 5,
        model: str | None = None,
        timeout: float = 120,
    ):
        """Streaming quiz: yields ('total', n), then ('question', q) +
        ('progress', done, total) as EACH question finishes verification
        (asyncio.as_completed — no waiting for the slowest one).

        Timed-out leftovers are yielded unverified so the stream always
        terminates with a full set. Powers POST /study/quiz/stream.
        """
        model = model or model_for_task(level, task="quiz")
        try:
            raw_questions = await self._generate_clean_quiz(
                topic, level, num_questions, model
            )
        except Exception as e:
            yield ("error", f"Generation failed: {e}")
            return
        if not raw_questions:
            yield ("error", "No questions generated — try a different topic.")
            return

        total = len(raw_questions)
        yield ("total", total)
        # Reuse the generation model so a 9B quiz does not load the 4B verifier
        # alongside it. Google is still an independent signal.
        verify_model = model
        owners = {
            asyncio.ensure_future(
                self._verify_single_question(q, topic, verify_model)
            ): q
            for q in raw_questions
        }
        pending = set(owners)
        done_n = 0
        deadline = asyncio.get_running_loop().time() + timeout

        def _unverified(raw):
            q = dict(raw) if isinstance(raw, dict) else {}
            q.pop("_deterministic_verified", None)
            q.setdefault("question", "")
            q.setdefault("options", [])
            q.setdefault("correct", "")
            q.setdefault("explanation", "")
            q.setdefault("verified", "unverified")
            return q

        try:
            while pending:
                wait_for = max(0.1, deadline - asyncio.get_running_loop().time())
                done_set, pending = await asyncio.wait(
                    pending,
                    timeout=wait_for,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if not done_set:
                    break  # overall budget spent — fall through to leftovers
                for task in done_set:
                    raw = owners.pop(task, None)
                    done_n += 1
                    try:
                        q = task.result()
                    except Exception as e:
                        logger.warning("Stream verify failed, using raw: %s", e)
                        q = None
                    if not isinstance(q, dict) or not q.get("options"):
                        q = _unverified(raw)
                    yield ("question", q)
                    yield ("progress", done_n, total)
            # Leftovers (timed out): yield raw so the set is complete
            for task in list(pending):
                task.cancel()
                raw = owners.pop(task, None)
                done_n += 1
                yield ("question", _unverified(raw))
                yield ("progress", done_n, total)
        except asyncio.CancelledError:
            for task in pending:
                task.cancel()
            raise

    async def generate_quiz(
        self,
        topic: str,
        level: str = "medium",
        num_questions: int = 5,
        model: str | None = None,
        verify: bool | None = None,
    ) -> list[dict]:
        """Generate quiz — VERIFIED by default (as requested).

        Verification (second model + Google) runs in parallel so 5q
        verifies in ~8-12s (not 60s sequential). Use verify=False for
        instant unverified mode, or ARIA_QUIZ_VERIFY=0 to default-off.
        """
        if verify is None:
            env = os.environ.get("ARIA_QUIZ_VERIFY", "1").lower()
            verify = env not in ("0", "false", "no", "off")

        # Typo correction for common biology terms (e.g. organelles)
        model = model or model_for_task(level, task="quiz")
        topic = re.sub(r"orangell", "organell", topic, flags=re.IGNORECASE)
        topic = re.sub(r"mitocondria", "mitochondria", topic, flags=re.IGNORECASE)
        topic = re.sub(r"ribosom", "ribosome", topic, flags=re.IGNORECASE)

        raw_questions = await self._generate_clean_quiz(
            topic, level, num_questions, model
        )
        if not raw_questions:
            return []

        if not verify:
            for q in raw_questions:
                q.pop("_deterministic_verified", None)
                q.setdefault("verified", "unverified")
            return raw_questions

        # Verified path — bounded by overall timeout so we never hang "forever"
        try:
            verified = await asyncio.wait_for(
                self._verify_quiz(raw_questions, topic, verify_model=model),
                timeout=25,
            )
            return verified
        except TimeoutError:
            logger.warning(
                "Quiz verification timed out (25s), returning original questions"
            )
            for q in raw_questions:
                q.pop("_deterministic_verified", None)
                q.setdefault("verified", "original")
            return raw_questions

    async def _verify_quiz(
        self, questions: list[dict], topic: str, verify_model: str | None = None
    ) -> list[dict]:
        """Verify all quiz questions IN PARALLEL (was sequential — the main slowdown).

        Memory optimisation: reuses single gemma model, no second large model.
        Concurrency is bounded by OllamaService's MAX_CONCURRENT_CALLS (2) semaphore,
        so parallel gather still queues safely without OOM.
        """
        if verify_model is None:
            verify_model = _default_model()

        tasks = [
            self._verify_single_question(q, topic, verify_model) for q in questions
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        out: list[dict] = []
        for q, res in zip(questions, results):
            if isinstance(res, Exception):
                logger.warning(
                    "Verification failed for question, using original: %s", res
                )
                q["verified"] = "original"
                out.append(q)
            elif isinstance(res, dict):
                out.append(res)
            else:
                q["verified"] = "original"
                out.append(q)
        return out

    async def _verify_single_question(
        self, q: dict, topic: str, verify_model: str
    ) -> dict:
        """Verify a single question — math direct + second model + Google IN PARALLEL with timeouts."""
        if q.pop("_deterministic_verified", False):
            # Already solved deterministically (sympy or the energy-chain
            # solver). A second model cannot improve on exact arithmetic.
            q["verified"] = "triple_verified"
            return q
        question_text = q["question"]
        options = q["options"]
        claimed_correct = q.get("correct", "")

        # Direct math solve (strongest signal for arithmetic, e.g. 45+23=68)
        math_answer = _solve_simple_math(question_text, options)

        options_text = "\n".join(
            f"{chr(65 + i)}) {opt}" for i, opt in enumerate(options)
        )

        # Run model + Google concurrently, each with its own timeout
        model_coro = self._ask_second_model(
            question_text, options_text, claimed_correct, verify_model
        )
        google_coro = self._verify_with_google(question_text, options, topic)

        try:
            model_answer, google_answer = await asyncio.gather(
                asyncio.wait_for(model_coro, timeout=12),
                asyncio.wait_for(google_coro, timeout=8),
            )
        except TimeoutError:
            # If one times out, gather with return_exceptions fallback
            # Re-run with individual handling to salvage the other
            model_answer, google_answer = "", ""
            try:
                model_answer = await asyncio.wait_for(
                    self._ask_second_model(
                        question_text, options_text, claimed_correct, verify_model
                    ),
                    timeout=6,
                )
            except Exception:
                pass
            try:
                google_answer = await asyncio.wait_for(
                    self._verify_with_google(question_text, options, topic), timeout=5
                )
            except Exception:
                pass
        except Exception:
            model_answer, google_answer = "", ""
            # try individually with short timeouts
            try:
                model_answer = await asyncio.wait_for(
                    self._ask_second_model(
                        question_text, options_text, claimed_correct, verify_model
                    ),
                    timeout=6,
                )
            except Exception:
                pass
            try:
                google_answer = await asyncio.wait_for(
                    self._verify_with_google(question_text, options, topic), timeout=5
                )
            except Exception:
                pass

        # Cross-compare all signals (handles empty strings gracefully) — math has highest weight
        if isinstance(model_answer, Exception):
            model_answer = ""
        if isinstance(google_answer, Exception):
            google_answer = ""
        if math_answer and math_answer in "ABCD":
            # Math direct solve is deterministic — trust it over model/Google if it disagrees
            # Still run cross-compare but with math as strong vote (count double)
            final_q = self._cross_compare(
                q, claimed_correct, model_answer or "", google_answer or "", math_answer
            )
        else:
            final_q = self._cross_compare(
                q, claimed_correct, model_answer or "", google_answer or "", ""
            )

        # Post-check: if the explanation's closing number contradicts the chosen
        # key, that is a disagreement worth surfacing — NOT a licence to rewrite
        # the answer key. Rewriting caused corruption on non-numeric questions
        # (e.g. explanation mentioning "step 3" flipped the key to option C).
        # Rules:
        #  * Only the deterministic math solver may change the key, and only
        #    when the explanation confirms the same value.
        #  * Any other contradiction downgrades the question to "disputed".
        try:
            exp = final_q.get("explanation", "") or ""
            exp_nums = re.findall(r"-?\d+(?:\.\d+)?", exp.replace(",", ""))
            if exp_nums and any(re.search(r"\d", opt) for opt in options):
                exp_last = exp_nums[-1]
                exp_letter = _match_number_to_options(float(exp_last), options)
                if exp_letter and final_q.get("correct") != exp_letter:
                    if math_answer and math_answer == exp_letter:
                        # Deterministic math + explanation agree against the key — fix it.
                        logger.info(
                            "Fixing key via deterministic math: explanation and solver say %s, key was %s",
                            exp_letter,
                            final_q.get("correct"),
                        )
                        final_q["correct"] = exp_letter
                        final_q["verified"] = "math_corrected"
                    else:
                        # Contradiction without deterministic confirmation — flag, never rewrite.
                        if final_q.get("verified") in (
                            "triple_verified",
                            "majority_verified",
                            "math_corrected",
                            "original",
                        ):
                            final_q["verified"] = "disputed"
        except Exception:
            pass
        return final_q

    async def _ask_second_model(
        self, question: str, options_text: str, claimed: str, model: str
    ) -> str:
        """Ask a second model to pick the correct answer — fast timeout."""
        prompt = (
            f"Answer this multiple-choice question. Reply with ONLY the letter (A, B, C, or D).\n\n"
            f"Question: {question}\n"
            f"{options_text}\n\n"
            f"Your answer (just the letter):"
        )
        try:
            response = await ollama.complete(
                model,
                prompt,
                system="You are a factual assistant. Answer only with the correct letter.",
                timeout=12,
                context_window=2048,
                max_tokens=16,
            )
            # Extract letter from response
            m = re.search(r"([A-Da-d])", response.strip())
            if m:
                return m.group(1).upper()
        except Exception as e:
            logger.warning("Second model verification failed: %s", e)
        return ""

    async def _verify_with_google(
        self, question: str, options: list[str], topic: str
    ) -> str:
        """Search Google to fact-check the answer — capped to 2 results for speed."""
        try:
            from services.research_service import ResearchService

            research = ResearchService()

            # Build a search query from the question — truncate to keep Google fast
            search_query = f"{topic} {question[:120]}"
            results = await research.search(search_query, max_results=2)

            if not results:
                return ""

            # Combine search snippets into a token set + vocabulary
            hit_text = " ".join(
                f"{r.get('title', '')} {r.get('snippet', '')}" for r in results
            ).lower()
            vocab = re.findall(r"\b[a-zA-Z]{3,}\b", hit_text)
            vocab_nums = set(re.findall(r"\b\d+\b", hit_text))

            # Option words that add information beyond the question itself —
            # generic/stop words and words already in the question are noise.
            q_words = set(re.findall(r"\b[a-zA-Z]{3,}\b", question.lower()))
            stopwords = {
                "a",
                "an",
                "the",
                "is",
                "it",
                "in",
                "on",
                "at",
                "to",
                "for",
                "of",
                "and",
                "or",
                "but",
                "with",
                "this",
                "that",
                "from",
                "are",
                "be",
                "was",
                "were",
                "can",
                "could",
                "would",
                "should",
                "all",
                "above",
                "none",
                "which",
                "what",
                "does",
                "who",
                "why",
                "most",
                "them",
                "their",
                "these",
                "those",
                "not",
            }

            def _sig_words(opt: str) -> list[str]:
                return [
                    w
                    for w in re.findall(r"\b[a-zA-Z]{3,}\b", opt.lower())
                    if w not in q_words and w not in stopwords
                ]

            # Detect numeric options (e.g. 67, 68, 78) — handle separately
            has_numeric_opts = any(re.search(r"\d", opt) for opt in options)

            # Score each option: distinctive term occurrences in snippets, with
            # fuzzy tolerance for inflection (evaporation vs evaporates).
            best_letter, best_score = "", 0.0
            for i, opt in enumerate(options):
                sig = _sig_words(opt)
                if (
                    not sig
                ):  # "All of the above" / "None of the above" — no signal, skip
                    continue
                score = 0.0
                for w in sig:
                    exact = sum(1 for t in vocab if t == w)
                    if exact:
                        score += 2.0 * exact
                        continue
                    # fuzzy: allow inflection (evaporation/evaporates) but block atom/atomic false positive
                    for t in vocab:
                        if abs(len(t) - len(w)) <= 1 and _fuzz_ratio(t, w) >= 0.72:
                            score += 1.0
                            break
                # Reward options whose whole phrase is echoed in snippets
                if len(sig) >= 2 and all(t in hit_text for t in sig):
                    score += 1.5
                # Numeric bonus: if option contains a number that appears in snippet
                if has_numeric_opts:
                    nums = re.findall(r"\b\d+\b", opt)
                    for num in nums:
                        if num in vocab_nums:
                            score += 2.0
                        # Also check hit_text directly for numbers in context
                        if num in hit_text:
                            score += 1.0
                if score > best_score:
                    best_score, best_letter = score, chr(65 + i)

            return best_letter if best_score > 0 else ""
        except Exception as e:
            logger.warning("Google verification failed: %s", e)
            return ""

    def _cross_compare(
        self,
        q: dict,
        claimed: str,
        model_answer: str,
        google_answer: str,
        math_answer: str = "",
    ) -> dict:
        """Compare claimed, model, google, and math-direct answers. Pick the best."""
        # Math direct is deterministic — single vote, anchor logic handles priority without double-weight inflation
        answers = [claimed, model_answer, google_answer]
        if math_answer and math_answer in "ABCD":
            answers.append(math_answer)
        valid = [a for a in answers if a in {"A", "B", "C", "D"}]

        if not valid:
            q["verified"] = "no_data"
            return q
        if len(valid) == 1:
            # Only the generated key is present; the second model/Google gave
            # no usable signal. Keep the key but don't call it disputed.
            q["verified"] = "original"
            return q

        # Count votes
        from collections import Counter

        votes = Counter(valid)
        majority_answer, majority_count = votes.most_common(1)[0]

        # Math anchor: if math says X and at least one other agrees, trust math
        if math_answer and math_answer in "ABCD" and votes[math_answer] >= 2:
            q["correct"] = math_answer
            q["verified"] = (
                "triple_verified" if votes[math_answer] >= 3 else "majority_verified"
            )
            return q
        # Math alone (uncorroborated but deterministic) — correct arithmetic error, mark separately
        if math_answer and math_answer in "ABCD" and claimed != math_answer:
            q["correct"] = math_answer
            q["verified"] = "math_corrected"
            return q

        if majority_count >= 2:
            # At least 2 agree
            q["correct"] = majority_answer
            if majority_count >= 3:
                q["verified"] = "triple_verified"
            else:
                q["verified"] = "majority_verified"
        else:
            # All disagree — use the original claimed answer but flag it
            q["verified"] = "disputed"

        return q

    async def generate_flashcards(
        self, topic: str, num_cards: int = 10, model: str | None = None
    ) -> list[dict]:
        model = model or _default_model()
        await _ensure_generation_model(model)
        prompt = (
            f"Generate exactly {num_cards} study flashcards about: {topic}\n"
            "Return ONLY a JSON object in this exact shape (no markdown fences, "
            'no prose): {"cards":[{"front":"clear question or key term",'
            '"back":"complete, correct answer"}]}\n'
            "Fronts must be grammatical questions or key terms; backs must be one "
            "complete sentence. No numbering, tables, calculations or extra "
            "commentary. Do not mention year levels, stages, syllabus names or "
            "curriculum codes in the cards; teach the content itself. "
            + _grade_lock_line()
        )
        try:
            response = await asyncio.wait_for(
                ollama.complete(
                    model,
                    prompt,
                    think=False,
                    json_schema=FLASHCARD_SCHEMA,
                    context_window=2048,
                    temperature=0.2,
                    timeout=_flashcards_timeout() + 5,
                ),
                timeout=_flashcards_timeout(),
            )
        except (TimeoutError, httpx.HTTPError, OSError) as exc:
            logger.warning(
                "Flashcard generation unavailable (%s); returning partial", exc
            )
            return []
        cards = self._parse_flashcards(response)

        # Small models sometimes return fewer cards than asked. Ask once for
        # the missing ones rather than silently under-delivering.
        if 0 <= len(cards) < num_cards:
            remaining = num_cards - len(cards)
            existing = "; ".join(c["front"] for c in cards)
            top_up_prompt = (
                f"Generate exactly {remaining} MORE study flashcards about: {topic}\n"
                "Return ONLY a JSON object in this exact shape: "
                '{"cards":[{"front":"clear question or key term",'
                '"back":"complete, correct answer"}]}\n'
                f"Do not repeat or rephrase any of these existing fronts: {existing}\n"
                "No markdown fences, no prose. Do not mention year levels, stages, "
                "syllabus names or curriculum codes. " + _grade_lock_line()
            )
            try:
                more = await asyncio.wait_for(
                    ollama.complete(
                        model,
                        top_up_prompt,
                        think=False,
                        json_schema=FLASHCARD_SCHEMA,
                        context_window=2048,
                        temperature=0.2,
                        timeout=max(20.0, _flashcards_timeout() * 0.6) + 5,
                    ),
                    timeout=max(20.0, _flashcards_timeout() * 0.6),
                )
                seen = {c["front"].strip().lower() for c in cards}
                for card in self._parse_flashcards(more):
                    key = card["front"].strip().lower()
                    if key not in seen:
                        cards.append(card)
                        seen.add(key)
            except Exception as e:
                logger.warning("Flashcard top-up failed: %s", e)
        return cards[:num_cards]

    async def generate_summary(self, text: str, model: str = "qwen3.5:4b") -> str:
        prompt = (
            f"Summarise the following in clear, simple language.\n"
            f"{_grade_lock_line()}\n"
            f"Include: key points, important vocabulary, main ideas.\n\n{text[:4000]}"
        )
        try:
            summary = await asyncio.wait_for(
                ollama.complete(
                    model,
                    prompt,
                    think=False,
                    context_window=2048,
                    timeout=_summary_timeout() + 5,
                ),
                timeout=_summary_timeout(),
            )
        except (TimeoutError, httpx.HTTPError, OSError) as exc:
            logger.warning(
                "Summary generation unavailable (%s); using extractive fallback", exc
            )
            return _summary_fallback(text)
        if not str(summary or "").strip():
            return _summary_fallback(text)
        return summary

    def _parse_quiz(self, text: str) -> list[dict]:
        questions = []
        # Preferred: JSON from Qwen3.5. Local Ollama builds may lack
        # schema-constrained decoding, so accept fenced/lightly malformed JSON
        # and recover individual question objects when one item is broken.
        # Qwen sometimes closes the options array after the first option and
        # then lists the rest outside it:
        #   "options":["Glucose"],"Oxygen","Carbon Dioxide","Water"]
        # Repair that shape before JSON parsing.
        text = re.sub(
            r'("options"\s*:\s*\[\s*"[^"]*")\s*\]\s*,\s*'
            r'((?:"[^"]*"\s*,\s*)*"[^"]*")\s*\]',
            r"\1, \2]",
            text,
        )
        data = _json_loads_lenient(text)
        if isinstance(data, dict):
            data = (
                data.get("questions")
                or data.get("quiz")
                or ([data] if ("question" in data or "q" in data) else None)
            )
        if not isinstance(data, list):
            data = [
                obj
                for obj in _extract_json_objects(text)
                if obj.get("question") or obj.get("q")
            ]
        try:
            for item in data:
                if not isinstance(item, dict):
                    continue
                qtext = str(item.get("question") or item.get("q") or "").strip()
                opts = [
                    re.sub(r"^[A-D]\s*[\).,:\-]\s*", "", str(o)).strip()
                    for o in (item.get("options") or [])
                    if str(o).strip()
                ]
                if not qtext or len(opts) < 4:
                    continue
                correct = str(item.get("correct") or item.get("answer") or "").strip()
                if correct.isdigit() and 0 <= int(correct) <= 3:
                    correct = chr(65 + int(correct))
                correct = correct.upper()
                if correct not in {"A", "B", "C", "D"}:
                    # Some models return the full option text instead.
                    for idx, opt in enumerate(opts[:4]):
                        if correct.lower() == opt.lower():
                            correct = chr(65 + idx)
                            break
                    else:
                        correct = ""
                questions.append(
                    {
                        "question": qtext,
                        "options": opts,
                        "correct": correct,
                        "explanation": str(item.get("explanation") or "").strip(),
                    }
                )
            if questions:
                return questions[:10]
        except Exception:
            pass

        # Legacy text format: Q1:, Q[1]:, Q 1., Question 1:, or 1.
        blocks = re.split(
            r"(?:\bQ\s*\[?\d+\]?\s*[:\.\)]\s*|\bQuestion\s+\d+\s*[:\.\)]\s*|^\s*\d+[\.\)]\s+)",
            text,
            flags=re.MULTILINE,
        )
        for block in blocks[1:]:
            lines = [l.strip() for l in block.strip().split("\n") if l.strip()]
            if not lines:
                continue
            q = {"question": lines[0], "options": [], "correct": "", "explanation": ""}
            for line in lines[1:]:
                if re.match(r"^[A-Da-d][\.:\)\-]\s*", line):
                    # One-line options: "A) x  B) y  C) z  D) w" — small models
                    # often emit all four on one line; split before B/C/D.
                    inline = re.split(r"\s+(?=[B-Da-d]\s*[\.\:\)\-]\s*)", line)
                    if len(inline) > 1:
                        for seg in inline:
                            q["options"].append(
                                re.sub(r"^[A-Da-d][\.:\)\-]\s*", "", seg).strip()
                            )
                    else:
                        q["options"].append(
                            re.sub(r"^[A-Da-d][\.:\)\-]\s*", "", line).strip()
                        )
                elif (
                    re.search(r"(?i)\b(correct|answer)\b", line)
                    and not re.search(r"(?i)^explanation", line)
                    and len(line) < 120
                ):
                    # "Correct: B", "Correct answer: B", "The correct answer is B",
                    # "Correct: (B)" — the answer letter is the last standalone
                    # A-D token on the line (ignore 'a' inside words like "answer").
                    letters = re.findall(r"\b[A-Da-d]\b", line)
                    if letters:
                        q["correct"] = letters[-1].upper()
                elif re.match(r"(?i)^explanation\s*[:\-]\s*", line) or (
                    q["correct"] and len(line) > 15
                ):
                    q["explanation"] = (q["explanation"] + " " + line).strip()
            if len(q["options"]) >= 4:
                questions.append(q)
        return questions[:10]

    def _parse_flashcards(self, text: str) -> list[dict]:
        """Parse all flashcard formats the local model actually emits.

        Small models copy the prompt's labels inconsistently — ``front:``,
        ``**FRONT:**``, ``FLASHCARD:``, with ``|`` or ``|||`` — so accept all of
        them, de-duplicate by front, and fall back to a JSON array.
        """
        cards: list[dict] = []
        seen: set[str] = set()

        def add(front: str, back: str) -> None:
            f = re.sub(r"\s+", " ", front or "").strip(" -–—:;*_")
            b = re.sub(r"\s+", " ", back or "").strip(" -–—:;*_")
            if not f or not b:
                return
            key = f.lower()
            if key in seen:
                return
            seen.add(key)
            cards.append({"front": f, "back": b})

        # Label may be plain (FRONT:), bold-inclusive (**FRONT:**) or
        # bold-exclusive (**FRONT**:). The same applies after the separator.
        pattern = re.compile(
            r"(?im)^[>*\-•\s]*[*_]{0,2}(?:flashcard|front)"
            r"(?:[*_]{0,2}:|:\s*[*_]{0,2})\s*(.+?)\s*"
            r"(?:\|\|\||\|)\s*"
            r"(?:[*_]{0,2}back(?:[*_]{0,2}:|:\s*[*_]{0,2})\s*)?"
            r"(.+?)\s*$"
        )
        for match in pattern.finditer(text or ""):
            add(match.group(1), match.group(2))

        if not cards:
            data = _json_loads_lenient(text)
            if isinstance(data, dict):
                data = (
                    data.get("cards")
                    or data.get("flashcards")
                    or ([data] if ("front" in data or "back" in data) else None)
                )
            if not isinstance(data, list):
                # Recover individual card objects even when one object in the
                # array is malformed (e.g. a stray bare token).
                data = _extract_json_objects(text)
            for item in data:
                if isinstance(item, dict):
                    add(
                        str(item.get("front", "")),
                        str(item.get("back", "")),
                    )
        return cards[:20]

    async def generate_notes(
        self, topic: str, style: str = "structured", model: str = "qwen3.5:4b"
    ) -> str:
        style_desc = {
            "structured": "well-organised with headings, bullet points, key terms bolded",
            "cornell": "Cornell note format: main notes right, cue questions left, summary at bottom",
            "outline": "hierarchical outline with numbered sections and sub-sections",
            "simple": f"simple clear bullet points. {_grade_lock_line()}",
        }.get(style, "structured")
        prompt = (
            f"Create comprehensive study notes about: {topic}\n"
            f"Style: {style_desc}\n"
            f"Include: key concepts, important definitions, examples, common mistakes.\n"
            f"{_grade_lock_line()}"
        )
        try:
            notes = await ollama.complete(
                model,
                prompt,
                think=False,
                context_window=2048,
                timeout=_notes_timeout(),
            )
        except (TimeoutError, httpx.HTTPError, OSError) as exc:
            logger.warning("Notes generation unavailable (%s); using scaffold", exc)
            return _notes_fallback(topic, style)
        if not str(notes or "").strip():
            logger.warning("Notes generation returned blank output; using scaffold")
            return _notes_fallback(topic, style)
        return notes

    async def generate_essay_feedback(
        self, essay: str, topic: str = "", model: str = "qwen3.5:4b"
    ) -> str:
        prompt = (
            f"Analyse this essay and provide detailed feedback.\n"
            f"Topic: {topic or 'not specified'}\n\n"
            f"Essay:\n{essay[:4000]}\n\n"
            f"Provide feedback on:\n"
            f"1. Thesis strength and clarity\n"
            f"2. Argument structure and logical flow\n"
            f"3. Evidence quality and use of examples\n"
            f"4. Grammar, spelling, and punctuation\n"
            f"5. Vocabulary and expression\n"
            f"6. Introduction and conclusion effectiveness\n"
            f"7. Overall coherence\n\n"
            f"For each area give a rating (Needs Work/Good/Very Good/Excellent)\n"
            f"and specific suggestions with examples of how to improve.\n"
            f"End with an overall rating and top 3 improvements to make.\n"
            f"{_grade_lock_line()}"
        )
        return await ollama.complete(
            model,
            prompt,
            system="You are an expert English teacher providing constructive essay feedback.",
            think=False,
            context_window=2048,
        )

    async def generate_formula_reference(
        self, topic: str, model: str = "qwen3.5:4b"
    ) -> str:
        prompt = (
            f"Provide a comprehensive formula reference for: {topic}\n\n"
            f"For each formula include:\n"
            f"- Name of the formula\n"
            f"- The equation (use clear notation)\n"
            f"- What each variable/symbol means\n"
            f"- When to use it\n"
            f"- A worked example\n"
            f"- Common mistakes to avoid\n\n"
            f"Format clearly with headings. {_grade_lock_line()}"
        )
        return await ollama.complete(
            model,
            prompt,
            system="You are a maths/science tutor creating a clear formula reference sheet.",
            think=False,
            context_window=2048,
        )

    async def generate_timeline(self, topic: str, model: str = "qwen3.5:4b") -> str:
        prompt = (
            f"Create a detailed chronological timeline for: {topic}\n\n"
            f"Format as a structured list:\n"
            f"[Date/Period] — [Event]\n"
            f"  Cause: [what led to this]\n"
            f"  Significance: [why it matters]\n\n"
            f"Include 10-15 key events. Show cause-and-effect relationships.\n"
            f"Use clear dates/periods. {_grade_lock_line()}"
        )
        return await ollama.complete(
            model,
            prompt,
            system="You are a history expert creating a clear, educational timeline.",
            think=False,
            context_window=2048,
        )

    async def generate_cheatsheet(
        self, topic: str, subject: str = "", model: str = "qwen3.5:4b"
    ) -> str:
        """One printable page per topic: formulas, definitions, gotchas.
        Made for the morning bus ride — dense but scannable, fits ~1 page."""
        subj = f"Subject: {subject}\n" if subject else ""
        prompt = (
            "Create a ONE-PAGE cheat sheet a student can revise on the bus.\n"
            f"{subj}Topic: {topic}\n\n"
            "STRICT FORMAT (markdown, keep it tight — max ~450 words total):\n"
            "## <topic> — Cheat Sheet\n"
            "### 🔑 Key definitions (5-7 max)\n"
            "- **Term** — one-line definition\n"
            "### 📐 Must-know formulas\n"
            "- **Name**: `formula` — what each symbol means, when to use it\n"
            "### ⚠️ Gotchas (3-5 exam traps)\n"
            "- Trap → correct approach\n"
            "### ⚡ 60-second recall\n"
            "- 5 rapid-fire check questions (no answers — student self-tests)\n\n"
            "RULES:\n"
            "- Dense, no fluff, no intro paragraph.\n"
            "- Use LaTeX $...$ for math.\n"
            "- Australian curriculum examples where relevant.\n"
            f"- {_grade_lock_line()} Exam-sharp."
        )
        return await ollama.complete(
            model,
            prompt,
            system="You are ARIA, creating ultra-concise one-page exam cheat sheets.",
            think=False,
            context_window=2048,
        )

    async def generate_worksheet(
        self,
        topic: str,
        grade: str = "Year 10",
        question_count: int = 10,
        include_answers: bool = True,
        model: str | None = None,
    ) -> str:
        model = model or _default_model()
        # NSW students get the curated stage + outcome context; other
        # countries get their curriculum system named and a country-grade
        # label instead (no curated outcome lists outside NSW yet).
        try:
            from services.profile_service import get_effective as _get_effective

            profile = _get_effective()
        except Exception:
            profile = {}
        country = profile.get("country", "au")
        curriculum_system = profile.get("curriculum_system") or "NSW Syllabus (NESA)"
        disp_grade = profile.get("grade_label") or grade
        teaching_ctx = ""
        if country == "au":
            from data.nsw_curriculum import detect_stage, get_curriculum_context

            stage = detect_stage(grade)
            try:
                from services.stage_service import stage_label as _band

                stage_disp = _band(stage) or stage
            except Exception:
                stage_disp = stage
            curriculum_ctx = get_curriculum_context(topic, stage, topic)
            teaching_ctx = f"NSW STAGE: {stage_disp}\nNSW CURRICULUM CONTEXT:\n{curriculum_ctx}\n\n"
        else:
            teaching_ctx = (
                f"CURRICULUM: {curriculum_system} ({profile.get('country_name')}).\n"
                f"Teach strictly to {disp_grade} scope from that curriculum. "
                "There is no curated outcome list for this country yet, so "
                "align by curriculum system and grade.\n\n"
            )

        # Split questions into three difficulty tiers
        q1 = max(2, question_count // 4)  # mild
        q2 = max(3, question_count // 2)  # medium
        q3 = question_count - q1 - q2  # spicy/extension

        ans = (
            (
                "Include a separate ANSWER KEY at the end with full worked solutions "
                "for every question. Mark each answer with its question number."
            )
            if include_answers
            else "Do NOT include answers."
        )

        prompt = (
            f"You are an expert school teacher creating a professional worksheet "
            f"aligned to the {curriculum_system}, in the style of Tutero.com — clean, "
            "differentiated, curriculum-aligned.\n\n"
            f"TOPIC: {topic}\n"
            f"GRADE: {disp_grade}\n"
            f"{teaching_ctx}"
            f"GRADE LOCK: All questions must be {disp_grade}-level only. "
            f"Never include content from younger years or older years.\n"
            f"TOTAL QUESTIONS: {question_count} (split: {q1} mild + {q2} medium + {q3} spicy)\n\n"
            "=== WORKSHEET STRUCTURE (Tutero style) ===\n\n"
            "HEADER:\n"
            "- Worksheet title (clear, topic-specific)\n"
            "- Student Name: ____________\n"
            "- Date: ____________\n"
            "- Subject & Stage/Grade\n\n"
            "LEARNING INTENT:\n"
            "- One sentence: What students will learn\n"
            "- 3-4 Success Criteria as 'I can...' statements\n\n"
            "--- SECTION 1: MILD (Foundational) ---\n"
            f"Provide {q1} questions that check basic understanding.\n"
            "These are MCQ (4 options A-D) or simple one-line recall questions.\n"
            "Bloom's level: Remember, Understand.\n"
            "Include a THINKING TIME hint for the first question.\n\n"
            "--- SECTION 2: MEDIUM (Proficient) ---\n"
            f"Provide {q2} questions that apply knowledge.\n"
            "Mix of short answer (2-4 sentences), calculations, and short-problem questions.\n"
            "Bloom's level: Apply, Analyse.\n"
            f"Use real-world {profile.get('examples_hint', 'Australian')} contexts where relevant.\n\n"
            "--- SECTION 3: SPICY (Extension) ---\n"
            f"Provide {q3} questions that challenge thinking.\n"
            "Extended response, essay-style, evaluate/create tasks, or complex multi-step problems.\n"
            "Bloom's level: Evaluate, Create.\n"
            "These are exit-point questions for students who finish early.\n\n"
            "MARKS:\n"
            "- Show [x marks] next to each question\n"
            f"- Total ~{question_count * 3} marks\n"
            "- MCQs: 1 mark, Short answer: 2-3 marks, Extended: 4-6 marks, Problems: 3-5 marks\n\n"
            "FORMATTING:\n"
            "- Use markdown: ## for section headers, numbered questions, bold for key terms\n"
            "- Leave clear space (blank lines) between questions for student answers\n"
            "- Clean, uncluttered layout\n\n"
            f"{ans}\n\n"
            "Now generate the complete worksheet."
        )

        system = (
            f"You are a senior school teacher creating professional worksheets aligned "
            f"to the {curriculum_system}, modelled after Tutero.com's differentiated "
            "format. "
            "Worksheets must have three clear difficulty tiers: Mild, Medium, Spicy. "
            "Each tier signals to students where to start and where to stretch. "
            f"Use real-world {profile.get('examples_hint', 'Australian')} examples, "
            "clear language, and a clean layout. "
            "Every question must have a marks allocation."
        )

        response = await ollama.complete(
            model, prompt, system=system, timeout=300, think=False, context_window=2048
        )
        return response
