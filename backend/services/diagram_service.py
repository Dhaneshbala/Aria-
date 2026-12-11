"""Diagram service — Napkin AI-style visual generation for ARIA.

Napkin flow replicated locally (private, M4-friendly):
  text ──▶ detect visual type ──▶ heuristic spec (instant) ──▶ frontend renders SVG
                                       │
                                       └─▶ background LLM refinement (optional, caches result)

Speed: heuristic-first gives instant diagram. LLM refines labels/icons in background.
Quality: heuristic now extracts smarter nodes with sub-descriptions and context-aware icons.

Spec shape:
  {
    "visual_type": "flowchart|mindmap|cycle|timeline|steps|comparison|pyramid|venn|pie|bar",
    "title": "Water Cycle",
    "nodes": [{"id": "n1", "label": "Evaporation", "sub": "Sun heats water", "icon": "☀️"}],
    "edges": [{"from": "n1", "to": "n2", "label": ""}],
  }
Rules: 3-8 nodes, label ≤ 48 chars, sub ≤ 80 chars.
"""

import asyncio
import json
import logging
import re

logger = logging.getLogger(__name__)

VISUAL_TYPES = [
    "flowchart",
    "mindmap",
    "cycle",
    "timeline",
    "steps",
    "comparison",
    "pyramid",
    "venn",
    "pie",
    "bar",
]

# ── Auto-detect: prompt keywords → best visual type (Napkin's auto-pick) ──
_TYPE_HINTS = [
    (
        {"venn", "overlap", "both", "neither", "compare", "contrast", "vs", "versus"},
        "comparison",
    ),
    (
        {
            "timeline",
            "history",
            "chronolog",
            "evolution",
            "year",
            "century",
            "ww2",
            "war",
        },
        "timeline",
    ),
    ({"cycle", "water cycle", "carbon cycle", "circulat", "loop", "recycl"}, "cycle"),
    ({"process", "steps", "procedure", "how to", "method", "stage"}, "steps"),
    ({"flowchart", "flow", "decision", "if ", "workflow", "algorithm"}, "flowchart"),
    ({"pyramid", "hierarchy", "levels of", "maslow", "food chain"}, "pyramid"),
    ({"pie", "percent", "share", "proportion", "distribution"}, "pie"),
    ({"bar", "statistics", "stats", "compare numbers", "chart"}, "bar"),
    (
        {"mindmap", "mind map", "branches", "concept map", "overview", "about"},
        "mindmap",
    ),
]

_ICON_HINTS = [
    ({"sun", "solar", "evaporat"}, "☀️"),
    ({"cloud", "condens", "vapour", "vapor"}, "☁️"),
    ({"rain", "snow", "hail", "precipit"}, "🌧️"),
    ({"volcano", "volcanic", "magma", "lava", "erupt"}, "🌋"),
    ({"pressure", "force", "push"}, "💥"),
    ({"ash", "smoke", "dust"}, "🌫️"),
    ({"gas", "bubble"}, "💨"),
    ({"river", "sea", "ocean", "lake", "runoff"}, "🌊"),
    ({"water", "droplet", "groundwater"}, "💧"),
    ({"oxygen"}, "🫧"),
    ({"glucose", "sugar", "starch"}, "🍬"),
    ({"nucleus", "dna", "gene"}, "🧬"),
    ({"membrane", "cell wall"}, "🧱"),
    ({"plant", "photo", "leaf", "tree", "chlorophyll"}, "🌱"),
    ({"cell", "blood", "body", "heart"}, "🧬"),
    ({"war", "battle", "army", "history"}, "⚔️"),
    ({"space", "planet", "star"}, "🪐"),
    ({"money", "econom", "trade"}, "💰"),
    ({"code", "program", "comput"}, "💻"),
    ({"food", "eat", "nutri"}, "🍎"),
    ({"energy", "power", "electric"}, "⚡"),
    ({"earth", "climate", "carbon"}, "🌍"),
    ({"animal", "species"}, "🐾"),
    ({"math", "number", "fraction", "angle"}, "📐"),
    ({"music", "sound"}, "🎵"),
    ({"book", "essay", "writ"}, "📚"),
    ({"sport", "game"}, "⚽"),
    ({"heart", "love", "emotion"}, "❤️"),
    ({"brain", "think", "cognitive"}, "🧠"),
    ({"time", "clock", "schedule"}, "⏰"),
    ({"home", "house", "building"}, "🏠"),
    ({"car", "transport", "travel"}, "🚗"),
    ({"fire", "heat", "burn"}, "🔥"),
    ({"wind", "air", "breeze"}, "💨"),
    ({"mountain", "rock", "geology"}, "🏔️"),
    ({"ocean", "sea", "marine"}, "🌊"),
    ({"star", "night", "sky"}, "⭐"),
]

# ── Smart sub-descriptions for common topics ──
_SUB_HINTS = [
    ({"evaporat", "vapor"}, "Sun heats water, turning it to vapor"),
    ({"condens", "cloud"}, "Vapor cools and forms clouds"),
    ({"precipit", "rain", "snow"}, "Water falls as rain or snow"),
    ({"collect", "runoff", "river"}, "Water flows into rivers and lakes"),
    ({"absorb", "root", "uptake"}, "Plants absorb water through roots"),
    ({"transpir", "release"}, "Plants release water vapor through leaves"),
    ({"photosyn", "light"}, "Plants use sunlight to make food"),
    ({"respir", "breathe"}, "Living things breathe in oxygen"),
    ({"decompos", "break down"}, "Dead matter breaks down into soil"),
    ({"produc", "output"}, "What gets created or made"),
    ({"consum", "input", "use"}, "What gets used or eaten"),
    ({"energy", "power"}, "The force that makes things happen"),
    ({"transfer", "move"}, "Things moving from one place to another"),
    ({"store", "keep"}, "Where things are kept or saved"),
    ({"control", "regulate"}, "What manages or controls the process"),
    ({"feedback", "loop"}, "The output feeds back into the input"),
]


# Explicit format words win over topic words. "Draw a mind map of the water
# cycle" is a MIND MAP request — the old order saw "cycle" first and rendered
# a cycle, which is exactly the wrong visual.
_EXPLICIT_TYPE_PATTERNS = [
    (r"\b(mind\s*map|mindmap|concept\s*map|branches?\s+map)\b", "mindmap"),
    (r"\b(flow\s*chart|flowchart|workflow|process\s+flow)\b", "flowchart"),
    (r"\b(timeline|time\s*line|chronolog\w*)\b", "timeline"),
    (r"\b(venn\s*diagram|venn)\b", "venn"),
    (r"\b(pie\s*(chart|graph))\b", "pie"),
    (r"\b(bar\s*(chart|graph))\b", "bar"),
    (r"\b(pyramid|hierarchy|levels?\s+of)\b", "pyramid"),
    (
        r"\b(compare|comparison|contrast|versus|vs\.?|pros?\s*(and|&)\s*cons?)\b",
        "comparison",
    ),
    (r"\b(numbered\s+)?steps?\b", "steps"),
]


# ── Curated topic maps (instant quality without a model) ────────────────────
# These are only used for very common study topics. They are real content, not
# "What X is / How X works" filler — the renderer should never show invented
# placeholder nodes. Anything not covered here waits for the LLM pass.
_TOPIC_MAPS: dict[str, dict] = {
    "water-cycle": {
        "title": "The Water Cycle",
        "center": "Water Cycle",
        "branches": [
            {
                "label": "Evaporation & Transpiration",
                "icon": "☀️",
                "children": [
                    {"label": "Sun heats water", "icon": "☀️"},
                    {"label": "Plants release vapour", "icon": "🌱"},
                    {"label": "Liquid turns to gas", "icon": "💨"},
                ],
            },
            {
                "label": "Condensation",
                "icon": "☁️",
                "children": [
                    {"label": "Vapour cools down", "icon": "❄️"},
                    {"label": "Clouds form", "icon": "☁️"},
                    {"label": "Droplets join together", "icon": "💧"},
                ],
            },
            {
                "label": "Precipitation",
                "icon": "🌧️",
                "children": [
                    {"label": "Rain or snow falls", "icon": "🌧️"},
                    {"label": "Hail and sleet", "icon": "🌨️"},
                    {"label": "Clouds release water", "icon": "☁️"},
                ],
            },
            {
                "label": "Collection & Runoff",
                "icon": "🏞️",
                "children": [
                    {"label": "Water returns to Earth", "icon": "🌍"},
                    {"label": "Flows into rivers and sea", "icon": "🌊"},
                    {"label": "Soaks into groundwater", "icon": "💧"},
                ],
            },
        ],
    },
    "plant-cell": {
        "title": "Plant Cell",
        "center": "Plant Cell",
        "branches": [
            {
                "label": "Cell wall",
                "icon": "🧱",
                "children": [
                    {"label": "Rigid outer layer"},
                    {"label": "Supports the cell"},
                ],
            },
            {
                "label": "Cell membrane",
                "icon": "🛡️",
                "children": [
                    {"label": "Controls what enters"},
                    {"label": "Thin flexible layer"},
                ],
            },
            {
                "label": "Chloroplasts",
                "icon": "🌿",
                "children": [
                    {"label": "Carry out photosynthesis"},
                    {"label": "Contain chlorophyll"},
                ],
            },
            {
                "label": "Nucleus",
                "icon": "🧬",
                "children": [{"label": "Controls the cell"}, {"label": "Holds DNA"}],
            },
            {
                "label": "Vacuole",
                "icon": "💧",
                "children": [{"label": "Stores water"}, {"label": "Keeps cell firm"}],
            },
            {
                "label": "Cytoplasm",
                "icon": "🧪",
                "children": [
                    {"label": "Jelly-like fluid"},
                    {"label": "Chemical reactions"},
                ],
            },
        ],
    },
    "photosynthesis": {
        "title": "Photosynthesis",
        "center": "Photosynthesis",
        "branches": [
            {
                "label": "Sunlight",
                "icon": "☀️",
                "children": [
                    {"label": "Light energy"},
                    {"label": "Absorbed by chlorophyll"},
                ],
            },
            {
                "label": "Water",
                "icon": "💧",
                "children": [
                    {"label": "Taken up by roots"},
                    {"label": "Split into hydrogen and oxygen"},
                ],
            },
            {
                "label": "Carbon dioxide",
                "icon": "💨",
                "children": [
                    {"label": "Enters through stomata"},
                    {"label": "Comes from the air"},
                ],
            },
            {
                "label": "Glucose",
                "icon": "🍬",
                "children": [
                    {"label": "Food for the plant"},
                    {"label": "Stored as starch"},
                ],
            },
            {
                "label": "Oxygen",
                "icon": "🫧",
                "children": [
                    {"label": "Released into the air"},
                    {"label": "A by-product"},
                ],
            },
        ],
    },
    "solar-system": {
        "title": "The Solar System",
        "center": "Solar System",
        "branches": [
            {
                "label": "Sun",
                "icon": "☀️",
                "children": [
                    {"label": "The centre star"},
                    {"label": "Source of energy"},
                ],
            },
            {
                "label": "Inner planets",
                "icon": "🪐",
                "children": [
                    {"label": "Mercury, Venus, Earth, Mars"},
                    {"label": "Rocky worlds"},
                ],
            },
            {
                "label": "Outer planets",
                "icon": "🌌",
                "children": [
                    {"label": "Jupiter, Saturn, Uranus, Neptune"},
                    {"label": "Gas and ice giants"},
                ],
            },
            {
                "label": "Moons",
                "icon": "🌙",
                "children": [
                    {"label": "Orbit the planets"},
                    {"label": "Natural satellites"},
                ],
            },
            {
                "label": "Asteroids & comets",
                "icon": "☄️",
                "children": [{"label": "Rocky leftovers"}, {"label": "Icy travellers"}],
            },
        ],
    },
    "carbon-cycle": {
        "title": "The Carbon Cycle",
        "center": "Carbon Cycle",
        "branches": [
            {
                "label": "Photosynthesis",
                "icon": "🌿",
                "children": [
                    {"label": "Plants take in CO₂"},
                    {"label": "Make glucose"},
                ],
            },
            {
                "label": "Respiration",
                "icon": "🫁",
                "children": [
                    {"label": "Animals release CO₂"},
                    {"label": "Plants respire too"},
                ],
            },
            {
                "label": "Decomposition",
                "icon": "🍂",
                "children": [
                    {"label": "Dead matter breaks down"},
                    {"label": "Releases CO₂"},
                ],
            },
            {
                "label": "Combustion",
                "icon": "🔥",
                "children": [{"label": "Burning fuels"}, {"label": "Releases CO₂"}],
            },
            {
                "label": "Fossil fuels",
                "icon": "⛽",
                "children": [
                    {"label": "Coal, oil and gas"},
                    {"label": "Store carbon underground"},
                ],
            },
            {
                "label": "Oceans",
                "icon": "🌊",
                "children": [{"label": "Dissolve CO₂"}, {"label": "Store carbon"}],
            },
        ],
    },
    "ancient-egypt": {
        "title": "Ancient Egypt",
        "center": "Ancient Egypt",
        "branches": [
            {
                "label": "Geography",
                "icon": "🏜️",
                "children": [
                    {"label": "Nile River"},
                    {"label": "Deserts"},
                    {"label": "Fertile soil"},
                ],
            },
            {
                "label": "Pharaohs",
                "icon": "👑",
                "children": [
                    {"label": "King Tutankhamun"},
                    {"label": "Ramesses II"},
                    {"label": "God-kings"},
                ],
            },
            {
                "label": "Pyramids",
                "icon": "🔺",
                "children": [
                    {"label": "Giza"},
                    {"label": "Tombs for pharaohs"},
                    {"label": "Built by workers"},
                ],
            },
            {
                "label": "Writing",
                "icon": "📜",
                "children": [
                    {"label": "Hieroglyphics"},
                    {"label": "Papyrus"},
                    {"label": "Rosetta Stone"},
                ],
            },
            {
                "label": "Religion",
                "icon": "⚱️",
                "children": [
                    {"label": "Many gods"},
                    {"label": "Afterlife"},
                    {"label": "Mummification"},
                ],
            },
        ],
    },
    "states-of-matter": {
        "title": "States of Matter",
        "center": "States of Matter",
        "branches": [
            {
                "label": "Solid",
                "icon": "🧊",
                "children": [{"label": "Fixed shape"}, {"label": "Particles vibrate"}],
            },
            {
                "label": "Liquid",
                "icon": "💧",
                "children": [
                    {"label": "Takes the container's shape"},
                    {"label": "Particles slide"},
                ],
            },
            {
                "label": "Gas",
                "icon": "💨",
                "children": [
                    {"label": "Fills the space"},
                    {"label": "Particles move fast"},
                ],
            },
            {
                "label": "Melting & freezing",
                "icon": "🌡️",
                "children": [
                    {"label": "Solid ↔ liquid"},
                    {"label": "Heat added or removed"},
                ],
            },
            {
                "label": "Evaporation & condensation",
                "icon": "☁️",
                "children": [
                    {"label": "Liquid ↔ gas"},
                    {"label": "Heat added or removed"},
                ],
            },
        ],
    },
    "food-chain": {
        "title": "The Food Chain",
        "center": "Food Chain",
        "branches": [
            {"label": "Sun", "icon": "☀️", "children": [{"label": "Source of energy"}]},
            {
                "label": "Producers",
                "icon": "🌱",
                "children": [
                    {"label": "Plants make food"},
                    {"label": "Use photosynthesis"},
                ],
            },
            {
                "label": "Primary consumers",
                "icon": "🐰",
                "children": [{"label": "Herbivores"}, {"label": "Eat plants"}],
            },
            {
                "label": "Secondary consumers",
                "icon": "🦊",
                "children": [{"label": "Carnivores"}, {"label": "Eat herbivores"}],
            },
            {
                "label": "Decomposers",
                "icon": "🍄",
                "children": [
                    {"label": "Break down dead matter"},
                    {"label": "Return nutrients"},
                ],
            },
            {
                "label": "Energy loss",
                "icon": "⚡",
                "children": [
                    {"label": "About 90% lost each level"},
                    {"label": "Less energy higher up"},
                ],
            },
        ],
    },
    "rock-cycle": {
        "title": "The Rock Cycle",
        "center": "Rock Cycle",
        "branches": [
            {
                "label": "Magma",
                "icon": "🌋",
                "children": [{"label": "Molten rock"}, {"label": "Underground"}],
            },
            {
                "label": "Igneous rock",
                "icon": "🪨",
                "children": [{"label": "Cools magma"}, {"label": "Crystals form"}],
            },
            {
                "label": "Weathering & erosion",
                "icon": "🌬️",
                "children": [
                    {"label": "Breaks rock apart"},
                    {"label": "Moves sediment"},
                ],
            },
            {
                "label": "Sedimentary rock",
                "icon": "🧱",
                "children": [
                    {"label": "Layers compress"},
                    {"label": "Can contain fossils"},
                ],
            },
            {
                "label": "Metamorphic rock",
                "icon": "💎",
                "children": [
                    {"label": "Heat and pressure"},
                    {"label": "Changes texture"},
                ],
            },
            {
                "label": "Melting",
                "icon": "🔥",
                "children": [{"label": "Returns to magma"}],
            },
        ],
    },
    "digestive-system": {
        "title": "The Digestive System",
        "center": "Digestive System",
        "branches": [
            {
                "label": "Mouth",
                "icon": "👄",
                "children": [
                    {"label": "Chews food"},
                    {"label": "Saliva starts digestion"},
                ],
            },
            {
                "label": "Oesophagus",
                "icon": "🔻",
                "children": [
                    {"label": "Tube to the stomach"},
                    {"label": "Peristalsis"},
                ],
            },
            {
                "label": "Stomach",
                "icon": "🫃",
                "children": [{"label": "Acid and enzymes"}, {"label": "Churns food"}],
            },
            {
                "label": "Small intestine",
                "icon": "🌀",
                "children": [
                    {"label": "Nutrients absorbed"},
                    {"label": "Villi increase surface area"},
                ],
            },
            {
                "label": "Large intestine",
                "icon": "💧",
                "children": [{"label": "Water absorbed"}, {"label": "Forms waste"}],
            },
        ],
    },
    "circulatory-system": {
        "title": "The Circulatory System",
        "center": "Circulatory System",
        "branches": [
            {
                "label": "Heart",
                "icon": "🫀",
                "children": [{"label": "Pumps blood"}, {"label": "Four chambers"}],
            },
            {
                "label": "Arteries",
                "icon": "🔴",
                "children": [{"label": "Carry blood away"}, {"label": "Thick walls"}],
            },
            {
                "label": "Capillaries",
                "icon": "🕸️",
                "children": [{"label": "Exchange gases"}, {"label": "Tiny vessels"}],
            },
            {
                "label": "Veins",
                "icon": "🔵",
                "children": [{"label": "Carry blood back"}, {"label": "Have valves"}],
            },
            {
                "label": "Blood",
                "icon": "🩸",
                "children": [
                    {"label": "Red cells carry oxygen"},
                    {"label": "Plasma carries nutrients"},
                ],
            },
        ],
    },
}

_TOPIC_ALIASES = [
    (("water cycle", "hydrologic cycle"), "water-cycle"),
    (("plant cell",), "plant-cell"),
    (("photosynthesis",), "photosynthesis"),
    (("solar system", "planets"), "solar-system"),
    (("carbon cycle",), "carbon-cycle"),
    (("ancient egypt", "egyptians"), "ancient-egypt"),
    (("states of matter", "solid liquid gas"), "states-of-matter"),
    (("food chain", "food web"), "food-chain"),
    (("rock cycle",), "rock-cycle"),
    (("digestive system", "digestion"), "digestive-system"),
    (("circulatory system", "circulation"), "circulatory-system"),
]


def _topic_map_for(prompt: str) -> dict | None:
    p = (prompt or "").lower()
    for aliases, map_id in _TOPIC_ALIASES:
        if any(a in p for a in aliases):
            return _TOPIC_MAPS.get(map_id)
    return None


def _clean_topic(prompt: str) -> str:
    """Best-effort short topic/title from a natural-language ask."""
    text = (prompt or "").strip().split("\n")[0]
    text = re.sub(
        r"^(?:please\s+)?(?:draw|make|create|generate|build|show|give|sketch)\b"
        r"[^a-zA-Z]*(?:me\s+)?(?:an?\s+)?"
        r"(?:diagram|visual|chart|sketch|mind\s*map|mindmap|flow|graph|figure|illustration|picture)?"
        r"\s*(?:of|about|for|showing|on|that shows)?\s*",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"^(?:an?\s+)?(?:diagram|visual|chart|sketch|mind\s*map|mindmap|flowchart|flow|graph|map|figure)"
        r"\s+(?:of|about|for|showing|on)\s+",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"\s+for\s+(?:my|our|the|this|us)?\s*(?:\w+\s+)?"
        r"(homework|project|class|classes|school|exam|tests?|quiz|assignment|teacher|science)\b.*$",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = text.rstrip(" .!?:;,")
    return _short(text.title() if text else "Overview", 60)


def _tree_node(
    label: str,
    *,
    sub: str = "",
    icon: str = "",
    depth: int = 0,
    parent: str | None = None,
    branch: int = -1,
) -> dict:
    return {
        "label": _short(label, 64),
        "sub": _short(sub, 80),
        "icon": icon or _icon_for(label),
        "depth": depth,
        "parent": parent,
        "branch": branch,
        "role": "root" if depth == 0 else ("branch" if depth == 1 else "leaf"),
    }


def _tree_map_to_spec(topic_map: dict, prompt: str, vtype: str) -> dict:
    """Turn a {center, branches:[{label,children}]} map into a flat spec.

    Mind maps keep the hierarchy (depth/parent/branch) so the renderer can draw
    a real radial tree. Cycle/flow/steps use the main branches as stages and
    fold each branch's children into its detail line.
    """
    center = _short(
        str(topic_map.get("center") or topic_map.get("title") or "Topic"), 64
    )
    title = _short(str(topic_map.get("title") or center), 60)
    branches = topic_map.get("branches") or []
    if not isinstance(branches, list):
        branches = []
    branches = [b for b in branches if isinstance(b, dict) and _label_of(b)][:6]

    if vtype == "mindmap":
        nodes: list[dict] = []
        edges: list[dict] = []
        root = _tree_node(center, icon=_icon_for(center, prompt), depth=0, branch=-1)
        root["id"] = "n1"
        nodes.append(root)
        for bi, br in enumerate(branches):
            bid = f"n{len(nodes) + 1}"
            branch_node = _tree_node(
                _label_of(br),
                icon=str(br.get("icon", ""))[:4] or _icon_for(_label_of(br), prompt),
                depth=1,
                parent="n1",
                branch=bi,
            )
            branch_node["id"] = bid
            nodes.append(branch_node)
            edges.append({"from": "n1", "to": bid, "label": ""})
            children = br.get("children") or []
            if not isinstance(children, list):
                children = []
            for child in children[:3]:
                clabel = _label_of(child)
                if not clabel:
                    continue
                cid = f"n{len(nodes) + 1}"
                child_node = _tree_node(
                    clabel,
                    icon=(
                        str(child.get("icon", ""))[:4]
                        if isinstance(child, dict)
                        else ""
                    )
                    or _icon_for(clabel, prompt),
                    depth=2,
                    parent=bid,
                    branch=bi,
                )
                child_node["id"] = cid
                nodes.append(child_node)
                edges.append({"from": bid, "to": cid, "label": ""})
        if len(nodes) < 3:
            return {
                "visual_type": vtype,
                "title": title,
                "nodes": [],
                "edges": [],
                "pending": True,
                "center": center,
            }
        return {
            "visual_type": "mindmap",
            "title": title,
            "center": center,
            "nodes": nodes[:31],
            "edges": edges[:30],
            "quality": "curated",
        }

    # Non-mind-map types: one node per main branch.
    nodes = []
    for i, br in enumerate(branches):
        label = _label_of(br)
        children = br.get("children") or []
        sub = ""
        if isinstance(children, list) and children:
            sub = " · ".join(_label_of(c) for c in children if _label_of(c))
        nodes.append(
            {
                "id": f"n{i + 1}",
                "label": _short(label, 48),
                "sub": _short(sub, 80),
                "icon": str(br.get("icon", ""))[:4] or _icon_for(label, prompt),
            }
        )
    if vtype in ("cycle", "flowchart", "steps", "timeline", "pyramid"):
        # These types are ordered; keep every branch as a stage.
        pass
    if len(nodes) < 3:
        return {
            "visual_type": vtype,
            "title": title,
            "nodes": [],
            "edges": [],
            "pending": True,
            "center": center,
        }
    return {
        "visual_type": vtype,
        "title": title,
        "center": center,
        "nodes": nodes,
        "edges": _chain_edges(nodes, vtype),
        "quality": "curated",
    }


def _label_of(item) -> str:
    if isinstance(item, str):
        return item.strip()
    if isinstance(item, dict):
        for key in ("label", "name", "text", "title", "topic", "idea"):
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def _extract_nested_spec(data: dict) -> dict | None:
    """Find a nested mind-map shape anywhere the model put it.

    Accepts the ARIA LoRA shape {center, branches:[{label, children}]}, a root
    node shape, and a nested {mindmap: {...}} wrapper. Returns None when the
    payload is a normal flat nodes/edges spec.
    """
    if not isinstance(data, dict):
        return None
    for key in ("mindmap", "mind_map", "tree"):
        inner = data.get(key)
        if isinstance(inner, dict):
            data = {**data, **inner}
            break
    root = data.get("root")
    center = data.get("center") or data.get("topic") or data.get("root_label")
    branches = data.get("branches")
    if isinstance(root, dict) and not branches:
        center = center or _label_of(root)
        branches = root.get("children") or root.get("branches")
    if not branches and isinstance(data.get("nodes"), list):
        nodes = data["nodes"]
        if nodes and all(
            isinstance(n, dict) and isinstance(n.get("children"), list) for n in nodes
        ):
            center = center or _label_of(nodes[0])
            # If the first node is clearly the root, its children are the
            # branches; otherwise treat the list itself as the branches.
            root_children = (
                nodes[0].get("children") if isinstance(nodes[0], dict) else None
            )
            branches = root_children if root_children else nodes
    if not branches:
        return None
    if isinstance(branches, dict):
        branches = [branches]
    if not isinstance(branches, list):
        return None
    return {"center": center or "Topic", "branches": branches}


def _placeholderish(label: str, title: str = "") -> bool:
    text = (label or "").strip().lower()
    if not text:
        return True
    if re.match(r"^(what|how|why)\b.+\b(is|works|matters|means)$", text):
        return True
    if re.match(r"^(branch|subtopic|key point|idea|node|point)\s*\d+$", text):
        return True
    return text in {"new idea", "topic", "overview", "main idea", "example"}


def _icon_for(label: str, prompt: str = "") -> str:
    # Match the label first. Matching against the whole prompt made every
    # node in "the water cycle" a 💧, which erased the semantic icons.
    #
    # Pick the hint that appears earliest in the text, not the first hint in
    # the table. "Pressure builds in the magma chamber" should be 💥, not the
    # generic volcano icon that happens to be listed first.
    for text in ((label or "").lower(), (prompt or "").lower()):
        best_icon = ""
        best_pos = len(text) + 1
        for keywords, icon in _ICON_HINTS:
            for keyword in keywords:
                pos = text.find(keyword)
                if pos != -1 and pos < best_pos:
                    best_pos = pos
                    best_icon = icon
        if best_icon:
            return best_icon
    return "📌"


def _sub_for(label: str) -> str:
    text = label.lower()
    for keywords, sub in _SUB_HINTS:
        if any(k in text for k in keywords):
            return sub
    return ""


def suggest_visuals(prompt: str) -> list[dict]:
    primary = detect_visual_type(prompt)
    alternates = {
        "flowchart": ["steps", "mindmap"],
        "steps": ["flowchart", "timeline"],
        "timeline": ["steps", "mindmap"],
        "cycle": ["flowchart", "steps"],
        "mindmap": ["flowchart", "comparison"],
        "comparison": ["venn", "mindmap"],
        "pyramid": ["steps", "mindmap"],
        "venn": ["comparison", "mindmap"],
        "pie": ["bar", "comparison"],
        "bar": ["pie", "comparison"],
    }
    picks = [primary] + alternates.get(primary, ["mindmap", "steps"])
    labels = {
        "flowchart": "Flow — shows order & decisions",
        "mindmap": "Mind map — big picture branches",
        "cycle": "Cycle — loops back to the start",
        "timeline": "Timeline — events in time order",
        "steps": "Steps — numbered sequence",
        "comparison": "Compare — side by side",
        "pyramid": "Pyramid — hierarchy levels",
        "venn": "Venn — overlaps & shared traits",
        "pie": "Pie — shares of a whole",
        "bar": "Bars — compare sizes",
    }
    return [
        {"type": t, "label": labels.get(t, t), "recommended": i == 0}
        for i, t in enumerate(picks[:3])
    ]


def detect_visual_type(prompt: str) -> str:
    p = (prompt or "").lower()
    # 1) The student explicitly asked for a format — honour it.
    for pattern, vtype in _EXPLICIT_TYPE_PATTERNS:
        if re.search(pattern, p):
            # "water cycle steps" is still a cycle; only let "steps" win when
            # it is the only format cue and no cycle keyword is present.
            if vtype == "steps" and re.search(r"\bcycle\b", p):
                continue
            return vtype
    # 2) Otherwise infer from the topic words.
    for keywords, vtype in _TYPE_HINTS:
        if any(k in p for k in keywords):
            return vtype
    if re.search(r"\b(1[.)]|first|then|next|finally)\b", p):
        return "steps"
    return "flowchart"


def _fallback_spec(prompt: str, visual_type: str | None = None) -> dict:
    """Instant, offline-safe spec — never invents placeholder content.

    1. A curated map for common school topics (water cycle, plant cell, …).
    2. Real bullets/sentences the student supplied.
    3. Otherwise a `pending` spec: the orchestrator waits for the LLM pass
       instead of rendering "What X is / How X works" junk.
    """
    vtype = visual_type or detect_visual_type(prompt)
    if vtype not in VISUAL_TYPES:
        vtype = "flowchart"
    title = _clean_topic(prompt)
    topic_map = _topic_map_for(prompt)
    if topic_map:
        return _tree_map_to_spec(topic_map, prompt, vtype)

    # Try bullets / numbered lines first, then sentences, then phrases.
    lines = [
        l.strip(" •-*0123456789.)\t ")  # noqa: B005 — set-style strip is intended
        for l in re.split(r"[\n;]", prompt)
        if l.strip()
    ]
    items: list[str] = []
    for ln in lines:
        parts = re.split(r"\s*[•·]\s*|\s{2,}", ln)
        items.extend(p.strip() for p in parts if p.strip())
    if len(items) < 3:
        items = [
            s.strip() for s in re.split(r"(?<=[.!?])\s+", prompt) if len(s.strip()) > 8
        ]
    if len(items) < 3:
        items = [p.strip() for p in re.split(r",\s*", prompt) if len(p.strip()) > 3]
    # A leading "make a chart:" intro is a command, not a step.
    if items:
        first = re.sub(
            r"^(?:please\s+)?(?:draw|make|create|generate|build|show|give)\b[^:]*?:\s*",
            "",
            items[0],
            flags=re.IGNORECASE,
        ).strip()
        if first:
            items[0] = first
    # A lone item equal to the raw ask is a command, not content.
    if len(items) == 1 and items[0].strip().lower() == prompt.strip().lower():
        items = []
    items = [_short(i, 64) for i in items if i and not _placeholderish(i, title)][:6]
    if len(items) < 3:
        return {
            "visual_type": vtype,
            "title": title,
            "center": title,
            "nodes": [],
            "edges": [],
            "pending": True,
            "quality": "pending",
        }

    nodes = [
        {
            "id": f"n{i + 1}",
            "label": _short(label, 48),
            "sub": _sub_for(label) or "",
            "icon": _icon_for(label, prompt),
        }
        for i, label in enumerate(items[:6])
    ]
    edges = _chain_edges(nodes, vtype)
    return {
        "visual_type": vtype,
        "title": title,
        "nodes": nodes,
        "edges": edges,
        "quality": "draft",
    }


def _short(text: str, n: int) -> str:
    text = re.sub(r"\s+", " ", (text or "").strip())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _chain_edges(nodes: list[dict], vtype: str) -> list[dict]:
    ids = [nd["id"] for nd in nodes]
    if vtype == "cycle":
        return [
            {"from": ids[i], "to": ids[(i + 1) % len(ids)], "label": ""}
            for i in range(len(ids))
        ]
    if vtype in ("comparison", "venn", "pie", "bar", "pyramid", "mindmap", "timeline"):
        return []
    return [
        {"from": ids[i], "to": ids[i + 1], "label": ""} for i in range(len(ids) - 1)
    ]


def validate_spec(
    data: dict, prompt: str = "", fallback_type: str | None = None
) -> dict:
    """Normalize and validate a diagram spec before it reaches the UI.

    The heuristic builder is already safe; this is the boundary for LLM JSON
    and API callers. It repairs the safe things (IDs, chain edges, cycle
    closure, limits) and falls back to the heuristic spec when the structure
    is unusable. It never raises on malformed input.
    """
    if not isinstance(data, dict):
        return _fallback_spec(prompt or "Overview", fallback_type)

    vtype = str(data.get("visual_type") or fallback_type or "").lower().strip()
    if vtype not in VISUAL_TYPES:
        vtype = detect_visual_type(prompt) if not fallback_type else fallback_type
    if vtype not in VISUAL_TYPES:
        vtype = "flowchart"

    # Nested mind-map output is first-class. The ARIA LoRA and several models
    # return {center, branches:[{label,children}]} — accept it instead of
    # silently falling back to placeholder cards.
    nested = _extract_nested_spec(data)
    if nested:
        if vtype not in VISUAL_TYPES:
            vtype = "mindmap"
        tree_spec = _tree_map_to_spec(nested, prompt, vtype)
        if tree_spec.get("nodes"):
            return tree_spec
        return tree_spec  # pending spec — orchestrator decides what to show

    title = (
        _short(str(data.get("title") or data.get("center") or prompt or "Overview"), 60)
        or "Overview"
    )
    raw_nodes = data.get("nodes") or []
    nodes: list[dict] = []
    id_map: dict[str, str] = {}
    seen_ids: set[str] = set()
    seen_labels: set[str] = set()

    limit = 31 if vtype == "mindmap" else 8
    for nd in raw_nodes[:limit]:
        if isinstance(nd, str):
            nd = {"label": nd}
        if not isinstance(nd, dict):
            continue
        label = _short(_label_of(nd), 48)
        if not label or _placeholderish(label, title):
            continue
        label_key = label.lower()
        if label_key in seen_labels:
            continue
        seen_labels.add(label_key)
        old_id = str(nd.get("id", "")).strip()
        new_id = old_id if old_id and old_id not in seen_ids else f"n{len(nodes) + 1}"
        while new_id in seen_ids:
            new_id = f"n{len(nodes) + 1}"
        if old_id:
            id_map.setdefault(old_id, new_id)
        seen_ids.add(new_id)
        parent = str(nd.get("parent", "")).strip()
        nodes.append(
            {
                "id": new_id,
                "label": label,
                "sub": _short(
                    str(
                        nd.get("sub") or nd.get("description") or nd.get("detail") or ""
                    ),
                    80,
                ),
                "icon": str(nd.get("icon", ""))[:4] or _icon_for(label, prompt),
                **({"parent": id_map.get(parent, parent)} if parent else {}),
                **(
                    {"depth": int(nd.get("depth", 1))}
                    if nd.get("depth") is not None
                    else {}
                ),
                **(
                    {"branch": int(nd.get("branch", -1))}
                    if nd.get("branch") is not None
                    else {}
                ),
            }
        )

    if vtype == "venn":
        nodes = nodes[:3]
    if len(nodes) < 3:
        return _fallback_spec(prompt or title, vtype)

    ids = {nd["id"] for nd in nodes}
    edges: list[dict] = []
    seen_edges: set[tuple[str, str]] = set()
    for e in (data.get("edges") or [])[:24]:
        if not isinstance(e, dict):
            continue
        src = id_map.get(str(e.get("from", "")), str(e.get("from", "")))
        dst = id_map.get(str(e.get("to", "")), str(e.get("to", "")))
        if src not in ids or dst not in ids or src == dst:
            continue
        key = (src, dst)
        if key in seen_edges:
            continue
        seen_edges.add(key)
        edges.append(
            {"from": src, "to": dst, "label": _short(str(e.get("label", "")), 24)}
        )
        if len(edges) >= (30 if vtype == "mindmap" else 10):
            break

    if vtype in ("flowchart", "steps", "cycle") and not edges:
        edges = _chain_edges(nodes, vtype)
    if vtype == "cycle" and edges:
        last, first = edges[-1]["to"], edges[0]["from"]
        if last != first and (last, first) not in seen_edges:
            edges.append({"from": last, "to": first, "label": ""})

    result = {
        "visual_type": vtype,
        "title": title,
        "nodes": nodes,
        "edges": edges[: 30 if vtype == "mindmap" else 18],
    }
    if data.get("quality"):
        result["quality"] = str(data["quality"])[:16]
    if data.get("center"):
        result["center"] = _short(str(data["center"]), 64)
    return result


def _sanitize_spec(data: dict, prompt: str, fallback_type: str) -> dict:
    """Clamp untrusted LLM output to the safe spec shape.

    Delegates to validate_spec so nested mind maps, flat nodes/edges and every
    repair rule share one implementation (no drift between paths).
    """
    return validate_spec(data, prompt, fallback_type)


_SPEC_SYSTEM = (
    "You turn study text into an accurate, editable visual diagram spec. "
    "Reply with ONLY valid JSON — no markdown fences, no commentary.\n"
    "NEVER use placeholder text such as 'What X is', 'How X works', 'Why X matters', "
    "'Branch 1', 'Subtopic 1' or 'Key point 2'. Every label must be a real fact, "
    "stage or example from the topic. If you do not know enough, keep the labels broad "
    "but factual rather than inventing generic cards.\n"
    "\n"
    "MIND MAP — return this nested shape (preferred for mind maps):\n"
    '{"center":"Water Cycle","title":"The Water Cycle","branches":['
    '{"label":"Evaporation & Transpiration","icon":"☀️","children":['
    '{"label":"Sun heats water","icon":"☀️"},'
    '{"label":"Plants release vapour","icon":"🌱"}]},'
    '{"label":"Condensation","icon":"☁️","children":['
    '{"label":"Vapour cools down","icon":"❄️"},'
    '{"label":"Clouds form","icon":"☁️"}]},'
    '{"label":"Precipitation","icon":"🌧️","children":['
    '{"label":"Rain or snow falls","icon":"🌧️"},'
    '{"label":"Clouds release water","icon":"☁️"}]},'
    '{"label":"Collection & Runoff","icon":"🏞️","children":['
    '{"label":"Water returns to Earth","icon":"🌍"},'
    '{"label":"Flows into rivers and sea","icon":"🌊"}]}]}\n'
    "\n"
    "FLOW / CYCLE / STEPS / TIMELINE / COMPARISON / PIE / BAR — return this shape:\n"
    '{"visual_type":"cycle","title":"The Water Cycle","nodes":['
    '{"id":"n1","label":"Evaporation","sub":"Sun heats water into vapour","icon":"☀️"},'
    '{"id":"n2","label":"Condensation","sub":"Vapour cools into clouds","icon":"☁️"},'
    '{"id":"n3","label":"Precipitation","sub":"Rain, hail or snow falls","icon":"🌧️"},'
    '{"id":"n4","label":"Runoff","sub":"Water flows back to rivers","icon":"🏞️"}],'
    '"edges":[{"from":"n1","to":"n2","label":""},{"from":"n2","to":"n3","label":""},'
    '{"from":"n3","to":"n4","label":""},{"from":"n4","to":"n1","label":""}]}\n'
    "\n"
    "Rules: mind map = 4-6 branches, each with 2-3 children; labels max 6 words. "
    "Other types = 3-7 nodes with short labels and one-line sub-details. "
    "flowchart/steps/cycle need chain edges (cycle returns to n1). "
    "Add one emoji icon per node. Use real numbers for pie/bar when known "
    "(e.g. 'Oceans 71%'). Aim at a 13-year-old student: clear, concrete, no fluff."
)


class DiagramService:
    """Napkin-style diagrams via the main local model (no LoRA, no GPU cost).

    Speed strategy: heuristic-first (instant), LLM refines in background (optional).
    """

    async def generate(
        self,
        prompt: str,
        visual_type: str | None = None,
        model: str | None = None,
        max_tokens: int = 500,
    ) -> dict:
        """Return a usable visual immediately when the source is real text.

        The old implementation always waited for a second LLM pass (up to 20s)
        before returning the visual. That made the inline Visualize button feel
        broken. The instant/grounded spec wins now; an LLM pass is only a
        short, bounded last resort for genuinely empty inputs.
        """
        prompt = (prompt or "").strip()[:1200]
        if not prompt:
            return {"error": "Prompt cannot be empty"}
        base = await self.instant(prompt, visual_type)
        hint = (visual_type or "").lower().strip() or detect_visual_type(prompt)
        if not base.get("spec"):
            return base
        instant_spec = base["spec"]
        if _spec_is_usable(instant_spec):
            return base
        # The prompt is often the finished answer (Visualize sends the reply).
        # Ground the visual in its headings/bullets/sentences first — instant
        # and grounded is better than a 20-second placeholder.
        grounded = self.from_text(prompt, prompt, visual_type or hint)
        if _spec_is_usable(grounded.get("spec") or {}):
            return grounded
        # Last resort: one short attempt. Never let a slow local model hold
        # the Visualize panel open.
        refined = await self.refine(
            prompt, hint, model=model, max_tokens=max_tokens, timeout=6.0
        )
        if refined and _spec_is_usable(refined["spec"]):
            return refined
        return base

    async def instant(self, prompt: str, visual_type: str | None = None) -> dict:
        """Heuristic-only spec — returns in milliseconds, renders immediately.

        If the topic is not covered by a curated map and the prompt has no
        extractable structure, the spec is marked ``pending`` instead of
        inventing placeholder nodes. The orchestrator then waits for refine().
        """
        prompt = (prompt or "").strip()[:1200]
        if not prompt:
            return {"error": "Prompt cannot be empty"}
        want = (visual_type or "").lower().strip() or None
        if want and want not in VISUAL_TYPES:
            want = None
        hint = want or detect_visual_type(prompt)
        spec = validate_spec(_fallback_spec(prompt, hint), prompt, hint)
        return {"type": "napkin", "prompt": prompt, "spec": spec}

    async def refine(
        self,
        prompt: str,
        hint: str | None = None,
        model: str | None = None,
        max_tokens: int = 500,
        timeout: float = 20.0,
    ) -> dict | None:
        """LLM refinement pass over the spec. Returns None on any failure —
        callers keep the instant spec (never degrade the UX)."""
        prompt = (prompt or "").strip()[:1200]
        if not prompt:
            return None
        want = (hint or "").lower().strip() or None
        if want and want not in VISUAL_TYPES:
            want = None
        hint = want or detect_visual_type(prompt)
        try:
            from models.database import MODELS, get_config
            from services.ollama_service import OllamaService

            cfg = {}
            try:
                cfg = get_config()
            except Exception:
                pass
            mdl = (
                model
                or cfg.get("model")
                or cfg.get("reasoning_model")
                or MODELS["main"]
            )
            if hint == "mindmap":
                full_prompt = (
                    f"Create a mind map for this Year 7-8 study topic:\n{prompt}\n\n"
                    "Return the nested JSON shape with center + 4-6 branches, and "
                    "2-3 children per branch. Every label must be a real fact, "
                    "example or stage. Do not use 'What X is', 'Branch 1' or any "
                    "placeholder. Return ONLY the JSON object."
                )
                token_limit = max(500, min(max_tokens, 900))
            else:
                full_prompt = (
                    f"Visual type: {hint}\n"
                    f"Topic/text to visualise (Year 7-8 student):\n{prompt}\n"
                    "Every label must be a real fact; no placeholders. "
                    "Return ONLY the JSON spec."
                )
                token_limit = max(300, min(max_tokens, 500))
            ollama = OllamaService()
            raw = await asyncio.wait_for(
                ollama.complete(
                    mdl,
                    full_prompt,
                    system=_SPEC_SYSTEM,
                    max_tokens=token_limit,
                    think=False,
                    json_mode=True,
                    context_window=4096,
                ),
                timeout=timeout,
            )
            data = _extract_json_object(raw)
            if not data:
                logger.info("Diagram refinement returned no JSON object")
                return None
            if _looks_like_copied_example(data, prompt):
                logger.info(
                    "Diagram refinement copied the water-cycle example — rejected"
                )
                return None
            # Respect the model's own visual_type when it is valid; otherwise
            # keep the detected/requested type (e.g. nested mind map with no
            # visual_type field).
            model_type = str(data.get("visual_type") or "").lower().strip()
            if model_type in VISUAL_TYPES and hint not in ("mindmap",):
                hint = model_type
            if hint == "mindmap":
                # An explicit "mind map" request must not silently become a
                # cycle/flow because the model added a visual_type field.
                data["visual_type"] = "mindmap"
            refined_spec = _sanitize_spec(data, prompt, hint)
            if _spec_is_usable(refined_spec):
                return {"type": "napkin", "prompt": prompt, "spec": refined_spec}
            return None
        except (TimeoutError, Exception) as e:
            logger.info("Diagram LLM refinement skipped (%s) — instant stays", e)
            return None

    def from_text(
        self, text: str, prompt: str = "", visual_type: str | None = None
    ) -> dict:
        """Build a final diagram from the model's answer when refine() failed.

        Handles a raw {center, branches} JSON answer first, then extracts
        headings/bullets so the visual is grounded in the actual response.
        """
        prompt = (prompt or "").strip()[:1200]
        hint = (visual_type or "").lower().strip() or detect_visual_type(prompt)
        if hint not in VISUAL_TYPES:
            hint = "mindmap" if _topic_map_for(prompt) else "flowchart"

        data = _extract_json_object(text)
        if data and not _looks_like_copied_example(data, prompt):
            model_type = str(data.get("visual_type") or "").lower().strip()
            use_type = (
                "mindmap"
                if hint == "mindmap"
                else (model_type if model_type in VISUAL_TYPES else hint)
            )
            spec = validate_spec(data, prompt, use_type)
            if _spec_is_usable(spec):
                return {
                    "type": "napkin",
                    "prompt": prompt,
                    "spec": {**spec, "quality": "from_text"},
                }

        items = _items_from_answer(text)
        if len(items) < 3:
            items = _sentences_from_answer(text)
        title = _clean_topic(prompt) if prompt else "Overview"
        items = [item for item in items if not _same_topic(item, title)][:6]
        if len(items) >= 3:
            if hint == "mindmap":
                topic_map = {
                    "title": title,
                    "center": title,
                    "branches": [
                        {"label": item, "icon": _icon_for(item, prompt)}
                        for item in items[:6]
                    ],
                }
                spec = _tree_map_to_spec(topic_map, prompt, hint)
            else:
                nodes = [
                    {
                        "id": f"n{i + 1}",
                        "label": _short(item, 48),
                        "sub": "",
                        "icon": _icon_for(item, prompt),
                    }
                    for i, item in enumerate(items[:6])
                ]
                spec = {
                    "visual_type": hint,
                    "title": title,
                    "nodes": nodes,
                    "edges": _chain_edges(nodes, hint),
                }
            if _spec_is_usable(spec):
                return {
                    "type": "napkin",
                    "prompt": prompt,
                    "spec": {**spec, "quality": "from_text"},
                }

        return {
            "type": "napkin",
            "prompt": prompt,
            "spec": {
                "visual_type": hint,
                "title": _clean_topic(prompt) if prompt else "Overview",
                "nodes": [],
                "edges": [],
                "pending": True,
                "quality": "pending",
            },
        }

    async def suggest(self, prompt: str) -> dict:
        """Return 3 Napkin-style visual options + a preview spec for the top pick."""
        prompt = (prompt or "").strip()[:1200]
        if not prompt:
            return {"error": "Prompt cannot be empty"}
        options = suggest_visuals(prompt)
        preview = validate_spec(
            _fallback_spec(prompt, options[0]["type"]),
            prompt,
            options[0]["type"],
        )
        return {"options": options, "preview": preview}


_COPIED_EXAMPLE_MARKERS = (
    "water cycle",
    "evaporation & transpiration",
    "sun heats water",
    "plants release vapour",
    "collection & runoff",
    "precipitation",
)


def _labels_from_payload(data) -> list[str]:
    labels: list[str] = []

    def walk(item):
        if isinstance(item, dict):
            for key in ("label", "name", "text", "title", "topic", "center"):
                value = item.get(key)
                if isinstance(value, str):
                    labels.append(value.lower())
            for value in item.values():
                if isinstance(value, (dict, list)):
                    walk(value)
        elif isinstance(item, list):
            for value in item:
                walk(value)

    walk(data)
    return labels


def _looks_like_copied_example(data, prompt: str) -> bool:
    """Small models sometimes paste the system's water-cycle example.

    Reject that for unrelated topics so the answer-grounded fallback runs
    instead of drawing the wrong concept confidently.
    """
    p = (prompt or "").lower()
    if any(
        term in p
        for term in (
            "water",
            "rain",
            "cloud",
            "snow",
            "ice",
            "vapour",
            "vapor",
            "evaporat",
            "condens",
            "precipit",
            "hydrolog",
            "weather",
            "atmosphere",
        )
    ):
        return False
    labels = _labels_from_payload(data)
    hits = sum(
        1
        for marker in _COPIED_EXAMPLE_MARKERS
        if any(marker in label for label in labels)
    )
    return hits >= 3


def _spec_is_usable(spec: dict) -> bool:
    if not isinstance(spec, dict) or spec.get("pending") or spec.get("error"):
        return False
    nodes = [n for n in (spec.get("nodes") or []) if isinstance(n, dict)]
    labels = [(n.get("label") or "").strip() for n in nodes]
    real = [l for l in labels if l and not _placeholderish(l, spec.get("title", ""))]
    if len(real) < 3:
        return False
    if spec.get("visual_type") == "mindmap":
        roots = [n for n in nodes if n.get("depth") == 1]
        if roots and len(roots) < 2:
            return False
    return True


def _norm_title(text: str) -> str:
    return re.sub(r"[^\w]+", " ", (text or "").lower(), flags=re.UNICODE).strip()


def _same_topic(a: str, b: str) -> bool:
    ta = set(_norm_title(a).split())
    tb = set(_norm_title(b).split())
    if not ta or not tb:
        return False
    return len(ta & tb) / max(len(ta), len(tb)) >= 0.66


def _sentences_from_answer(text: str) -> list[str]:
    """Fallback for prose answers without headings or bullets."""
    plain = re.sub(r"```.*?```", "", text or "", flags=re.DOTALL)
    plain = re.sub(r"[*_`#>|]+", " ", plain)
    sentences = re.split(r"(?<=[.!?])\s+|\n{2,}", plain)
    items: list[str] = []
    for sentence in sentences:
        label = re.sub(r"\s+", " ", sentence).strip()
        if not (24 <= len(label) <= 100):
            continue
        if _placeholderish(label):
            continue
        label = _short(label, 64)
        if label.lower() in {i.lower() for i in items}:
            continue
        items.append(label)
        if len(items) >= 8:
            break
    return items


def _items_from_answer(text: str) -> list[str]:
    """Pull headings and bullet/numbered lines out of a study answer."""
    text = re.sub(r"```.*?```", "", text or "", flags=re.DOTALL)
    items: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        m = re.match(r"^#{1,4}\s+(.+)$", line)
        if not m:
            m = re.match(r"^(?:[-*•]|\d{1,2}[.)])\s+(.+)$", line)
        if not m:
            continue
        label = re.sub(r"[*_`#>]+", "", m.group(1)).strip()
        label = re.sub(r"^\**", "", label).strip()
        if not label or len(label) > 70:
            continue
        low = label.lower()
        if low in {
            "summary",
            "explanation",
            "answer",
            "introduction",
            "conclusion",
            "key points",
            "overview",
            "examples",
            "what you need to know",
        }:
            continue
        if _placeholderish(label):
            continue
        if label.lower() in {i.lower() for i in items}:
            continue
        items.append(label)
    return items[:8]


def _strip_fences(text: str) -> str:
    t = (text or "").strip()
    if t.startswith("```"):
        t = re.sub(r"^```(?:json)?", "", t).strip()
        t = re.sub(r"```$", "", t).strip()
    if not t.startswith("{"):
        m = re.search(r"\{.*\}", t, re.DOTALL)
        if m:
            t = m.group(0)
    return t


def _extract_json_object(text: str) -> dict | None:
    """Extract the first complete JSON object from model output."""
    t = _strip_fences(text)
    if not t:
        return None
    try:
        data = json.loads(t)
        return data if isinstance(data, dict) else None
    except Exception:
        pass
    decoder = json.JSONDecoder()
    for i, ch in enumerate(t):
        if ch != "{":
            continue
        try:
            data, _ = decoder.raw_decode(t[i:])
            if isinstance(data, dict):
                return data
        except Exception:
            continue
    return None
