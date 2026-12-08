#!/usr/bin/env python3
"""Build a small FLUX.2 image/caption set from the research pool.

FLUX is used for unlabelled concept illustrations, so this set is intentionally
limited to photographs and generated concept images. Labelled diagrams remain
deterministic SVG/Mermaid and are not used as FLUX targets.

Output:
  ~/.aria_data/training/datasets/aria-flux-v1/images/*.jpg + *.txt
  ~/.aria_data/training/datasets/aria-flux-v1/train-flux.json
"""

from __future__ import annotations

import csv
import json
import random
import shutil
import zipfile
from pathlib import Path

from PIL import Image

HOME = Path.home()
POOL = HOME / ".aria_data" / "training" / "pool"
OUT = HOME / ".aria_data" / "training" / "datasets" / "aria-flux-v1"
IMAGES = OUT / "images"
SMOKE = HOME / ".aria_data" / "training" / "datasets" / "flux-smoke" / "images"
MODEL = HOME / ".aria_data" / "models" / "flux2-klein-4b-q4"

rng = random.Random(42)
IMAGES.mkdir(parents=True, exist_ok=True)


def add_image(img: Image.Image, caption: str, name: str) -> None:
    img = img.convert("RGB")
    img.thumbnail((512, 512), Image.Resampling.LANCZOS)
    path = IMAGES / f"{name}.jpg"
    img.save(path, "JPEG", quality=88, optimize=True)
    (path.with_suffix(".txt")).write_text(caption.strip(), encoding="utf-8")


# ── Flickr30k: real photographs + natural captions ───────────────────────────
zip_path = POOL / "nlphuji__flickr30k" / "flickr30k-images.zip"
csv_path = POOL / "nlphuji__flickr30k" / "flickr_annotations_30k.csv"
added = 0
if zip_path.exists() and csv_path.exists():
    captions: dict[str, str] = {}
    with csv_path.open(newline="", encoding="utf-8", errors="replace") as fh:
        for row in csv.DictReader(fh):
            try:
                raw = json.loads(row.get("raw") or "[]")
            except json.JSONDecodeError:
                raw = []
            if raw and row.get("filename"):
                captions[row["filename"]] = str(raw[0]).strip()
    items = list(captions.items())
    rng.shuffle(items)
    items = items[:350]
    with zipfile.ZipFile(zip_path) as zf:
        members = set(zf.namelist())
        for filename, caption in items:
            member = next(
                (m for m in members if m == filename or m.endswith("/" + filename)),
                None,
            )
            if not member:
                continue
            try:
                with zf.open(member) as src:
                    img = Image.open(src)
                    add_image(
                        img,
                        "A photograph: "
                        + caption
                        + " Natural light, realistic detail.",
                        f"flickr-{filename.rsplit('.', 1)[0]}",
                    )
                added += 1
            except Exception as exc:
                print(f"skip {filename}: {exc}")

# ── Existing generated concept images ───────────────────────────────────────
if SMOKE.exists():
    for src in sorted(SMOKE.glob("*.jpg")) + sorted(SMOKE.glob("*.png")):
        txt = src.with_suffix(".txt")
        if not txt.exists():
            continue
        shutil.copy2(src, IMAGES / src.name)
        shutil.copy2(txt, IMAGES / txt.name)
        added += 1

config = {
    "model": "flux2-klein-4b",
    "model_path": str(MODEL),
    "data": str(IMAGES),
    "seed": 42,
    "steps": 120,
    "guidance": 1.0,
    "quantize": 4,
    "max_resolution": 512,
    "low_ram": True,
    "cache_limit_gb": 10,
    "gradient_checkpointing": True,
    "training_loop": {
        "num_epochs": 1,
        "batch_size": 1,
        "timestep_low": 0,
        "timestep_high": 20,
    },
    "optimizer": {"name": "AdamW", "learning_rate": 0.0001},
    "checkpoint": {
        "output_path": str(HOME / ".aria_data" / "training" / "runs" / "flux-aria-v1"),
        "save_frequency": 30,
    },
    "monitoring": None,
    "lora_layers": {
        "targets": [
            {
                "module_path": "transformer_blocks.{block}.attn.to_q",
                "blocks": {"start": 0, "end": 5},
                "rank": 8,
            },
            {
                "module_path": "transformer_blocks.{block}.attn.to_k",
                "blocks": {"start": 0, "end": 5},
                "rank": 8,
            },
            {
                "module_path": "transformer_blocks.{block}.attn.to_v",
                "blocks": {"start": 0, "end": 5},
                "rank": 8,
            },
            {
                "module_path": "transformer_blocks.{block}.attn.to_out",
                "blocks": {"start": 0, "end": 5},
                "rank": 8,
            },
            {
                "module_path": "single_transformer_blocks.{block}.attn.to_qkv_mlp_proj",
                "blocks": {"start": 0, "end": 20},
                "rank": 8,
            },
            {
                "module_path": "single_transformer_blocks.{block}.attn.to_out",
                "blocks": {"start": 0, "end": 20},
                "rank": 8,
            },
        ]
    },
}
(OUT / "train-flux.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
print(f"FLUX images: {added}; output: {IMAGES}")
print(f"config: {OUT / 'train-flux.json'}")
