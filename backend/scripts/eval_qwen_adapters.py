#!/usr/bin/env python3
"""Measure base vs LoRA on the held-out ARIA chat set.

This is a local, deterministic format/keyword/token-F1 check. It is not a
frontier-model judge and must not be presented as one.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import mlx.core as mx
from mlx_lm import generate, load


def normalise(text: str) -> list[str]:
    return re.findall(r"[a-z0-9_]+", text.lower())


def token_f1(pred: str, ref: str) -> float:
    p = normalise(pred)
    r = normalise(ref)
    if not p or not r:
        return 0.0
    from collections import Counter

    common = Counter(p) & Counter(r)
    overlap = sum(common.values())
    if overlap == 0:
        return 0.0
    precision = overlap / len(p)
    recall = overlap / len(r)
    return 2 * precision * recall / (precision + recall)


def format_ok(pred: str, ref: str) -> bool:
    low = pred.lower()
    if "<svg" in ref.lower():
        return "<svg" in low and "</svg>" in low
    if "```mermaid" in ref.lower() or ref.lower().startswith(("graph ", "flowchart ")):
        return "graph " in low or "flowchart " in low
    if "```python" in ref.lower() or "def " in ref:
        match = re.search(r"```python\s*(.*?)```", pred, re.DOTALL)
        code = match.group(1) if match else pred
        try:
            compile(code, "<aria-eval>", "exec")
            return True
        except SyntaxError:
            return False
    return True


def evaluate(
    model_path: Path, test_path: Path, adapter: Path | None, max_tokens: int
) -> dict:
    model, tokenizer = load(
        str(model_path), adapter_path=str(adapter) if adapter else None
    )
    rows = [
        json.loads(line)
        for line in test_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    out = []
    for row in rows:
        messages = row.get("messages") or []
        if len(messages) < 3:
            continue
        prompt = tokenizer.apply_chat_template(
            messages[:-1],
            add_generation_prompt=True,
            enable_thinking=False,
            return_dict=False,
        )
        pred = generate(
            model,
            tokenizer,
            prompt=prompt,
            max_tokens=max_tokens,
            verbose=False,
        )
        ref = messages[-1].get("content", "")
        out.append(
            {
                "user": messages[-2].get("content", ""),
                "reference": ref,
                "prediction": pred,
                "token_f1": token_f1(pred, ref),
                "format_ok": format_ok(pred, ref),
            }
        )
    del model
    mx.clear_cache()
    count = len(out)
    return {
        "adapter": str(adapter) if adapter else None,
        "count": count,
        "mean_token_f1": sum(x["token_f1"] for x in out) / max(1, count),
        "format_ok_rate": sum(x["format_ok"] for x in out) / max(1, count),
        "rows": out,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--model",
        type=Path,
        default=Path.home() / ".aria_data/training/models/Qwen3.5-4B-4bit",
    )
    ap.add_argument(
        "--test",
        type=Path,
        default=Path.home() / ".aria_data/training/datasets/aria-pool-v1/test.jsonl",
    )
    ap.add_argument(
        "--adapter",
        type=Path,
        default=Path.home() / ".aria_data/training/adapters/qwen35-4b-aria-lora",
    )
    ap.add_argument(
        "--out", type=Path, default=Path.home() / ".aria_data/training/runs/qwen-eval"
    )
    ap.add_argument("--max-tokens", type=int, default=192)
    args = ap.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    base = evaluate(args.model, args.test, None, args.max_tokens)
    (args.out / "base.json").write_text(json.dumps(base, indent=2), encoding="utf-8")
    print(
        f"base: n={base['count']} f1={base['mean_token_f1']:.3f} format={base['format_ok_rate']:.3f}"
    )

    if args.adapter.exists():
        tuned = evaluate(args.model, args.test, args.adapter, args.max_tokens)
        (args.out / "adapter.json").write_text(
            json.dumps(tuned, indent=2), encoding="utf-8"
        )
        print(
            f"adapter: n={tuned['count']} f1={tuned['mean_token_f1']:.3f} format={tuned['format_ok_rate']:.3f}"
        )
    else:
        print(f"adapter missing: {args.adapter}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
