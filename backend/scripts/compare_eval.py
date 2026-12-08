#!/usr/bin/env python3
"""Compare two eval_qwen_adapter.py result files without hiding failures."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path


def load(path: Path) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))


def normalise(text: str) -> list[str]:
    return re.findall(r"[a-z0-9_]+", text.lower())


def token_f1(pred: str, expected: str) -> float:
    p, e = normalise(pred), normalise(expected)
    if not p or not e:
        return 0.0
    overlap = sum((Counter(p) & Counter(e)).values())
    if not overlap:
        return 0.0
    precision, recall = overlap / len(p), overlap / len(e)
    return 2 * precision * recall / (precision + recall)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("base", type=Path)
    ap.add_argument("adapter", type=Path)
    ap.add_argument("--output", type=Path)
    args = ap.parse_args()
    base, adapter = load(args.base), load(args.adapter)
    by_base = {r["index"]: r for r in base}
    lines = [
        "# Qwen held-out format check",
        "",
        "This measures requested-format compliance on a small held-out set. It is",
        "not a benchmark and not a Claude/Gemini parity claim.",
        "",
        f"- base: `{args.base}`",
        f"- adapter: `{args.adapter}`",
        "",
        "| source | base | adapter | prompt |",
        "|---|---|---|---|",
    ]
    counts = {"base": Counter(), "adapter": Counter()}
    f1s = {"base": [], "adapter": []}
    wins = losses = 0
    strict = {"svg", "code", "flashcard"}
    for row in adapter:
        other = by_base.get(row["index"], {})
        b = other.get("format", "missing")
        a = row.get("format", "missing")
        counts["base"][b] += 1
        counts["adapter"][a] += 1
        f1s["base"].append(token_f1(other.get("answer", ""), other.get("expected", "")))
        f1s["adapter"].append(token_f1(row.get("answer", ""), row.get("expected", "")))
        if a in strict and b not in strict:
            wins += 1
        if b in strict and a not in strict:
            losses += 1
        prompt = (row.get("user") or "").replace("|", "\\|").replace("\n", " ")[:90]
        lines.append(f"| {row['index']} | {b} | {a} | {prompt} |")
    base_f1 = sum(f1s["base"]) / max(1, len(f1s["base"]))
    adapter_f1 = sum(f1s["adapter"]) / max(1, len(f1s["adapter"]))
    lines += [
        "",
        f"- base counts: `{dict(counts['base'])}`",
        f"- adapter counts: `{dict(counts['adapter'])}`",
        f"- base mean token F1: {base_f1:.3f}",
        f"- adapter mean token F1: {adapter_f1:.3f} (delta {adapter_f1 - base_f1:+.3f})",
        f"- adapter strict-format wins/losses: {wins}/{losses}",
        "",
    ]
    text = "\n".join(lines)
    if args.output:
        args.output.write_text(text, encoding="utf-8")
        print(f"wrote {args.output}")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
