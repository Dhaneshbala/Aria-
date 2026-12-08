#!/usr/bin/env python3
"""Audit the local training pool and write a human-readable manifest."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

HOME = Path.home()
POOL = HOME / ".aria_data" / "training" / "pool"
TARGET = 10 * 1000**3
OUT = POOL / "manifest-final.json"

LICENSES = {
    "nlphuji__flickr30k": "research use; check Flickr/image rights before redistribution",
    "starvector__svg-stack": "mixed upstream; research use",
    "starvector__svg-icons": "research use; check upstream",
    "xingxm__SVGX-SFT-1M": "CC-BY-NC-4.0 (local research only)",
    "Reubencf__webui-react-htmlcssjs-8740": "other; research use; check upstream",
    "jileklu__WebUI-COCO-876": "research use; check upstream",
    "Nan-Do__code-search-net-python": "Apache-2.0",
    "TokenBender__code_instructions_122k_alpaca_style": "Apache-2.0",
    "k-mktr__improved-flux-prompts": "MIT",
    "Aconexx__CivitAI-Flux-Prompts": "Apache-2.0",
    "dpeelen9__academic-flashcards": "Apache-2.0",
    "medalpaca__medical_meadow_medical_flashcards": "CC",
    "test-hf": "scratch duplicate; excluded from useful total",
}


def main() -> int:
    entries = []
    useful = 0
    for path in sorted(POOL.iterdir()):
        if not path.is_dir():
            continue
        files = [p for p in path.rglob("*") if p.is_file()]
        size = sum(p.stat().st_size for p in files)
        if path.name != "test-hf":
            useful += size
        entries.append(
            {
                "dataset": path.name,
                "license": LICENSES.get(path.name, "unknown; check upstream"),
                "bytes": size,
                "files": len(files),
            }
        )
    payload = {
        "generated_at": datetime.now(UTC).isoformat(),
        "target_bytes": TARGET,
        "useful_bytes": useful,
        "useful_gb": round(useful / 1e9, 3),
        "over_target": useful > TARGET,
        "entries": entries,
    }
    OUT.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"useful {useful / 1e9:.2f} GB / target {TARGET / 1e9:.0f} GB")
    for e in entries:
        print(f"{e['bytes'] / 1e9:7.2f} GB  {e['files']:6d}  {e['dataset']}")
    print(f"manifest: {OUT}")
    return 0 if useful >= TARGET * 0.95 else 1


if __name__ == "__main__":
    raise SystemExit(main())
