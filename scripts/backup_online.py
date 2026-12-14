#!/usr/bin/env python3
"""CLI wrapper for the offline online-instance backup."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from services.online_backup import create_backup


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Back up the separate ARIA online instance"
    )
    parser.add_argument(
        "--data-dir",
        default=str(Path.home() / ".aria_data_online"),
        help="online data directory (default: ~/.aria_data_online)",
    )
    parser.add_argument(
        "--backup-dir",
        default=str(Path.home() / ".aria_backups" / "online"),
        help="private backup output directory",
    )
    parser.add_argument("--keep", type=int, default=10, help="archives to retain")
    args = parser.parse_args()
    try:
        result = create_backup(args.data_dir, args.backup_dir, keep=args.keep)
    except (OSError, ValueError, sqlite3.Error) as exc:  # type: ignore[name-defined]
        print(f"backup failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
