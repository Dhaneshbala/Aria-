#!/bin/zsh
# Base-vs-adapter held-out format check, under the same 10 GB RSS cap.
set -euo pipefail

ROOT="$HOME/Projects/ARIA/aria-2"
PY="$HOME/.aria_data/training/venv/bin/python"
DATA="$HOME/.aria_data/training/datasets/aria-pool-v1-short/eval-balanced.jsonl"
MODEL="$HOME/.aria_data/training/models/Qwen3.5-4B-4bit"
ADAPTER="$HOME/.aria_data/training/adapters/qwen35-4b-aria-pool-v1"
RUNS="$HOME/.aria_data/training/runs"

cd "$ROOT"
"$PY" backend/scripts/run_capped.py \
  --max-memory-gb 10 --log "$RUNS/eval-qwen-base.log" \
  -- "$PY" backend/scripts/eval_qwen_adapter.py \
       --model "$MODEL" --data "$DATA" --max-tokens 256 \
       --output "$RUNS/eval-qwen-base.json"

"$PY" backend/scripts/run_capped.py \
  --max-memory-gb 10 --log "$RUNS/eval-qwen-adapter.log" \
  -- "$PY" backend/scripts/eval_qwen_adapter.py \
       --model "$MODEL" --adapter "$ADAPTER" --data "$DATA" \
       --max-tokens 256 --output "$RUNS/eval-qwen-adapter.json"

"$PY" backend/scripts/compare_eval.py \
  "$RUNS/eval-qwen-base.json" "$RUNS/eval-qwen-adapter.json" \
  --output "$RUNS/eval-qwen-compare.md"
