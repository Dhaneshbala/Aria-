#!/usr/bin/env python3
"""Run a training command with a hard RSS watchdog (macOS has no cgroup)."""

from __future__ import annotations

import argparse
import signal
import subprocess
import time
from pathlib import Path


def rss_bytes(pid: int) -> int:
    try:
        out = subprocess.check_output(
            ["ps", "-o", "rss=", "-p", str(pid)], text=True
        ).strip()
        return int(out or 0) * 1024
    except Exception:
        return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-memory-gb", type=float, default=10.0)
    ap.add_argument("--log", type=Path, required=True)
    ap.add_argument("command", nargs=argparse.REMAINDER)
    args = ap.parse_args()
    cmd = args.command
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        ap.error("missing command after --")

    args.log.parent.mkdir(parents=True, exist_ok=True)
    cap = int(args.max_memory_gb * 1024**3)
    with args.log.open("w", encoding="utf-8") as log:
        proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT)
        peak = 0
        while proc.poll() is None:
            rss = rss_bytes(proc.pid)
            peak = max(peak, rss)
            if rss > cap:
                print(
                    f"ABORT: RSS {rss / 1024**3:.2f} GiB > cap "
                    f"{args.max_memory_gb:.2f} GiB",
                    flush=True,
                )
                proc.send_signal(signal.SIGTERM)
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                print(f"peak RSS {peak / 1024**3:.2f} GiB", flush=True)
                return 3
            time.sleep(0.5)
        print(f"exit {proc.returncode}; peak RSS {peak / 1024**3:.2f} GiB", flush=True)
        print(f"log {args.log}", flush=True)
        return proc.returncode or 0


if __name__ == "__main__":
    raise SystemExit(main())
