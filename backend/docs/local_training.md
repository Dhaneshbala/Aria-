# ARIA local model training

This is the reproducible record for the local Qwen3.5-4B and FLUX.2 Klein-4B
experiments on the 16 GB M4. The production memory limit is **10 GB**. The
9B answer model is inference-only; it cannot be trained in this budget.

## What is actually true

- Qwen3.5-4B-4bit is local at `~/.aria_data/training/models/Qwen3.5-4B-4bit`.
- The short-context Qwen LoRA used **4 layers, 320 max sequence length, batch
  1, gradient checkpointing and prompt masking** on the 900-row
  `aria-pool-v1-short` set. It stayed around 3.0-3.7 GiB RSS and completed 180
  iterations.
- The 2-layer/256 smoke configuration is the fallback; a 10-iteration smoke run
  peaked at **3.13 GiB RSS**.
- 1 layer at 384 tokens also completed. 2 layers at 320/384 and 1 layer at 512
  hit Metal `Insufficient Memory`, even though process RSS was low. RSS is not
  a complete proxy for unified GPU memory.
- FLUX.2 Klein-4B LoRA works at 256 px. A 512 px, 2-step smoke run completed
  with **1.43 GiB peak RSS**, but 512 px training is roughly 7.6x slower per
  step (about 89 s/step versus 11.7 s/step at 256 px), so the full run uses
  256 px.
- The held-out seed evaluation is small (7 examples). The 10-iteration smoke
  adapter moved token F1 from **0.222 to 0.237** and format success from
  **0.286 to 0.571**. This is a measured local improvement, not Claude/Gemini
  parity.
- The final 180-iteration adapter was evaluated on the 15-example balanced
  held-out set: token F1 **0.226 → 0.294** (+30% relative), strict format
  **13/15 → 13/15**. It fixed the flashcard format (`flashcard-missing` →
  `flashcard`) but regressed the simple labelled-circle request (SVG → a
  Python/matplotlib answer), so the net format change is zero. Results:
  `~/.aria_data/training/runs/eval-qwen-{base,adapter}.json` and
  `eval-qwen-compare.md`.

## Data pool

The raw research pool is at `~/.aria_data/training/pool` and is **10.016 GB**
on disk (see `MANIFEST.json`). It is deliberately larger than the SFT set;
`curate_pool.py` keeps complete, context-fitting rows only. The final curated
sets are 914 train / 50 valid / 57 test at 384 tokens, and 748 / 41 / 48 at
256 tokens. Main sources:

| Source | Use |
| --- | --- |
| `nlphuji/flickr30k` | real photographs and captions for FLUX |
| `starvector/svg-stack` | SVG structure |
| `xingxm/SVGX-SFT-1M` | SVG instruction/output pairs |
| `Nan-Do/code-search-net-python` | Python implementation pairs |
| `TokenBender/code_instructions_122k_alpaca_style` | code instructions |
| `Reubencf/webui-react-htmlcssjs-8740` | HTML/CSS layout descriptions |
| `starvector/svg-icons` | compact icon SVGs |
| `k-mktr/improved-flux-prompts`, `Aconexx/CivitAI-Flux-Prompts` | image prompt style |
| `dpeelen9/academic-flashcards`, `medalpaca/medical_meadow_medical_flashcards` | text flashcards |
| `jileklu/WebUI-COCO-876` | UI annotations |

Downloaded datasets remain subject to their own licences and terms. The pool
is for local research/training, not redistribution.

## Curate Qwen data

```bash
cd ~/Projects/ARIA/aria-2
ARIA_MAX_SEQ_TOKENS=256 ~/.aria_data/training/venv/bin/python \
  backend/scripts/curate_pool.py
```

`curate_pool.py` uses the Qwen tokenizer and rejects rows longer than the
training context, so the model never learns a truncated SVG or Python block.
Outputs:

- `~/.aria_data/training/datasets/aria-pool-v1/{train,valid,test}.jsonl`
- `~/.aria_data/training/datasets/aria-pool-v1/*.meta.jsonl`

## Train Qwen

```bash
cd ~/Projects/ARIA/aria-2
~/.aria_data/training/venv/bin/python backend/scripts/train_qwen_lora.py \
  --data ~/.aria_data/training/datasets/aria-pool-v1-short \
  --adapter ~/.aria_data/training/adapters/qwen35-4b-aria-pool-v1 \
  --iters 180 --num-layers 4 --max-seq-length 320 \
  --max-memory-gb 10 --learning-rate 0.0001 --save-every 60 --mask-prompt
```

The wrapper unloads Ollama generation models first and kills the trainer if
process RSS exceeds 10 GiB. It does not override MLX/Metal's own allocation
limit. The 4/320 run above is the one that completed; the 2/256 command remains
the conservative fallback.

## Evaluate Qwen

```bash
cd ~/Projects/ARIA/aria-2
./backend/scripts/eval_qwen_pool.sh   # base then adapter, 10 GB watchdog
```

That writes `~/.aria_data/training/runs/eval-qwen-{base,adapter}.json` and
`eval-qwen-compare.md` from the 15-example balanced held-out set. This is a
deterministic local check (token F1 plus format validity), not a frontier
judge.

## Serve Qwen with the adapter

Ollama cannot load this MLX safetensors LoRA directly. ARIA already has a
local OpenAI-compatible provider (`mlx`) that talks to `mlx_lm.server`:

```bash
# Terminal 1 — loads the 4-bit base + adapter, no cloud key needed
cd ~/Projects/ARIA/aria-2
./backend/scripts/serve_qwen_adapter.sh
# -> http://127.0.0.1:8081/v1
```

Point the generation slots at it, keeping the 9B hard slot and embeddings on
Ollama:

```json
{
  "model": "mlx:default_model",
  "reasoning_model": "mlx:default_model",
  "vision_model": "mlx:default_model",
  "coding_model": "mlx:default_model",
  "fast_model": "mlx:default_model",
  "hard_model": "qwen3.5:9b",
  "embedding_model": "qwen3-embedding:0.6b"
}
```

`default_model` is literal: the server maps that name to the model and adapter
it was started with. ARIA's `resolve_provider()` recognizes the `mlx:` prefix
and skips the cloud consent gate because the provider is local. The request
path was verified with a mock OpenAI response; do not run this server and a 9B
Ollama generation model at the same time — only one generation model fits in
the 10 GB budget. The current `~/.aria_data/config.json` still points at
Ollama until you make this switch explicitly.

## FLUX data and training

```bash
cd ~/Projects/ARIA/aria-2
ollama stop qwen3.5:4b 2>/dev/null || true
~/.aria_data/training/venv/bin/python backend/scripts/curate_flux_pool.py
~/.aria_data/training/venv/bin/python backend/scripts/prepare_flux_subset.py
caffeinate -dimsu ~/.aria_data/training/venv/bin/python backend/scripts/run_capped.py \
  --max-memory-gb 10 --log ~/.aria_data/training/runs/flux-aria-v1-120.log \
  -- ~/.local/bin/mflux-train \
  --config ~/.aria_data/training/datasets/aria-flux-v1-120/train-flux-120.json \
  --mlx-cache-limit-gb 6
```

Always run FLUX under `caffeinate -dimsu`. macOS sleep suspends an MLX step
mid-flight; the process survives but stops making progress and can sit in
`wait_for_capacity` on wake. An earlier step-6 “stall” was a sleep, not an
out-of-memory error.

FLUX also needs the GPU to itself. A resident Ollama 4B runner (~4 GB wired)
or a second mflux job can push the machine into swap; macOS then SIGKILLs the
trainer even though the Python RSS watchdog never fires. Unload Ollama first
and run only one diffusion job at a time.

The 119-image set is one epoch (119 optimizer steps) at 256 px, about 12 s per
step after the upfront latent/text encoding. The config uses a 6 GB MLX cache
limit rather than 10 GB: a 355-image/355-step attempt with a 10 GB cache limit
stalled indefinitely in MLX `wait_for_capacity` at step 6 and saved no
checkpoint. Keep the cache limit below the macOS GPU wired limit.

FLUX is trained only for unlabelled concept illustrations. Labelled and
technical diagrams stay deterministic SVG/Mermaid. The prompt for generated
concept images says "no text, no letters, no numbers, no captions"; FLUX.2 has
no reliable negative-prompt workflow here.

## Known limits

- 9B training at 10 GB is not possible.
- Ollama cannot load the MLX LoRA directly. Use `serve_qwen_adapter.sh` plus
  the `mlx:default_model` provider route; see “Serve Qwen with the adapter”.
- Full FLUX 512 px training is too slow for the current machine; 512 px
  inference is tested, 256 px training is the practical setting.
- No result here is claimed to match Claude or Gemini.
