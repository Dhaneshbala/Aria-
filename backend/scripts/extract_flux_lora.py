#!/usr/bin/env python3
"""Extract the final mflux LoRA adapter from a training checkpoint zip."""

from __future__ import annotations

import argparse
import shutil
import zipfile
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args()
    checkpoints = sorted((args.run / "checkpoints").glob("*_checkpoint.zip"))
    if not checkpoints:
        raise SystemExit(f"no checkpoint zips under {args.run}")
    latest = checkpoints[-1]
    with zipfile.ZipFile(latest) as zf:
        names = [n for n in zf.namelist() if n.endswith("_adapter.safetensors")]
        if not names:
            raise SystemExit(f"no adapter safetensors in {latest}")
        name = max(names)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(name) as src, args.output.open("wb") as dst:
            shutil.copyfileobj(src, dst)
    print(f"{latest} -> {args.output} ({args.output.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
