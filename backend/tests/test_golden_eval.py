"""Golden-set regression checks for routing and visual policy."""

from evals.run_golden import load_cases, run_case


def test_golden_set_is_large_and_well_formed():
    cases = load_cases()
    assert len(cases) >= 50
    ids = [case["id"] for case in cases]
    assert len(ids) == len(set(ids))
    categories = {case.get("category") for case in cases}
    assert {"maths", "diagram", "image", "flashcard", "quiz", "research"} <= categories


def test_golden_cases_route_correctly():
    failures = {}
    for case in load_cases():
        case_failures = run_case(case)
        if case_failures:
            failures[case["id"]] = case_failures
    assert failures == {}
