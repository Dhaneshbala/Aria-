#!/bin/zsh
# Train the FLUX.2 Klein 4B LoRA at 256 px under the 10 GB RSS cap.
set -euo pipefail
ROOT="$HOME/Projects/ARIA/aria-2"
PY="$HOME/.aria_data/training/venv/bin/python"
CONFIG="${ARIA_FLUX_CONFIG:-$HOME/.aria_data/training/datasets/aria-flux-v1/train-flux-256.json}"
LOG="$HOME/.aria_data/training/runs/flux-aria-v1.log"

cd "$ROOT"
exec "$PY" backend/scripts/run_capped.py \
  --max-memory-gb 10 --log "$LOG" \
  -- "$HOME/.local/bin/mflux-train" \
       --model flux2-klein-4b --base-model flux2-klein-4b \
       --quantize 4 --low-ram --mlx-cache-limit-gb 10 \
       --config "$CONFIG"
