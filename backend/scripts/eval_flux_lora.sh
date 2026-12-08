#!/bin/zsh
# Small qualitative base-vs-LoRA FLUX comparison at 512 px, 4 steps.
set -euo pipefail

MFLUX="$HOME/.local/bin/mflux-generate-flux2"
MODEL="$HOME/.aria_data/models/flux2-klein-4b-q4"
ADAPTER="${ARIA_FLUX_LORA:-$HOME/.aria_data/training/adapters/flux-aria-v1.safetensors}"
OUT="$HOME/.aria_data/training/runs/flux-eval"
mkdir -p "$OUT"

PROMPT1="An unlabelled educational concept illustration of photosynthesis in a leaf cross-section, clean flat vector style, soft green light, no text or labels."
PROMPT2="An unlabelled educational concept illustration of the water cycle over a mountain landscape, clean flat vector style, no text or labels."

run_one() {
  local name="$1" prompt="$2"
  "$MFLUX" --model "$MODEL" --base-model flux2-klein-4b --quantize 4 \
    --low-ram --mlx-cache-limit-gb 10 \
    --prompt "$prompt" --width 512 --height 512 --steps 4 --seed 42 \
    --output "$OUT/$name-base.png"
  "$MFLUX" --model "$MODEL" --base-model flux2-klein-4b --quantize 4 \
    --low-ram --mlx-cache-limit-gb 10 \
    --prompt "$prompt" --width 512 --height 512 --steps 4 --seed 42 \
    --lora "$ADAPTER" 1.0 --output "$OUT/$name-lora.png"
}

run_one concept-a "$PROMPT1"
run_one concept-b "$PROMPT2"
ls -lh "$OUT"
