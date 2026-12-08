#!/usr/bin/env python3
"""Build a compact, source-disciplined ARIA training set.

This is deliberately a *small* curated set, not a 10 GB dump: a 4B LoRA on a
16 GB M4 is limited by quality and memory, not by the number of random rows.
It merges the existing hand-checked diagram/flashcard sets with new examples
for FLUX coding, image-vs-diagram routing, alt text and app layouts.

Output (MLX-LM chat format):
  ~/.aria_data/training/datasets/aria-image-v1/{train,valid,test}.jsonl
"""

from __future__ import annotations

import hashlib
import json
import random
from pathlib import Path

HOME = Path.home()
OUT = HOME / ".aria_data" / "training" / "datasets" / "aria-image-v1"
BACKEND = Path(__file__).resolve().parents[1]

SYSTEM = (
    "You are ARIA, a precise AI study assistant. Follow the user's requested "
    "format exactly. For pictures, use FLUX/image generation only for unlabelled "
    "concept illustrations. For labelled, technical, mathematical or text-heavy "
    "visuals, return valid SVG or Mermaid instead — never a generated picture. "
    "When writing image-generation code, keep it runnable, use the local FLUX "
    "model when appropriate, and say what the resulting image can and cannot do."
)

records: list[dict] = []


def add(user: str, assistant: str, system: str = SYSTEM) -> None:
    records.append(
        {
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
                {"role": "assistant", "content": assistant},
            ]
        }
    )


def load_jsonl(path: Path, *, skip_organizer: bool = False) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        if skip_organizer:
            first = (item.get("messages") or [{}])[0].get("content", "")
            if "master file organizer" in first:
                continue
        records.append(item)


# ── Existing hand-checked sets ───────────────────────────────────────────────
load_jsonl(BACKEND / "data" / "finetune-aria" / "train.jsonl", skip_organizer=True)
load_jsonl(BACKEND / "data" / "finetune-aria" / "valid.jsonl", skip_organizer=True)
load_jsonl(HOME / ".aria_data" / "lora_data_diagrams" / "train.jsonl")
load_jsonl(HOME / ".aria_data" / "lora_data_diagrams" / "valid.jsonl")

# ── FLUX image-generation coding ─────────────────────────────────────────────
TOPICS = [
    "the water cycle",
    "photosynthesis in a leaf",
    "a plant cell",
    "an animal cell",
    "the solar system",
    "a food chain",
    "the rock cycle",
    "the carbon cycle",
    "layers of the Earth",
    "a volcano cross-section",
    "tectonic plates",
    "the digestive system",
    "the respiratory system",
    "the human heart",
    "a neuron",
    "the structure of DNA",
    "mitosis",
    "states of matter",
    "an atom",
    "a molecule",
    "balanced and unbalanced forces",
    "a simple machine",
    "an electric circuit",
    "magnetic fields",
    "light refraction",
    "a sound wave",
    "a food web",
    "the nitrogen cycle",
    "phases of the Moon",
    "why Earth has seasons",
]


def slug(topic: str) -> str:
    return "-".join("".join(c.lower() if c.isalnum() else " " for c in topic).split())


for topic in TOPICS:
    s = slug(topic)
    prompt = (
        f"Clean educational concept illustration of {topic}, no words or labels "
        "inside the image, soft daylight, muted natural palette, clear focal "
        "point, 4:3 composition"
    )
    code = f'''Use an unlabelled concept illustration for this one. Add the teaching labels in the caption or in a separate SVG — FLUX is unreliable at spelling.

Prompt: "{prompt}"

```python
from pathlib import Path
import subprocess

prompt = (
    "{prompt}"
)
out = Path("output/{s}.png")
out.parent.mkdir(parents=True, exist_ok=True)

cmd = [
    "mflux-generate-flux2",
    "--model", str(Path.home() / ".aria_data/models/flux2-klein-4b-q4"),
    "--base-model", "flux2-klein-4b",
    "--low-ram",
    "--mlx-cache-limit-gb", "10",
    "--prompt", prompt,
    "--width", "768",
    "--height", "576",
    "--steps", "4",
    "--seed", "42",
    "--output", str(out),
]
subprocess.run(cmd, check=True)
print(out)
```

Run this only when ARIA is not answering a chat; local FLUX unloads the text model first.'''
    add(
        f"Write FLUX code to make a clean educational illustration of {topic}. "
        "Do not put labels in the image.",
        code,
    )

# ── Routing: image vs deterministic diagram ──────────────────────────────────
ROUTING = [
    (
        "Draw a labelled diagram of the water cycle.",
        (
            "Use the deterministic diagram path, not FLUX: labels and arrows must be exact.\n\n"
            "```mermaid\ngraph TD\n"
            "  A[Sun heats water] --> B[Evaporation]\n"
            "  B --> C[Condensation]\n"
            "  C --> D[Precipitation]\n"
            "  D --> E[Collection in rivers and oceans]\n"
            "  E --> A\n```\n\n"
            "I can add a short caption explaining each stage."
        ),
    ),
    (
        "Make a realistic picture of a volcano for my explanation.",
        (
            "Use FLUX for an unlabelled illustration; keep the labels in the caption.\n\n"
            'Prompt: "Dramatic but clear educational illustration of a volcano cross-section, '
            'no text or labels, warm magma glow, muted rock colours, 4:3"\n\n'
            "Then add the labels (magma chamber, vent, crater, lava flow) as a separate SVG "
            "or caption so the spelling is correct."
        ),
    ),
    (
        "Generate a flowchart showing how a bill becomes law.",
        (
            "Use SVG/Mermaid; this is a labelled process diagram, so an image model would "
            "mangle the text.\n\n```mermaid\nflowchart TD\n"
            "  A[Bill introduced] --> B[Committee review]\n"
            "  B --> C[Debate and vote]\n"
            "  C --> D[Second chamber]\n"
            "  D --> E[Royal assent]\n"
            "  E --> F[Law]\n```"
        ),
    ),
    (
        "Make an illustration of a plant cell with labels.",
        (
            "Do not ask FLUX to draw the labels. Draw an SVG with exact labels, or generate "
            "an unlabelled cell image and put the labels in a separate keyed diagram. "
            "For a test, use the deterministic SVG path."
        ),
    ),
    (
        "Can you generate a photo of the Sydney Harbour Bridge at sunset?",
        (
            "Yes — that is an explicit image request, so use the image-generation path "
            '(Pollinations by default, local FLUX when selected). Prompt: "Sydney Harbour '
            'Bridge at sunset, ferries on the water, warm sky, photographic, no text".'
        ),
    ),
    (
        "Explain this diagram I attached.",
        (
            "Attached images are analysis inputs, not regeneration requests. Read the image, "
            "transcribe its labels, and explain it. Do not generate a replacement image unless "
            "I explicitly ask for one."
        ),
    ),
]
for user, assistant in ROUTING:
    add(user, assistant)

# ── Run/debug FLUX CLI ───────────────────────────────────────────────────────
DEBUGS = [
    (
        "My mflux command runs out of memory. What should I change?",
        (
            "Use the 4-bit local model, low-RAM mode, a smaller image, and the 10 GB cache cap:\n\n"
            "```sh\nmflux-generate-flux2 \\\n"
            '  --model "$HOME/.aria_data/models/flux2-klein-4b-q4" \\\n'
            "  --base-model flux2-klein-4b \\\n"
            "  --low-ram --mlx-cache-limit-gb 10 \\\n"
            "  --width 512 --height 512 --steps 4 \\\n"
            '  --prompt "..." --output output/test.png\n```\n\n'
            "If it still fails, unload the text model first and check that no other GPU job is running."
        ),
    ),
    (
        "The image has gibberish text. How do I fix it?",
        (
            "Don't fight the model on spelling. FLUX.2 does not support a negative prompt; "
            'describe "no text, no words, no labels" in the positive prompt, then place the '
            "real labels in the caption or a deterministic SVG. For a labelled diagram, skip "
            "FLUX entirely."
        ),
    ),
    (
        "How do I make the same image again?",
        (
            "Reuse the seed and dimensions. Put the seed in the command and keep the prompt "
            "identical:\n\n```sh\nmflux-generate-flux2 --seed 42 --width 768 --height 576 "
            '--steps 4 --prompt "..." --output output/repeat.png\n```'
        ),
    ),
    (
        "How do I use a trained LoRA with mflux?",
        (
            "Pass `--lora /path/to/adapter.safetensors` (and optionally a scale). Keep the "
            "base model and training resolution consistent; test one seed before using it in ARIA."
        ),
    ),
]
for user, assistant in DEBUGS:
    add(user, assistant)

# ── App layout / UI code ─────────────────────────────────────────────────────
LAYOUTS = [
    (
        "Make a clean flashcards study screen.",
        (
            "```jsx\nexport default function Flashcards() {\n"
            "  return (\n"
            '    <main className="min-h-screen bg-slate-50 p-6 text-slate-900">\n'
            '      <div className="mx-auto max-w-2xl space-y-4">\n'
            '        <h1 className="text-2xl font-semibold">Flashcards</h1>\n'
            '        <div className="rounded-2xl border bg-white p-8 shadow-sm">\n'
            '          <p className="text-sm text-slate-500">Question 1 of 8</p>\n'
            '          <p className="mt-4 text-xl font-medium">What is photosynthesis?</p>\n'
            "        </div>\n"
            '        <div className="flex gap-3">\n'
            '          <button className="rounded-xl bg-slate-900 px-5 py-3 text-white">Show answer</button>\n'
            '          <button className="rounded-xl border px-5 py-3">Next</button>\n'
            "        </div>\n"
            "      </div>\n"
            "    </main>\n"
            "  );\n}\n```"
        ),
    ),
    (
        "Build an image-generation job card.",
        (
            "```jsx\nexport function ImageJob({ job, onCancel, onRetry }) {\n"
            "  return (\n"
            '    <article className="rounded-2xl border bg-white p-4 shadow-sm">\n'
            '      <div className="flex items-center justify-between gap-4">\n'
            "        <div>\n"
            '          <p className="font-medium">{job.prompt}</p>\n'
            '          <p className="text-sm text-slate-500">Status: {job.status}</p>\n'
            "        </div>\n"
            "        {job.status === 'running' && (\n"
            '          <button onClick={() => onCancel(job.id)} className="rounded-lg border px-3 py-2">Cancel</button>\n'
            "        )}\n"
            "        {job.status === 'error' && (\n"
            '          <button onClick={() => onRetry(job.id)} className="rounded-lg bg-slate-900 px-3 py-2 text-white">Retry</button>\n'
            "        )}\n"
            "      </div>\n"
            "    </article>\n"
            "  );\n}\n```"
        ),
    ),
]
for user, assistant in LAYOUTS:
    add(user, assistant)

# ── Alt text / accessibility ─────────────────────────────────────────────────
ALT = [
    (
        "Write alt text for an unlabelled diagram of the water cycle.",
        (
            'Alt text: "A circular water-cycle illustration showing evaporation from a lake, '
            'condensation into clouds, precipitation as rain, and collection in rivers and the ocean."'
        ),
    ),
    (
        "Write alt text for a generated image of a plant cell.",
        (
            'Alt text: "An unlabelled plant cell illustration with a rectangular cell wall, '
            'green chloroplasts, a large central vacuole, and a nucleus."'
        ),
    ),
    (
        "Write alt text for a UI screenshot of a flashcard.",
        (
            "Alt text: \"A flashcard study screen showing the question 'What is photosynthesis?' "
            'with Show answer and Next buttons."'
        ),
    ),
]
for user, assistant in ALT:
    add(user, assistant)

# ── Deduplicate and split ────────────────────────────────────────────────────
seen: set[str] = set()
unique: list[dict] = []
for item in records:
    key = json.dumps(item.get("messages"), ensure_ascii=False, sort_keys=True)
    digest = hashlib.sha256(key.encode()).hexdigest()
    if digest in seen:
        continue
    seen.add(digest)
    unique.append(item)

random.Random(42).shuffle(unique)
n = len(unique)
train_end = max(1, int(n * 0.90))
valid_end = max(train_end + 1, int(n * 0.95))
splits = {
    "train": unique[:train_end],
    "valid": unique[train_end:valid_end],
    "test": unique[valid_end:],
}

OUT.mkdir(parents=True, exist_ok=True)
for name, rows in splits.items():
    path = OUT / f"{name}.jsonl"
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

size = sum(p.stat().st_size for p in OUT.glob("*.jsonl"))
print(f"Built {n} examples ({size / 1024:.1f} KiB) in {OUT}")
for name, rows in splits.items():
    print(f"  {name}: {len(rows)}")
