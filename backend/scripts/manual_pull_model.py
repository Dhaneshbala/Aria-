#!/usr/bin/env python3
"""
manual_pull_model.py — pull an Ollama model manually with curl.

Normally `ollama pull` does this itself. On some school/intranet networks
(with an HTTPS-inspecting filter like Zscaler), the filter allows generic
HTTP clients (curl) but rejects the Ollama client's requests with 401/403,
so `ollama pull fails even though the model is legitimately reachable.
This script fetches the *same* manifest and layers via curl, then verifies
every downloaded blob against its declared sha256 and size — so no filter
interference (or any other tampering) can go unnoticed:

  1. GET https://registry.ollama.ai/v2/library/<name>/manifests/<tag> (JSON)
  2. for each layer: download blob to ~/.ollama/models/blobs/sha256-<hex>
     - refuses text/html responses (a filter block page) and stops
     - verifies size and sha256 against the manifest
  3. writes the manifest file under ~/.ollama/models/manifests, mirroring
     the layout of an existing model (tolerates .ai / .io variants)

Usage:
  python3 scripts/manual_pull_model.py qwen3.5:4b [phi4-mini ...]

Existing blobs are skipped (resumable). Run `ollama list` afterwards.
"""

import hashlib
import json
import os
import subprocess
import sys
import time

REGISTRY = "registry.ollama.ai"
MODELS_ROOT = os.path.expanduser("~/.ollama/models")
BLOB_DIR = os.path.join(MODELS_ROOT, "blobs")
MANIFEST_DIRS = [
    os.path.join(MODELS_ROOT, "manifests", REGISTRY),
    os.path.join(MODELS_ROOT, "manifests", "registry.ollama.io"),
]

UA_TIMEOUT = 15


def curl_stream(url: str, to_file: str) -> tuple[str, int]:
    """Stream a download straight to disk (no GBs in RAM). Returns (ctype, status)."""
    hdrs = to_file + ".hdr"
    p = subprocess.run(
        ["curl", "-sS", "-L", "-m", "900", "-D", hdrs, "-o", to_file, url],
        capture_output=True,
        check=False,
    )
    ctype, status = "", 0
    try:
        with open(hdrs, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().split("\r\n")
        for line in lines:
            if line.startswith("HTTP/") and " " in line:
                try:
                    status = int(line.split(" ")[1])
                except ValueError:
                    pass
            ct = line.lower().split("content-type:")
            if len(ct) == 2:
                ctype = ct[1].strip().split(";")[0]
    finally:
        try:
            os.remove(hdrs)
        except OSError:
            pass
    if p.returncode not in (0, 18):  # 18 = partial transfer OK-ish, still checked below
        print(
            f"  curl error rc={p.returncode}: {p.stderr.decode('utf-8', 'replace')[:200]}"
        )
    return ctype, status


def manifest_url(model: str) -> str:
    name, _, tag = model.partition(":")
    return f"https://{REGISTRY}/v2/library/{name}/manifests/{tag or 'latest'}"


def blob_url(model: str, digest: str) -> str:
    name = model.split(":")[0]
    return f"https://{REGISTRY}/v2/library/{name}/blobs/{digest}"


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def pull(model: str) -> bool:
    name, _, tag = model.partition(":")
    tag = tag or "latest"
    print(f"\n=== {model} ===")
    tmp = BLOB_DIR + ".manifest.tmp"
    os.makedirs(BLOB_DIR, exist_ok=True)
    ctype, status = curl_stream(manifest_url(model), tmp)
    if os.path.exists(tmp):
        with open(tmp, "rb") as fh:
            body = fh.read()
    else:
        body = b""
    try:
        os.remove(tmp)
    except OSError:
        pass
    if status != 200 or ctype.startswith("text/html"):
        print(f"  manifest refused: HTTP {status} content-type={ctype!r} — not pulling")
        return False
    try:
        m = json.loads(body)
    except json.JSONDecodeError:
        print("  manifest was not JSON — refusing")
        return False

    layers = [(m.get("config") or {})] + list(m.get("layers") or [])
    layers = [l for l in layers if l.get("digest")]
    total = sum(l.get("size", 0) for l in layers)
    print(f"  {len(layers)} layers, {total / 1e9:.2f} GB total")

    for i, layer in enumerate(layers, 1):
        digest = layer["digest"]
        want_size = layer.get("size", 0)
        hexdigest = digest.split(":", 1)[1]
        blob = os.path.join(BLOB_DIR, f"sha256-{hexdigest}")
        mb = want_size / 1e6

        if os.path.exists(blob):
            got = os.path.getsize(blob)
            if want_size and got == want_size:
                print(f"  [{i}/{len(layers)}] have {mb:.1f} MB (cached)")
                continue
            os.remove(blob)  # partial/corrupt — redownload

        print(f"  [{i}/{len(layers)}] {mb:,.1f} MB downloading...", flush=True)
        t0 = time.time()
        part = blob + ".part"
        ctype, status = curl_stream(blob_url(model, digest), part)
        dt = time.time() - t0
        if ctype.startswith("text/html"):
            print(f"  BLOCKED by network filter (HTML block page) — stopping {name}.")
            print("  Pull this model on an unrestricted network (e.g. home Wi-Fi).")
            try:
                os.remove(part)
            except OSError:
                pass
            return False
        got_size = os.path.getsize(part) if os.path.exists(part) else 0
        if status != 200 or (want_size and got_size != want_size):
            print(
                f"  size mismatch: got {got_size} want {want_size} (HTTP {status}) — aborting"
            )
            try:
                os.remove(part)
            except OSError:
                pass
            return False
        got_hex = sha256_file(part)
        if got_hex != hexdigest:
            print("  SHA256 MISMATCH — download corrupted (or tampered); aborting")
            try:
                os.remove(part)
            except OSError:
                pass
            return False
        os.replace(part, blob)
        speed = mb / dt / 1.024 if dt > 0 else 0
        print(f"    verified sha256 + size ✓ ({speed:.1f} MB/s)")

    # write manifest file(s), mirroring existing layout
    written = 0
    for mdir in MANIFEST_DIRS:
        path = os.path.join(mdir, "library", name)
        try:
            target = os.path.join(path, tag)
            if os.path.exists(os.path.join(path, "latest")) and tag == "latest":
                with open(os.path.join(path, "latest")) as fh:
                    have = fh.read()
                if have == body:
                    continue
            os.makedirs(path, exist_ok=True)
            tmp = target + ".part"
            with open(tmp, "wb") as f:
                f.write(body)
            os.replace(tmp, target)
            written += 1
        except OSError as e:
            if "Read-only" not in str(e) and "Permission" not in str(e):
                print(f"  manifest write: {e}")
    print(f"  manifest written to {written} location(s) ✓")
    return True


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    for m in sys.argv[1:]:
        pull(m)
    print("\n--- ollama list ---")
    subprocess.run(["ollama", "list"], check=False)
