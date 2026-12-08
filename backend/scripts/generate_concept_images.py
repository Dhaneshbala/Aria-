#!/usr/bin/env python3
"""Generate a small set of unlabelled educational concept images for FLUX LoRA.

The image model is only used for concept illustrations. Text, labels and
technical diagrams stay in SVG/Mermaid, where spelling and geometry are exact.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

HOME = Path.home()
OUT = HOME / ".aria_data" / "training" / "datasets" / "aria-flux-v1" / "images"
LOGS = HOME / ".aria_data" / "training" / "runs" / "concept-generation"
MODEL = HOME / ".aria_data" / "models" / "flux2-klein-4b-q4"
CAP = "/Users/Dhanesh/Projects/ARIA/aria-2/backend/scripts/run_capped.py"
MF = HOME / ".local" / "bin" / "mflux-generate-flux2"

CONCEPTS = [
    ("neuron", "a single neuron with dendrites, soma and axon"),
    ("photosynthesis", "a green leaf using sunlight, water and carbon dioxide"),
    ("water-cycle", "evaporation, clouds and rain over a landscape"),
    ("plant-cell", "a plant cell with nucleus, chloroplasts and a cell wall"),
    ("solar-system", "planets orbiting a warm star in deep space"),
    ("food-chain", "a simple grassland food chain with grass, rabbit and fox"),
    ("tectonic-plates", "two tectonic plates meeting at a mountain range"),
    ("human-heart", "a human heart with major vessels, anatomical illustration"),
    ("dna", "a DNA double helix in a soft blue studio light"),
    ("electric-circuit", "a battery, wires and a glowing bulb on a desk"),
    ("ecosystem", "a pond ecosystem with reeds, fish and dragonflies"),
    ("geometry-shapes", "translucent geometric solids on a pale table"),
]


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    for index, (name, concept) in enumerate(CONCEPTS, start=1):
        image = OUT / f"concept-{index:02d}-{name}.png"
        if image.exists():
            continue
        prompt = (
            f"Clean educational concept illustration of {concept}. "
            "Unlabelled, no text, no letters, no numbers, no captions. "
            "Soft daylight, muted natural palette, clear focal point, "
            "simple background, 1:1 composition."
        )
        cmd = [
            "/Users/Dhanesh/Projects/ARIA/aria-2/.venv/bin/python",
            CAP,
            "--max-memory-gb",
            "10",
            "--log",
            str(LOGS / f"{index:02d}-{name}.log"),
            "--",
            str(MF),
            "--model",
            str(MODEL),
            "--quantize",
            "4",
            "--steps",
            "4",
            "--width",
            "512",
            "--height",
            "512",
            "--guidance",
            "1.0",
            "--seed",
            str(100 + index),
            "--low-ram",
            "--mlx-cache-limit-gb",
            "10",
            "--prompt",
            prompt,
            "--output",
            str(image),
        ]
        print(f"[{index}/{len(CONCEPTS)}] {name}", flush=True)
        result = subprocess.run(cmd, text=True, capture_output=True, check=False)
        print(result.stdout[-500:], flush=True)
        if result.returncode != 0:
            print(result.stderr[-1000:], flush=True)
            continue
        image.with_suffix(".txt").write_text(prompt, encoding="utf-8")
    print(f"output: {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
