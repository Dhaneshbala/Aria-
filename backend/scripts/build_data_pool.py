#!/usr/bin/env python3
"""Download a ~10 GB, license-labelled research pool for ARIA training.

The earlier snapshot-based attempt hit a transient HF 403. This version uses
per-file downloads with a curl fallback, so resumable large files still work.

The pool is intentionally broad (image/caption, SVG, UI, Python, prompts,
flashcards) but training will use curated subsets, not every raw row.

Run with the training venv:
  /Users/Dhanesh/.aria_data/training/venv/bin/python scripts/build_data_pool.py
"""

from __future__ import annotations

import json
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

from huggingface_hub import hf_hub_download, snapshot_download

HOME = Path.home()
POOL = HOME / ".aria_data" / "training" / "pool"
TARGET_BYTES = 10 * 1000**3

# (repo, label, licence, exact file patterns).  WebUI uses the whole repo
# because its images + metadata.jsonl are both needed.
DATASETS = [
    (
        "nlphuji/flickr30k",
        "Flickr30k images + captions",
        "research use; check Flickr/image rights before redistribution",
        ["flickr30k-images.zip", "flickr_annotations_30k.csv", "README.md"],
    ),
    (
        "starvector/svg-stack",
        "SVG source + rendered pairs",
        "mixed upstream; research use",
        [
            f"data/{name}"
            for name in (
                "train-00000-of-00012.parquet",
                "train-00001-of-00012.parquet",
                "train-00002-of-00012.parquet",
                "train-00003-of-00012.parquet",
                "train-00004-of-00012.parquet",
                "train-00005-of-00012.parquet",
                "train-00006-of-00012.parquet",
                "train-00007-of-00012.parquet",
                "train-00008-of-00012.parquet",
                "train-00009-of-00012.parquet",
                "train-00010-of-00012.parquet",
                "train-00011-of-00012.parquet",
                "val-00000-of-00001.parquet",
                "test-00000-of-00001.parquet",
            )
        ]
        + ["README.md"],
    ),
    (
        "xingxm/SVGX-SFT-1M",
        "SVG instruction tuning (integer SVG)",
        "CC-BY-NC-4.0 (local research only)",
        ["SVGX_SFT_GEN_51k_int.json", "README.md"],
    ),
    (
        "Reubencf/webui-react-htmlcssjs-8740",
        "React/HTML/CSS UI screenshots + metadata",
        "other; research use; check upstream",
        None,  # whole repo (8,739 images + metadata.jsonl)
    ),
    (
        "Nan-Do/code-search-net-python",
        "Python code search corpus",
        "Apache-2.0",
        [
            f"data/train-0000{i}-of-00004-{suffix}.parquet"
            for i, suffix in (
                (0, "ee77a7de79eb2ab2"),
                (1, "648b3bede2edf6e6"),
                (2, "1dfd72b171e6b205"),
                (3, "184ab6d0e3c690b1"),
            )
        ]
        + ["README.md"],
    ),
    (
        "TokenBender/code_instructions_122k_alpaca_style",
        "Python/code instruction pairs",
        "Apache-2.0",
        ["code_instructions_120k.json", "README.md"],
    ),
    (
        "k-mktr/improved-flux-prompts",
        "FLUX prompt-improvement examples",
        "MIT",
        ["20240927_flux_improved_prompts_final_cleaned.jsonl", "README.md"],
    ),
    (
        "Aconexx/CivitAI-Flux-Prompts",
        "CivitAI FLUX prompts",
        "Apache-2.0",
        ["Flux_Prompts_Dataset_v1.1.0.jsonl", "README.md"],
    ),
    (
        "dpeelen9/academic-flashcards",
        "Academic flashcards",
        "Apache-2.0",
        ["flashcards_all.csv", "README.md"],
    ),
    (
        "medalpaca/medical_meadow_medical_flashcards",
        "Medical flashcards",
        "CC",
        ["medical_meadow_wikidoc_medical_flashcards.json", "README.md"],
    ),
]


def dir_bytes(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def curl_download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    cmd = [
        "curl",
        "--fail",
        "--location",
        "--retry",
        "8",
        "--retry-delay",
        "5",
        "--retry-all-errors",
        "--continue-at",
        "-",
        "--output",
        str(tmp),
        url,
    ]
    print("curl", dest.name, flush=True)
    subprocess.run(cmd, check=True)
    if dest.exists() and dest.stat().st_size >= tmp.stat().st_size:
        tmp.unlink(missing_ok=True)
        return
    tmp.replace(dest)


def fetch(repo: str, filename: str, dest: Path) -> None:
    target = dest / filename
    if target.exists() and target.stat().st_size > 0:
        print(f"cached {filename} ({target.stat().st_size / 1e6:.1f} MB)", flush=True)
        return
    try:
        hf_hub_download(
            repo_id=repo,
            filename=filename,
            repo_type="dataset",
            local_dir=str(dest),
        )
        print(f"hf ok {filename}", flush=True)
    except Exception as exc:
        print(f"hf failed {filename}: {exc}; falling back to curl", flush=True)
        url = f"https://huggingface.co/datasets/{repo}/resolve/main/{filename}?download=true"
        curl_download(url, target)


def main() -> int:
    POOL.mkdir(parents=True, exist_ok=True)
    manifest_path = POOL / "manifest.json"
    manifest = {"target_bytes": TARGET_BYTES, "datasets": []}
    total = 0

    for repo, label, licence, patterns in DATASETS:
        slug = repo.replace("/", "__")
        dest = POOL / slug
        entry = {
            "repo": repo,
            "label": label,
            "license": licence,
            "path": str(dest),
            "url": f"https://huggingface.co/datasets/{repo}",
            "started_at": datetime.now(UTC).isoformat(),
        }
        print(f"\n=== {repo} ({label}) ===", flush=True)
        try:
            dest.mkdir(parents=True, exist_ok=True)
            if patterns is None:
                snapshot_download(
                    repo_id=repo,
                    repo_type="dataset",
                    local_dir=str(dest),
                    max_workers=8,
                )
            else:
                for filename in patterns:
                    fetch(repo, filename, dest)
            size = dir_bytes(dest)
            entry.update({"bytes": size, "status": "ok"})
            total += size
            print(
                f"downloaded {size / 1e9:.2f} GB; pool {total / 1e9:.2f} GB", flush=True
            )
        except Exception as exc:
            entry.update({"status": "error", "error": str(exc)[:800]})
            print(f"ERROR {repo}: {exc}", flush=True)
        entry["finished_at"] = datetime.now(UTC).isoformat()
        manifest["datasets"].append(entry)
        manifest["total_bytes"] = total
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        time.sleep(0.2)

    manifest["total_bytes"] = total
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"\nPOOL {total / 1e9:.2f} GB at {POOL}", flush=True)
    print(f"manifest: {manifest_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
