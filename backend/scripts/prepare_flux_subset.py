#!/usr/bin/env python3
"""Make a time-bounded FLUX LoRA subset from the curated image pool.

A full 512px pass over every image is not practical on a 16 GB M4. This keeps
all generated concept illustrations plus a random photograph sample, at 256px
for one epoch, which is the configuration measured to fit under 10 GB.
"""

from __future__ import annotations

import json
import random
import shutil
from pathlib import Path

HOME = Path.home()
SRC = HOME / ".aria_data" / "training" / "datasets" / "aria-flux-v1"
OUT = HOME / ".aria_data" / "training" / "datasets" / "aria-flux-v1-120"
MODEL = HOME / ".aria_data" / "models" / "flux2-klein-4b-q4"

rng = random.Random(42)
images = sorted(
    p
    for p in (SRC / "images").iterdir()
    if p.suffix.lower() in {".png", ".jpg", ".jpeg"}
)
concepts = [p for p in images if p.name.startswith("concept-")]
photos = [p for p in images if not p.name.startswith("concept-")]
rng.shuffle(photos)
selected = concepts + photos[: max(0, 120 - len(concepts))]
selected = selected[:120]

out_images = OUT / "images"
out_images.mkdir(parents=True, exist_ok=True)
for src in selected:
    caption = src.with_suffix(".txt")
    if not caption.exists():
        continue
    shutil.copy2(src, out_images / src.name)
    shutil.copy2(caption, out_images / caption.name)

config = json.loads((SRC / "train-flux.json").read_text(encoding="utf-8"))
config["data"] = str(out_images)
config["max_resolution"] = 256
config["steps"] = 20
config["checkpoint"]["output_path"] = str(
    HOME / ".aria_data" / "training" / "runs" / "flux-aria-v1-120"
)
config["checkpoint"]["save_frequency"] = 30
config["training_loop"]["num_epochs"] = 1
(OUT / "train-flux-120.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
print(f"selected {len(selected)} images ({len(concepts)} concepts) -> {OUT}")
