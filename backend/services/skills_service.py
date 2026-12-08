"""Claude-style Skills for ARIA.

A skill is a folder with one SKILL.md file:
    front-matter (name + description) — an open standard agentskills.io
    then a markdown body with the strong instructions.

Progressive disclosure (the reason 4B models can use skills):
  1. Only the front-matter list is ALWAYS in the system prompt (tiny).
  2. When the user's message matches a skill's description, that skill's
     body is loaded into the prompt too.
  3. `/skill-name` in the composer invokes one explicitly.

Built-ins live in backend/skills/ (read-only); the user's own go in
<ARIA_DATA_DIR>/skills/ and win on name collisions.
"""

import os
import re
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parent.parent  # backend/
_BUILTIN_DIR = _BACKEND_DIR / "skills"
_DATA_DIR = Path(os.getenv("ARIA_DATA_DIR", str(Path.home() / ".aria_data")))
_CUSTOM_DIR = _DATA_DIR / "skills"

_SKILL_FILE = "SKILL.md"
_MAX_LIST = 8  # front-matter rows revealed to the model
_MAX_MATCHED = 1  # bodies actually loaded per message (4B context)
_MAX_BODY_CHARS = 1600


def _parse_skill(path: Path):
    """Return (name, description, body) — tolerating plain-markdown files."""
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return None
    name = None
    desc = None
    body = text
    if text.startswith("---"):
        m = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", text, re.DOTALL)
        if m:
            front, body = m.group(1), m.group(2)
            front_lines = front.splitlines()
            i = 0
            while i < len(front_lines):
                line = front_lines[i]
                low = line.strip().lower()
                if name is None and low.startswith("name:"):
                    name = line.strip()[5:].strip().strip("\"'").strip()
                elif desc is None and low.startswith("description:"):
                    desc = line.strip()[12:].strip().strip("\"'").strip()
                    if desc in ("", ">", ">-", "|", "|-", None):
                        # YAML folded/literal block — join indented continuation lines
                        parts = []
                        i += 1
                        while i < len(front_lines) and (
                            front_lines[i].startswith((" ", "\t"))
                            or not re.match(r"^\s*[a-zA-Z_-]+:", front_lines[i])
                        ):
                            if front_lines[i].strip() and not front_lines[i].startswith(
                                (" ", "\t")
                            ):
                                break
                            parts.append(front_lines[i].strip())
                            i += 1
                        desc = " ".join(p for p in parts if p).strip()
                        continue
                i += 1
    if not name:
        m = re.match(r"^#\s+(.+)$", text, re.MULTILINE)
        name = m.group(1).strip() if m else path.parent.name
    if desc is None:
        first = next(
            (
                ln.strip()
                for ln in body.splitlines()
                if ln.strip() and not ln.strip().startswith("#")
            ),
            "",
        )
        desc = first[:160]
    return name, desc, body[:_MAX_BODY_CHARS]


def list_skills() -> list[dict]:
    """All skills, built-in first; <ARIA_DATA_DIR>/skills overrides by slug."""
    out: dict[str, dict] = {}
    for source, base in (("custom", _CUSTOM_DIR), ("builtin", _BUILTIN_DIR)):
        if not base.is_dir():
            continue
        try:
            subdirs = sorted(d for d in base.iterdir() if d.is_dir())
        except Exception:
            subdirs = []
        for d in subdirs:
            f = d / _SKILL_FILE
            if not f.is_file():
                continue
            parsed = _parse_skill(f)
            if not parsed:
                continue
            name, desc, _body = parsed
            out[d.name] = {
                "slug": d.name,
                "name": name or d.name,
                "description": desc or "",
                "source": "custom" if source == "custom" else "builtin",
            }
    ranked = sorted(out.values(), key=lambda s: (s["source"] != "custom", s["slug"]))
    return ranked[: _MAX_LIST + 4]


def load_skill_body(slug: str) -> str | None:
    base = _CUSTOM_DIR if (_CUSTOM_DIR / slug / _SKILL_FILE).is_file() else _BUILTIN_DIR
    parsed = _parse_skill(base / slug / _SKILL_FILE)
    return parsed[2] if parsed else None


def match_skills(message: str, max_bodies: int = _MAX_MATCHED) -> list[dict]:
    """Skills whose description words appear in the user's message.

    Deliberately dumb keyword matching — cheap, deterministic, and exactly
    right for a 4B local model (embedding-based routing would cost a call).
    """
    msg = (message or "").lower()
    if not msg.strip():
        return []
    scored = []
    for s in list_skills():
        desc = (s.get("description") or "").lower()
        words = {w for w in re.split(r"[^a-z]+", desc) if len(w) > 3}
        hits = sum(1 for w in words if w in msg)
        score = 0
        slug_words = " ".join(s["slug"].split("-"))
        if slug_words in msg or s["slug"].lower() in msg:
            score += 10
        if hits >= 2:
            score += hits
        if score > 0:
            scored.append((score, s))
    scored.sort(key=lambda x: -x[0])
    picked = []
    for _score, s in scored[:max_bodies]:
        body = load_skill_body(s["slug"])
        if body:
            picked.append({**s, "body": body})
    return picked


def skills_prompt_block(message: str) -> str:
    """The system-prompt fragment. Front-matter list always; matched body
    per progressive disclosure. Bounded — safe for small local models."""
    skills = list_skills()
    if not skills:
        return ""
    rows = "\n".join(
        f"- {s['name']}: {s['description'][:140].strip()}" for s in skills[:_MAX_LIST]
    )
    block = (
        "## Available skills\n"
        "Do the job exactly as the matching skill instructs (it defines the "
        "output format the study UI parses):\n" + rows
    )
    matched = match_skills(message)
    for s in matched:
        block += f"\n\n### Skill active: {s['name']}\n{s['body']}"
    return block
