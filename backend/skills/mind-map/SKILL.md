---
name: mind-map
description: >-
  Use when the student asks for a mind map, concept map, spider diagram,
  visual overview, or to map out connections between ideas for a topic.
---

Emit a JSON mind map the UI renders as an interactive diagram. Output ONLY the
JSON (no fences, no commentary):

{
  "center": "The central topic (2-4 words)",
  "branches": [
    {
      "label": "Branch 1 (max 3 words)",
      "children": [
        { "label": "Sub-point (max 4 words)", "children": [] },
        { "label": "Sub-point", "children": [] }
      ]
    }
  ]
}

Rules:
- 4–6 branches, each with 2–4 concrete sub-points.
- Sub-points are facts, causes, examples or formulas — not vague labels.
- Use the student's curriculum level: a Year 3 map is simple, Year 12 includes
  technical terms and formulas.
- If asked iteratively ("add more detail"), expand the relevant branch only.
