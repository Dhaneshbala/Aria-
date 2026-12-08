#!/usr/bin/env python3
"""Resume the remaining public files for the ~10 GB ARIA research pool.

The Hugging Face Xet gateway intermittently returns 403 / connection resets on
this network. This script downloads one file at a time, resumes partial files,
verifies exact byte sizes, and only then reports the pool complete.

Run:
  /Users/Dhanesh/.aria_data/training/venv/bin/python scripts/resume_pool.py
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

HOME = Path.home()
POOL = HOME / ".aria_data" / "training" / "pool"

FILES = [
    # SVG diagrams
    ("starvector/svg-stack", "data/train-00000-of-00012.parquet", 238608003),
    ("starvector/svg-stack", "data/train-00001-of-00012.parquet", 237768643),
    ("starvector/svg-stack", "data/train-00002-of-00012.parquet", 238846828),
    ("starvector/svg-stack", "data/train-00003-of-00012.parquet", 238101016),
    ("starvector/svg-stack", "data/train-00004-of-00012.parquet", 237956350),
    ("starvector/svg-stack", "data/train-00005-of-00012.parquet", 239155957),
    ("starvector/svg-stack", "data/train-00006-of-00012.parquet", 238958842),
    ("starvector/svg-stack", "data/train-00007-of-00012.parquet", 237777187),
    ("starvector/svg-stack", "data/train-00008-of-00012.parquet", 238347413),
    ("starvector/svg-stack", "data/train-00009-of-00012.parquet", 238727773),
    ("starvector/svg-stack", "data/train-00010-of-00012.parquet", 238020138),
    ("starvector/svg-stack", "data/train-00011-of-00012.parquet", 237852207),
    ("starvector/svg-stack", "data/val-00000-of-00001.parquet", 143894338),
    # SVG instruction data
    ("xingxm/SVGX-SFT-1M", "SVGX_SFT_GEN_51k_int.json", 754348071),
    ("xingxm/SVGX-SFT-1M", "SVGX_SFT_UN_25k.json", 693333446),
    # Python
    (
        "Nan-Do/code-search-net-python",
        "data/train-00000-of-00004-ee77a7de79eb2ab2.parquet",
        155020582,
    ),
    (
        "Nan-Do/code-search-net-python",
        "data/train-00001-of-00004-648b3bede2edf6e6.parquet",
        139397785,
    ),
    (
        "Nan-Do/code-search-net-python",
        "data/train-00002-of-00004-1dfd72b171e6b205.parquet",
        153285142,
    ),
    (
        "Nan-Do/code-search-net-python",
        "data/train-00003-of-00004-184ab6d0e3c690b1.parquet",
        151134399,
    ),
    (
        "TokenBender/code_instructions_122k_alpaca_style",
        "code_instructions_120k.json",
        169499006,
    ),
]


def size(path: Path) -> int:
    return path.stat().st_size if path.exists() else 0


def download(repo: str, filename: str, expected: int, dest: Path) -> bool:
    if size(dest) == expected:
        print(f"ok      {filename} {expected / 1e6:.1f} MB", flush=True)
        return True
    if size(dest) > expected:
        print(f"remove oversized {filename} {size(dest)} > {expected}", flush=True)
        dest.unlink()

    dest.parent.mkdir(parents=True, exist_ok=True)
    url = (
        f"https://huggingface.co/datasets/{repo}/resolve/main/{filename}?download=true"
    )
    print(
        f"fetch   {filename} ({size(dest) / 1e6:.1f}/{expected / 1e6:.1f} MB)",
        flush=True,
    )

    # First try resuming. If the CDN ignores Range, curl exits nonzero and we
    # restart once from zero.
    for attempt, resume in enumerate((True, False), start=1):
        cmd = [
            "curl",
            "--fail",
            "--location",
            "--retry",
            "6",
            "--retry-delay",
            "8",
            "--retry-all-errors",
            "--connect-timeout",
            "30",
            "--silent",
            "--show-error",
        ]
        if resume and size(dest):
            cmd += ["--continue-at", "-"]
        cmd += ["--output", str(dest), url]
        print(f"        attempt {attempt} resume={resume}", flush=True)
        result = subprocess.run(cmd, check=False)
        if result.returncode == 0 and size(dest) == expected:
            print(f"ok      {filename} {expected / 1e6:.1f} MB", flush=True)
            return True
        print(
            f"        rc={result.returncode} got={size(dest)}/{expected}",
            flush=True,
        )
        if size(dest) > expected:
            dest.unlink()
        time.sleep(2)

    print(f"FAIL    {filename} got={size(dest)}/{expected}", flush=True)
    return False


def main() -> int:
    failures = []
    for repo, filename, expected in FILES:
        dest = POOL / repo.replace("/", "__") / filename
        try:
            if not download(repo, filename, expected, dest):
                failures.append(f"{repo}/{filename}")
        except Exception as exc:
            print(f"ERROR   {repo}/{filename}: {exc}", flush=True)
            failures.append(f"{repo}/{filename}")

    manifest = {
        "files": [
            {
                "repo": repo,
                "filename": filename,
                "expected_bytes": expected,
                "path": str(POOL / repo.replace("/", "__") / filename),
            }
            for repo, filename, expected in FILES
        ],
        "failures": failures,
    }
    (POOL / "resume-manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    print(f"\nremaining failures: {len(failures)}", flush=True)
    for item in failures:
        print("  ", item, flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
