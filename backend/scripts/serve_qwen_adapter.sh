#!/bin/zsh
# Serve the local Qwen3.5-4B LoRA adapter over an OpenAI-compatible API.
#
# ARIA still defaults to Ollama. This server is for evaluating the adapter or
# for pointing an OpenAI-compatible client at it without fusing/quantizing the
# weights. Keep it inside the same 10 GB memory budget as Ollama; do not run a
# 9B Ollama model at the same time.
set -euo pipefail

MODEL="${ARIA_QWEN_MODEL:-$HOME/.aria_data/training/models/Qwen3.5-4B-4bit}"
ADAPTER="${ARIA_QWEN_ADAPTER:-$HOME/.aria_data/training/adapters/qwen35-4b-aria-pool-v1}"
PORT="${ARIA_MLX_PORT:-8081}"

exec "$HOME/.aria_data/training/venv/bin/python" -m mlx_lm server \
  --model "$MODEL" \
  --adapter-path "$ADAPTER" \
  --host 127.0.0.1 \
  --port "$PORT" \
  --trust-remote-code \
  --max-tokens 512 \
  --temp 0.7 \
  --chat-template-args '{"enable_thinking": false}'
