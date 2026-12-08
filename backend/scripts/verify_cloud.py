"""Live end-to-end cloud provider check (manual ops script, not a test).

Walks the exact path ARIA's backend uses for a cloud chat request:
UI-entered secrets (secrets.json) → settings → consent gate → vendor
adapter → POST chat/completions → parsed reply.

Usage (from backend/):
  ../.venv/bin/python scripts/verify_cloud.py
  ../.venv/bin/python scripts/verify_cloud.py --model google:gemma-4-26b-a4b-it
  ../.venv/bin/python scripts/verify_cloud.py --openrouter   # same as default

Prints vendor, base URL, model, masked key tail, latency, token usage and
the reply. NEVER prints the key. Exit 0 = success.
"""

import argparse
import asyncio
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _masked(key: str) -> str:
    return ("***" + key[-4:]) if len(key) >= 4 else ("***" if key else "")


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--model",
        default="openrouter:google/gemma-4-26b-a4b-it:free",
        help="Model string exactly as ARIA understands it (vendor-prefixed).",
    )
    ap.add_argument("--prompt", default="Reply with exactly: OK")
    ap.add_argument("--max-tokens", type=int, default=16)
    args = ap.parse_args()

    from config.settings import settings
    from services import ai_providers, secrets_store

    # Same merge the backend does at startup — proves what the UI saved.
    secrets_store.apply_to_settings()
    consent = bool(getattr(settings, "aria_cloud_consent", False))
    vendor, model_id = ai_providers.resolve_provider(args.model)

    print(f"model string : {args.model}")
    print(f"resolved     : vendor={vendor or 'ollama'}  model={model_id}")
    print(f"consent      : {'ON' if consent else 'OFF'}")
    if vendor not in ai_providers.OPENAI_COMPAT_PROVIDERS and vendor != "anthropic":
        print(
            f"FAIL: '{args.model}' is not a cloud provider string. "
            "Use e.g. openrouter:google/gemma-4-26b-a4b-it:free"
        )
        return 1

    if vendor == "anthropic":
        key_field = "anthropic_api_key"
        provider = ai_providers.AnthropicProvider()
        base = getattr(provider, "_base", "https://api.anthropic.com")
    else:
        key_field = ai_providers.OPENAI_COMPAT_PROVIDERS[vendor]["key"]
        provider = ai_providers.OpenAICompatProvider(vendor=vendor)
        base = provider._base
    key = str(getattr(settings, key_field, "") or "")

    print(f"base url     : {base}")
    print(f"key          : {_masked(key)} ({key_field})")
    if not consent:
        print(
            "FAIL: cloud consent is OFF — flip the Cloud consent toggle in Admin → AI Provider Keys."
        )
        return 1
    if not key:
        print(
            f"FAIL: no key stored ({key_field}) — paste it in Admin → AI Provider Keys (live, no restart)."
        )
        return 1

    started = time.monotonic()
    try:
        reply = await provider.complete(
            model_id,
            args.prompt,
            system="You are a connectivity test.",
            max_tokens=args.max_tokens,
            timeout=60,
        )
    except Exception as e:
        print(f"FAIL after {time.monotonic() - started:.1f}s: {type(e).__name__}: {e}")
        print(
            "(error bodies never echo credentials — safe to share with debugging help)"
        )
        return 1

    dt = time.monotonic() - started
    print(f"reply ({dt:.1f}s): {reply!r}")
    print("SUCCESS — vendor reachable with this key; ARIA can route cloud models now.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
