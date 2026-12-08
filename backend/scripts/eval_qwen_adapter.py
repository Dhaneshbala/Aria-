#!/usr/bin/env python3
"""Small, honest base-vs-adapter evaluation on a held-out chat set.

This is not a benchmark. It records whether the answer stays in the requested
format (SVG/code/flashcard), not whether it is aesthetically good.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from mlx_lm import generate, load
from mlx_lm.sample_utils import greedy_sampler


def make_prompt(tokenizer, messages: list[dict]) -> str:
    prompt_messages = messages[:-1]
    for extra in ({"enable_thinking": False}, {}):
        try:
            return tokenizer.apply_chat_template(
                prompt_messages,
                tokenize=False,
                add_generation_prompt=True,
                **extra,
            )
        except Exception:
            continue
    raise RuntimeError("chat template failed")


def normalise(text: str) -> list[str]:
    return re.findall(r"[a-z0-9_]+", text.lower())


def token_f1(pred: str, expected: str) -> float:
    p, e = normalise(pred), normalise(expected)
    if not p or not e:
        return 0.0
    from collections import Counter

    overlap = sum((Counter(p) & Counter(e)).values())
    if not overlap:
        return 0.0
    precision, recall = overlap / len(p), overlap / len(e)
    return 2 * precision * recall / (precision + recall)


def format_ok(expected: str, actual: str) -> str:
    low = actual.lower()
    if "<svg" in expected.lower():
        if "<svg" in low and "</svg>" in low:
            return "svg"
        return "svg-incomplete"
    if "```" in expected:
        return "code" if "```" in actual else "code-missing"
    if expected.startswith("**Q:**"):
        return (
            "flashcard" if "**A:**" in actual or "A:" in actual else "flashcard-missing"
        )
    return "text"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", type=Path, required=True)
    ap.add_argument("--adapter", type=Path, default=None)
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--max-tokens", type=int, default=256)
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args()

    model, tokenizer = load(
        str(args.model),
        adapter_path=str(args.adapter) if args.adapter else None,
        trust_remote_code=True,
    )
    rows = []
    for line in args.data.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    rows = rows[: args.limit]

    results = []
    for i, row in enumerate(rows):
        messages = row["messages"]
        prompt = make_prompt(tokenizer, messages)
        try:
            answer = generate(
                model,
                tokenizer,
                prompt=prompt,
                max_tokens=args.max_tokens,
                verbose=False,
                sampler=greedy_sampler,
            )
        except Exception as exc:
            answer = f"[generation error: {exc}]"
        expected = messages[-1]["content"]
        results.append(
            {
                "index": i,
                "user": messages[1]["content"],
                "expected": expected,
                "answer": answer,
                "format": format_ok(expected, answer),
                "token_f1": token_f1(answer, expected),
            }
        )
        print(
            f"{i + 1}/{len(rows)} {results[-1]['format']} {answer[:90]!r}", flush=True
        )

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(results, indent=2), encoding="utf-8")
    counts = {}
    for r in results:
        counts[r["format"]] = counts.get(r["format"], 0) + 1
    print(f"\nformat counts: {counts}\nwrote {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
