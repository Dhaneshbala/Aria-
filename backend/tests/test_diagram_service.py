"""Diagram specs must be safe before they reach the renderer.

The heuristic path is instant and offline-safe; the LLM refinement path is
untrusted JSON. These tests pin the boundary: no malformed spec, broken edge,
duplicate ID, or missing chain edge should reach the frontend.
"""

import time

from services.diagram_service import (
    DiagramService,
    _fallback_spec,
    _icon_for,
    _looks_like_copied_example,
    _sanitize_spec,
    detect_visual_type,
    validate_spec,
)


def _ids(spec):
    return [n["id"] for n in spec["nodes"]]


def test_detect_visual_type_hints():
    assert detect_visual_type("Make a mind map of cells") == "mindmap"
    assert detect_visual_type("Show the water cycle") == "cycle"
    assert detect_visual_type("Put these events in a timeline") == "timeline"
    assert detect_visual_type("Compare plant and animal cells") == "comparison"
    assert detect_visual_type("Make a pie chart of energy use") == "pie"


def test_icon_hints_pick_the_earliest_meaning_in_a_sentence():
    assert _icon_for("Pressure builds in the magma chamber") == "💥"
    assert _icon_for("Gas bubbles expand as magma rises") == "💨"
    assert _icon_for("Ash and gas shoot into the sky") == "🌫️"


def test_fallback_spec_is_always_renderable():
    for prompt, vtype in [
        ("Draw a diagram of a plant cell", "flowchart"),
        ("Make a mind map of the water cycle", "mindmap"),
        ("Show the carbon cycle", "cycle"),
        ("Compare plant and animal cells", "comparison"),
        ("Make a pie chart of energy use", "pie"),
        ("Draw a Venn diagram", "venn"),
    ]:
        spec = _fallback_spec(prompt, vtype)
        assert spec["visual_type"] == vtype
        if spec.get("pending"):
            # Unknown topics wait for the LLM instead of showing invented
            # "What X is / How X works / Why X matters" cards.
            assert spec["nodes"] == []
            continue
        assert 3 <= len(spec["nodes"]) <= (31 if vtype == "mindmap" else 6)
        assert len(set(_ids(spec))) == len(_ids(spec))
        assert all(n["label"] for n in spec["nodes"])
        assert all(len(n["label"]) <= 48 and len(n["sub"]) <= 80 for n in spec["nodes"])


def test_nested_mindmap_center_branches_is_accepted():
    """The LoRA / model shape must not fall back to placeholders."""
    payload = {
        "center": "Water Cycle",
        "branches": [
            {
                "label": "Evaporation & Transpiration",
                "children": [
                    {"label": "Sun heats water", "children": []},
                    {"label": "Plants release vapour", "children": []},
                ],
            },
            {
                "label": "Condensation",
                "children": [
                    {"label": "Clouds form", "children": []},
                    {"label": "Water cools down", "children": []},
                ],
            },
            {
                "label": "Precipitation",
                "children": [
                    {"label": "Rain or snow falls", "children": []},
                    {"label": "Clouds release water", "children": []},
                ],
            },
            {
                "label": "Collection & Runoff",
                "children": [
                    {"label": "Water returns to Earth", "children": []},
                    {"label": "Flows into rivers/sea", "children": []},
                ],
            },
        ],
    }
    spec = validate_spec(payload, "Draw me a mind map of the water cycle", "mindmap")
    assert spec["visual_type"] == "mindmap"
    labels = [n["label"] for n in spec["nodes"]]
    assert "Water Cycle" in labels
    assert "Evaporation & Transpiration" in labels
    assert "Sun heats water" in labels
    roots = [n for n in spec["nodes"] if n.get("depth") == 0]
    branches = [n for n in spec["nodes"] if n.get("depth") == 1]
    assert len(roots) == 1 and roots[0]["label"] == "Water Cycle"
    assert len(branches) == 4
    assert any(e["from"] == roots[0]["id"] for e in spec["edges"])


def test_six_branch_mindmap_keeps_all_children():
    branches = []
    for bi in range(6):
        branches.append(
            {
                "label": f"Branch {bi + 1} idea",
                "children": [
                    {"label": f"Real detail {bi + 1}.{ci + 1}"} for ci in range(3)
                ],
            }
        )
    spec = validate_spec(
        {"center": "Photosynthesis", "branches": branches},
        "Make a mind map of photosynthesis",
        "mindmap",
    )
    assert len(spec["nodes"]) == 25
    assert len([n for n in spec["nodes"] if n.get("depth") == 1]) == 6
    assert len([n for n in spec["nodes"] if n.get("depth") == 2]) == 18
    assert len(spec["edges"]) == 24


def test_from_text_dedupes_heading_and_grounds_in_bullets():
    text = """## How volcanoes erupt
- Magma forms deep underground
- Pressure builds in the magma chamber
- Gas bubbles expand as magma rises
- The vent opens and lava erupts
- Ash and gas shoot into the sky
- The lava cools into new rock
"""
    result = DiagramService().from_text(text, "How do volcanoes erupt", "mindmap")
    spec = result["spec"]
    labels = [n["label"] for n in spec["nodes"]]
    assert spec["visual_type"] == "mindmap"
    assert labels[0] == "How Do Volcanoes Erupt"
    assert "How volcanoes erupt" not in labels
    assert "Magma forms deep underground" in labels
    assert len(labels) == 7


def test_from_text_builds_from_prose_without_bullets():
    text = (
        "Magma forms deep underground. Pressure builds in the magma chamber. "
        "Gas bubbles expand as the magma rises. The vent opens and lava erupts."
    )
    result = DiagramService().from_text(text, "How do volcanoes erupt", "mindmap")
    assert len(result["spec"]["nodes"]) >= 5
    assert not result["spec"].get("pending")


def test_water_example_is_rejected_for_unrelated_topic():
    copied = {
        "center": "Water Cycle",
        "branches": [
            {"label": "Evaporation & Transpiration", "children": []},
            {"label": "Condensation", "children": []},
            {"label": "Precipitation", "children": []},
            {"label": "Collection & Runoff", "children": []},
        ],
    }
    assert _looks_like_copied_example(copied, "How do volcanoes erupt?") is True
    assert _looks_like_copied_example(copied, "Draw the water cycle") is False


def test_mindmap_request_beats_topic_word_cycle():
    assert detect_visual_type("Draw me a mind map of the water cycle") == "mindmap"
    assert detect_visual_type("Show the water cycle") == "cycle"
    assert detect_visual_type("Make a flowchart of the water cycle") == "flowchart"


def test_flowchart_gets_chain_edges_and_cycle_closes():
    flow = validate_spec(
        {
            "visual_type": "flowchart",
            "title": "Photosynthesis",
            "nodes": [
                {"id": "a", "label": "Sun"},
                {"id": "b", "label": "Leaf"},
                {"id": "c", "label": "Sugar"},
            ],
            "edges": [],
        }
    )
    assert [(e["from"], e["to"]) for e in flow["edges"]] == [
        ("a", "b"),
        ("b", "c"),
    ]

    cycle = validate_spec(
        {
            "visual_type": "cycle",
            "title": "Water cycle",
            "nodes": [
                {"id": "a", "label": "Evaporation"},
                {"id": "b", "label": "Cloud"},
                {"id": "c", "label": "Rain"},
            ],
            "edges": [{"from": "a", "to": "b"}, {"from": "b", "to": "c"}],
        }
    )
    assert (cycle["edges"][-1]["from"], cycle["edges"][-1]["to"]) == ("c", "a")


def test_validate_spec_drops_bad_edges_and_duplicate_ids():
    spec = validate_spec(
        {
            "visual_type": "flowchart",
            "title": "Test",
            "nodes": [
                {"id": "n1", "label": "One"},
                {"id": "n1", "label": "Two"},
                {"id": "n3", "label": "Three"},
            ],
            "edges": [
                {"from": "n1", "to": "n3"},
                {"from": "n1", "to": "n1"},
                {"from": "n3", "to": "missing"},
                {"from": "n1", "to": "n3"},
            ],
        }
    )
    assert len(set(_ids(spec))) == 3
    assert spec["edges"] == [{"from": "n1", "to": "n3", "label": ""}]


def test_validate_spec_falls_back_when_structure_is_unusable():
    spec = validate_spec(
        {
            "visual_type": "flowchart",
            "title": "Broken",
            "nodes": [{"label": ""}],
            "edges": [],
        },
        prompt="Draw a diagram of a plant cell",
        fallback_type="flowchart",
    )
    assert spec["visual_type"] == "flowchart"
    assert len(spec["nodes"]) >= 3
    assert spec["edges"]


def test_sanitize_spec_rejects_tiny_llm_output_and_clamps_text():
    fallback = _sanitize_spec(
        {
            "visual_type": "mindmap",
            "title": "x" * 100,
            "nodes": [{"label": "Only one"}],
            "edges": [],
        },
        prompt="Make a mind map of cells",
        fallback_type="mindmap",
    )
    # Tiny LLM output is rejected; an unknown topic stays pending (honest
    # skeleton) rather than inventing placeholder content.
    assert fallback.get("pending") is True
    assert fallback["nodes"] == []
    assert len(fallback["title"]) <= 60

    clamped = _sanitize_spec(
        {
            "visual_type": "mindmap",
            "title": "Cells",
            "nodes": [
                {"label": "A" * 100, "sub": "B" * 200, "icon": "too-long"},
                {"label": "Second"},
                {"label": "Third"},
            ],
            "edges": [],
        },
        prompt="Make a mind map of cells",
        fallback_type="mindmap",
    )
    assert len(clamped["nodes"][0]["label"]) <= 48
    assert len(clamped["nodes"][0]["sub"]) <= 80
    assert len(clamped["nodes"][0]["icon"]) <= 4


async def test_instant_and_suggest_return_valid_specs():
    service = DiagramService()
    instant = await service.instant("Draw a diagram of a plant cell")
    assert instant["type"] == "napkin"
    assert instant["spec"]["nodes"]
    assert instant["spec"]["edges"]

    suggested = await service.suggest("Show the water cycle")
    assert len(suggested["options"]) == 3
    assert suggested["preview"]["nodes"]


async def test_generate_returns_usable_instant_spec_without_waiting(monkeypatch):
    service = DiagramService()
    refine_called = False

    async def slow_refine(*_args, **_kwargs):
        nonlocal refine_called
        refine_called = True
        return {"type": "napkin", "spec": {}}

    monkeypatch.setattr(service, "refine", slow_refine)
    started = time.monotonic()
    result = await service.generate("Show the water cycle", visual_type="cycle")
    elapsed = time.monotonic() - started

    assert not refine_called
    assert elapsed < 0.5
    assert result["spec"]["nodes"]
    assert result["spec"].get("pending") is not True
