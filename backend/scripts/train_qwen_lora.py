#!/usr/bin/env python3
"""Run a memory-capped MLX LoRA training job for Qwen3.5-4B.

macOS has no cgroup, so this wrapper is the hard stop: it samples the
training process RSS and kills it before the configured budget is exceeded.
It also unloads Ollama generation models first so training is not competing
with a resident 4B/9B answerer.

Example:
  python scripts/train_qwen_lora.py --iters 20 --max-memory-gb 10
"""

from __future__ import annotations

import argparse
import atexit
import json
import os
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.request import Request, urlopen

HOME = Path.home()
DEFAULT_MODEL = HOME / ".aria_data/training/models/Qwen3.5-4B-4bit"
DEFAULT_DATA = HOME / ".aria_data/training/datasets/aria-image-v1"
DEFAULT_ADAPTER = HOME / ".aria_data/training/adapters/qwen35-4b-aria-image-lora"
RUNS = HOME / ".aria_data/training/runs"
TRAINING_PYTHON = HOME / ".aria_data/training/venv/bin/python"
LOCK = RUNS / ".qwen-train.lock"


def acquire_lock() -> bool:
    RUNS.mkdir(parents=True, exist_ok=True)
    if LOCK.exists():
        try:
            old = int(LOCK.read_text().strip())
            os.kill(old, 0)
        except (ValueError, ProcessLookupError, PermissionError):
            LOCK.unlink(missing_ok=True)
        else:
            print(
                f"another Qwen training is active (pid {old}); refusing to start",
                file=sys.stderr,
            )
            return False
    LOCK.write_text(str(os.getpid()), encoding="utf-8")
    atexit.register(lambda: LOCK.unlink(missing_ok=True))
    return True


def _ollama_unload_generation_models() -> None:
    try:
        with urlopen("http://127.0.0.1:11434/api/ps", timeout=3) as r:
            models = json.load(r).get("models", [])
    except Exception:
        return
    for m in models:
        name = m.get("name") or m.get("model")
        if not name or "embed" in name.lower():
            continue
        try:
            req = Request(
                "http://127.0.0.1:11434/api/generate",
                data=json.dumps({"model": name, "keep_alive": 0}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(req, timeout=10):
                pass
            print(f"unloaded Ollama model {name}", flush=True)
        except Exception:
            pass


def _rss_bytes(pid: int) -> int:
    try:
        out = subprocess.check_output(
            ["ps", "-o", "rss=", "-p", str(pid)], text=True
        ).strip()
        return int(out or 0) * 1024
    except Exception:
        return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", type=Path, default=DEFAULT_MODEL)
    ap.add_argument("--data", type=Path, default=DEFAULT_DATA)
    ap.add_argument("--adapter", type=Path, default=DEFAULT_ADAPTER)
    ap.add_argument("--iters", type=int, default=20)
    ap.add_argument("--batch-size", type=int, default=1)
    ap.add_argument("--max-seq-length", type=int, default=256)
    ap.add_argument("--num-layers", type=int, default=2)
    ap.add_argument("--learning-rate", type=float, default=1e-4)
    ap.add_argument("--max-memory-gb", type=float, default=10.0)
    ap.add_argument("--save-every", type=int, default=20)
    ap.add_argument("--mask-prompt", action="store_true")
    ap.add_argument("--resume-adapter-file", type=Path, default=None)
    args = ap.parse_args()

    if not (args.model / "config.json").exists():
        print(f"model not found: {args.model}", file=sys.stderr)
        return 2
    if not (args.data / "train.jsonl").exists():
        print(f"dataset not found: {args.data}", file=sys.stderr)
        return 2
    if not acquire_lock():
        return 4

    RUNS.mkdir(parents=True, exist_ok=True)
    args.adapter.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    log_path = RUNS / f"qwen-lora-{stamp}.log"

    _ollama_unload_generation_models()

    python = TRAINING_PYTHON if TRAINING_PYTHON.exists() else Path(sys.executable)
    cmd = [
        str(python),
        "-m",
        "mlx_lm",
        "lora",
        "--model",
        str(args.model),
        "--train",
        "--data",
        str(args.data),
        "--adapter-path",
        str(args.adapter),
        "--iters",
        str(args.iters),
        "--batch-size",
        str(args.batch_size),
        "--max-seq-length",
        str(args.max_seq_length),
        "--num-layers",
        str(args.num_layers),
        "--learning-rate",
        str(args.learning_rate),
        "--grad-checkpoint",
        "--save-every",
        str(args.save_every),
        "--steps-per-report",
        "1",
        "--val-batches",
        "1",
        "--trust-remote-code",
    ]
    if args.mask_prompt:
        cmd.append("--mask-prompt")
    if args.resume_adapter_file:
        cmd.extend(["--resume-adapter-file", str(args.resume_adapter_file)])
    print("RUN", " ".join(cmd), flush=True)
    print("LOG", log_path, flush=True)

    cap = int(args.max_memory_gb * 1024**3)
    with log_path.open("w", encoding="utf-8") as log:
        log.write(" ".join(cmd) + "\n")
        log.flush()
        proc = subprocess.Popen(
            cmd,
            stdout=log,
            stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
        )
        peak = 0
        try:
            while proc.poll() is None:
                rss = _rss_bytes(proc.pid)
                peak = max(peak, rss)
                if rss > cap:
                    print(
                        f"ABORT: RSS {rss / 1024**3:.2f} GiB > cap "
                        f"{args.max_memory_gb:.2f} GiB",
                        flush=True,
                    )
                    proc.send_signal(signal.SIGTERM)
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    return 3
                time.sleep(0.5)
        except KeyboardInterrupt:
            proc.send_signal(signal.SIGTERM)
            raise
        finally:
            print(f"peak RSS {peak / 1024**3:.2f} GiB", flush=True)

    print(f"exit {proc.returncode}; peak RSS {peak / 1024**3:.2f} GiB", flush=True)
    print(f"adapter {args.adapter}", flush=True)
    return proc.returncode or 0


if __name__ == "__main__":
    raise SystemExit(main())
