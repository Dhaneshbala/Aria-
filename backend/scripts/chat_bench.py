#!/usr/bin/env python3
"""
chat_bench.py — tiny head-to-head benchmark for ARIA backup models.

Runs the same four Year-9-style tasks against every model you name and
prints timing (tokens/sec) plus simple auto-checks, so backup choice is
a measurement, not a vibe. Uses the LOCAL Ollama API only (no internet
needed — works on any network, including the school one).

Usage:
  python3 scripts/chat_bench.py qwen3.5:9b nemotron-3-nano:4b phi4-mini qwen3.5:4b

Results append to scripts/.bench/<model>.<date>.json — the scorecard of
which small model actually beats the incumbent.
"""

import json
import os
import sys
import time
from datetime import UTC, datetime

import httpx

OLLAMA = "http://127.0.0.1:11434/api/chat"

TASKS = [
    {
        "id": "math",
        "ask": "A right triangle has legs 6 cm and 8 cm. What is the length of the hypotenuse? Explain in two short sentences.",
        "check_any": ["10"],
    },
    {
        "id": "explain",
        "ask": "Explain what the slope means in the line y = 2x + 3, in two short sentences, for a student in Year 9.",
        "check_any": [],
    },
    {
        "id": "code",
        "ask": "Write and show a Python function is_palindrome(s) that ignores case and spaces. Show the full function definition in your answer. One sentence on how it works.",
        "check_any": ["def is_palindrome"],
    },
    {
        "id": "word",
        "ask": "I have $40 and lunch costs $6.50 each day. For how many full days can I buy lunch, and what is left over? Show the thinking briefly.",
        "check_any": ["6"],
    },
]

SYSTEM = "You are a helpful British school tutor. Be accurate and concise."
NUM_PREDICT = 280


def run_one(model: str, ask: str) -> dict:
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": ask},
        ],
        "stream": False,
        "think": False,
        "options": {"temperature": 0, "num_predict": NUM_PREDICT},
    }
    t0 = time.time()
    r = httpx.post(OLLAMA, json=body, timeout=300)
    wall = time.time() - t0
    r.raise_for_status()
    d = r.json()
    eval_count = d.get("eval_count", 0) or 0
    eval_dur = d.get("eval_duration", 0) or 0
    tps = (eval_count / (eval_dur / 1e9)) if eval_dur else 0
    return {
        "text": d.get("message", {}).get("content", "").strip(),
        "wall_s": round(wall, 2),
        "tokens": eval_count,
        "tok_per_s": round(tps, 1),
    }


def score_model(model: str) -> dict:
    print(f"\n================ {model} ================")
    out = {"model": model, "tasks": [], "ts": datetime.now(UTC).isoformat()}
    passed = 0
    for t in TASKS:
        try:
            res = run_one(model, t["ask"])
        except Exception as e:  # model missing, ollama down...
            print(f"  {t['id']:<7} FAILED — {type(e).__name__}: {str(e)[:110]}")
            out["tasks"].append({"id": t["id"], "error": str(e)[:200]})
            continue
        text = res["text"]
        ok = all(needle.lower() in text.lower() for needle in t["check_any"])
        passed += ok
        preview = " ".join(text.split())[:120]
        marks = "✓" if ok else ("–" if not t["check_any"] else "✗")
        print(
            f"  {t['id']:<7} {marks} {res['wall_s']:>5.1f}s {res['tok_per_s']:>5.1f} tok/s | {preview}"
        )
        out["tasks"].append({"id": t["id"], "ok": ok, **res})
    n_ok = len([t for t in out["tasks"] if not t.get("error")])
    out["checks_passed"] = passed
    out["tasks_ran"] = n_ok
    if n_ok:
        speeds = [t["tok_per_s"] for t in out["tasks"] if not t.get("error")]
        out["avg_tok_per_s"] = round(sum(speeds) / len(speeds), 1)
        print(
            f"  SUMMARY: {passed}/{len(TASKS)} checks · avg {out['avg_tok_per_s']} tok/s"
        )
    else:
        out["avg_tok_per_s"] = None
        print("  SUMMARY: no tasks ran (is ollama up? is the model installed?)")
    return out


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    savedir = os.path.join(os.path.dirname(__file__), ".bench")
    os.makedirs(savedir, exist_ok=True)
    results = []
    for m in sys.argv[1:]:
        results.append(score_model(m))
    stamp = datetime.now(UTC).strftime("%Y%m%d")
    path = os.path.join(savedir, f"bench.{stamp}.json")
    mode = "a" if os.path.exists(path) else "w"
    with open(path, mode) as f:
        f.write(json.dumps({"results": results}, indent=2))
    print(f"\nsaved → {path}")
