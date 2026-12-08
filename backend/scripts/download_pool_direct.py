#!/usr/bin/env python3
"""Finish the research pool with direct resolve URLs.

The Hugging Face snapshot API intermittently returns 403 on this machine, while
the dataset resolve endpoints work. This script lists files through the API and
downloads selected files with curl (resume + retries).
"""

from __future__ import annotations

import fnmatch
import json
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path

HOME = Path.home()
POOL = HOME / ".aria_data" / "training" / "pool"
TARGET = 10 * 1000**3

# (repo, patterns, maximum files, destination subdir)
SPECS = [
    ("starvector/svg-icons", ["data/*.parquet"], 10, "starvector__svg-icons"),
    (
        "TokenBender/code_instructions_122k_alpaca_style",
        ["code_instructions_120k.json"],
        1,
        "TokenBender__code_instructions_122k_alpaca_style",
    ),
    (
        "Reubencf/webui-react-htmlcssjs-8740",
        ["train/metadata.jsonl"],
        1,
        "Reubencf__webui-react-htmlcssjs-8740",
    ),
    (
        "jileklu/WebUI-COCO-876",
        ["annotations/*.json"],
        3,
        "jileklu__WebUI-COCO-876",
    ),
    (
        "Nan-Do/code-search-net-python",
        ["data/*.parquet"],
        10,
        "Nan-Do__code-search-net-python",
    ),
    (
        "xingxm/SVGX-SFT-1M",
        ["SVGX_SFT_GEN_51k_int.json"],
        1,
        "xingxm__SVGX-SFT-1M",
    ),
    (
        "starvector/svg-stack",
        ["data/*.parquet"],
        20,
        "starvector__svg-stack",
    ),
    (
        "xingxm/SVGX-SFT-1M",
        ["SVGX_SFT_UN_25k_int.json"],
        1,
        "xingxm__SVGX-SFT-1M",
    ),
]


def dir_bytes(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def repo_files(repo: str) -> list[tuple[str, int]]:
    url = f"https://huggingface.co/api/datasets/{repo}?blobs=true"
    with urllib.request.urlopen(url, timeout=60) as r:
        data = json.load(r)
    return [(s["rfilename"], int(s.get("size") or 0)) for s in data.get("siblings", [])]


def main() -> int:
    total = dir_bytes(POOL)
    print(f"starting pool {total / 1e9:.2f} GB")
    for repo, patterns, max_files, subdir in SPECS:
        if total >= TARGET:
            break
        print(f"\n=== {repo} ===", flush=True)
        try:
            files = repo_files(repo)
        except Exception as exc:
            print(f"list failed: {exc}", flush=True)
            continue
        chosen: list[tuple[str, int]] = []
        for pattern in patterns:
            matches = [
                (name, size) for name, size in files if fnmatch.fnmatch(name, pattern)
            ]
            # Keep annotation/metadata first; for image globs take a bounded
            # sample rather than every screenshot in the repo.
            if pattern.endswith("*") and matches:
                matches = matches[: max(1, max_files - len(chosen))]
            chosen.extend(matches)
        chosen = chosen[:max_files]
        dest_root = POOL / subdir
        for name, expected in chosen:
            if total >= TARGET:
                break
            dest = dest_root / name
            if dest.exists() and expected and dest.stat().st_size == expected:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            url = (
                f"https://huggingface.co/datasets/{repo}/resolve/main/"
                + urllib.parse.quote(name)
            )
            print(f"  {name} ({expected / 1e6:.1f} MB)", flush=True)
            cmd = [
                "curl",
                "-L",
                "--fail",
                "--retry",
                "3",
                "--retry-delay",
                "2",
                "-C",
                "-",
                "-o",
                str(dest),
                url,
            ]
            proc = subprocess.run(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                check=False,
            )
            if proc.returncode != 0:
                print(
                    f"    FAILED: {proc.stderr.decode(errors='replace')[-300:]}",
                    flush=True,
                )
                continue
            total = dir_bytes(POOL)
        print(f"pool now {total / 1e9:.2f} GB", flush=True)
    print(f"\nFINAL pool {total / 1e9:.2f} GB at {POOL}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
