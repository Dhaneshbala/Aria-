"""Deterministic golden-set runner for ARIA's routing and visual policy.

This is deliberately model-free: it checks the parts that must never regress
before a live 4B/9B run is attempted (intent detection, diagram-vs-image
selection, and obvious search/browser detours). Live answer quality is a
separate, opt-in run because it depends on Ollama and the network.

Usage:
    cd backend
    ../.venv/bin/python evals/run_golden.py
    ../.venv/bin/python evals/run_golden.py --json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from services.orchestrator import _pick_visual_tool, detect_intents

CASES_PATH = Path(__file__).with_name("golden_cases.json")
VISUAL_INTENTS = {"diagram", "image_gen"}


def load_cases(path: Path = CASES_PATH) -> list[dict]:
    return json.loads(path.read_text())


def run_case(case: dict) -> list[str]:
    """Return a list of human-readable failures (empty means pass)."""
    prompt = case["prompt"]
    has_image = bool(case.get("has_image", False))
    has_doc = bool(case.get("has_doc", False))
    intents = detect_intents(prompt, has_image=has_image, has_doc=has_doc)
    picked = _pick_visual_tool(list(intents), prompt, has_image)
    failures: list[str] = []

    for expected in case.get("expect_intents", []):
        if expected not in intents:
            failures.append(f"missing intent {expected!r}; got {intents!r}")
    # Check forbidden intents after the visual policy runs: "draw a diagram"
    # intentionally detects both image_gen and diagram, then keeps only the
    # diagram path. The raw detector list is not the routing decision.
    for forbidden in case.get("forbid_intents", []):
        if forbidden in picked:
            failures.append(f"forbidden intent {forbidden!r}; picked {picked!r}")

    expected_visual = case.get("expect_visual")
    picked_visual = [i for i in picked if i in VISUAL_INTENTS]
    if expected_visual is None:
        if picked_visual:
            failures.append(f"expected no visual tool; got {picked_visual!r}")
    else:
        if expected_visual not in picked:
            failures.append(f"expected visual {expected_visual!r}; picked {picked!r}")
        others = [i for i in picked_visual if i != expected_visual]
        if others:
            failures.append(f"more than one visual tool: {picked_visual!r}")

    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--json", action="store_true", help="emit machine-readable results"
    )
    parser.add_argument("--case", help="run one case id")
    args = parser.parse_args(argv)

    cases = load_cases()
    if args.case:
        cases = [c for c in cases if c["id"] == args.case]
        if not cases:
            print(f"unknown case: {args.case}", file=sys.stderr)
            return 2

    results = []
    failed = 0
    for case in cases:
        failures = run_case(case)
        ok = not failures
        failed += 0 if ok else 1
        results.append(
            {
                "id": case["id"],
                "category": case.get("category", ""),
                "ok": ok,
                "failures": failures,
                "prompt": case["prompt"],
            }
        )
        if not args.json:
            mark = "PASS" if ok else "FAIL"
            print(f"{mark:4} {case['id']}: {case['prompt']}")
            for failure in failures:
                print(f"      {failure}")

    if args.json:
        print(json.dumps(results, indent=2))
    else:
        print(f"\n{len(cases) - failed}/{len(cases)} passed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
