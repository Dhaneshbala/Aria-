"""
Image generation service — How top models do it, made local.

Top diffusion models (FLUX.1, SDXL, Sana) work by latent diffusion:
  text -> CLIP/T5 encoder -> latent noise -> iterative denoising (DiT/U-Net) -> VAE decode -> pixels.
ARIA doesn't run that 12B param model locally on 16GB (would OOM). Instead:

  PRIMARY:  Pollinations.ai — free, no GPU, no install. Remote FLUX/Sana diffusion,
            same architecture as top models, just hosted remotely. Returns real AI images.
  FALLBACK: Local FLUX.2 Klein 4B via mflux (optional, Apple Silicon), then
            Stable Diffusion A1111 (if the user has it running at 127.0.0.1:7860).

Pollinations is completely free, needs no API key, and uses FLUX/Sana models.
Local FLUX is for offline/rate-limit resilience and illustrations — precise
labelled diagrams stay on ARIA's deterministic SVG/diagram path.
"""

import asyncio
import base64
import logging
import os
import re
import tempfile
import urllib.parse
from pathlib import Path

import httpx

from services.retry import TRANSIENT_HTTP_RETRY

logger = logging.getLogger(__name__)

# ── Optional local FLUX.2 fallback ──────────────────────────────────────────
# mflux runs FLUX.2 Klein 4B (Q4) natively on Apple Silicon. It is a fallback,
# not the default: Pollinations is faster and needs no local RAM. The weights
# live in the Hugging Face cache, so an accidental request never starts a
# multi-gigabyte download.
_MFLUX_BIN = os.path.expanduser("~/.local/bin/mflux-generate-flux2")
_MFLUX_MODEL = "mflux-community/flux2-klein-4b-mflux-q4"
_MFLUX_BASE_MODEL = "flux2-klein-4b"
_MFLUX_LOCAL_DIR = os.path.expanduser("~/.aria_data/models/flux2-klein-4b-q4")
_MFLUX_CACHE = os.path.expanduser(
    "~/.cache/huggingface/hub/models--mflux-community--flux2-klein-4b-mflux-q4"
)
_MFLUX_TIMEOUT = 240.0
# The local directory must be complete before we treat it as usable. A
# half-downloaded model otherwise looks "ready" and stalls a fallback request
# for minutes before failing.
_MFLUX_REQUIRED = {
    "text_encoder/0.safetensors": 2135435237,
    "text_encoder/1.safetensors": 127582075,
    "transformer/0.safetensors": 2145323769,
    "transformer/1.safetensors": 34727728,
    "vae/0.safetensors": 165107888,
}


# ── Pollinations free tier (HTTP 402 FREE_LIMIT) ─────────────────────────────
# Failing on the first 402 was what made "make a flashcard image" (or any
# second image) come back as an error. Live measurements showed the advertised
# "Retry after Ns" is unreliable — a 35s hint opened after ~10s, while some
# windows needed a longer wait — so probe cheaply first, escalate on a repeat
# 402, and cap the total block.
_RATE_LIMIT_MAX_RETRIES = 3  # extra attempts after the first
_RATE_LIMIT_MAX_WAIT = 60.0  # total seconds we are willing to block
_RATE_LIMIT_DEFAULT_WAIT = 8.0  # when the body carries no explicit hint
# Probing beats trusting the hint: live measurements showed a "35s" hint that
# actually opened after 10s, and also windows that only opened after a longer
# wait. So the first retry is cheap and short, later ones escalate.
_RATE_LIMIT_WAIT_MARGIN = 5.0
_RATE_LIMIT_QUICK_WAIT_CAP = 20.0
_RATE_LIMIT_LATER_WAIT = 30.0
# Pollinations answers 503 while the window is still opening — retry that
# instead of aborting (only during recovery; a dead service must fail fast).
_RATE_LIMIT_RECOVERY_WAIT = 10.0
_RATE_LIMIT_WAIT_RE = re.compile(r"retry after\s+(\d+)", re.IGNORECASE)
_RATE_LIMIT_HINT_RE = re.compile(
    r"free_limit|rate.?limit|queue full|x402|every \d+ seconds", re.IGNORECASE
)


def _rate_limit_wait(response: httpx.Response) -> float | None:
    """Seconds Pollinations wants us to wait before the next free image.

    Returns None when the response is a normal failure (not a rate limit) —
    the caller must not sleep on those.
    """
    ct = response.headers.get("content-type", "")
    limited = response.status_code in (402, 429)
    if not limited and "application/json" not in ct:
        return None
    body = ""
    try:
        body = response.text or ""
    except Exception:
        body = ""
    if not limited and not _RATE_LIMIT_HINT_RE.search(body):
        return None  # some other JSON error — don't sleep on it
    # Pollinations says "Retry after 13s" in the body; Retry-After is the
    # standard header. Either beats guessing.
    hint = response.headers.get("retry-after", "")
    m = re.search(r"(\d+)", hint)
    if m:
        return float(m.group(1))
    m = _RATE_LIMIT_WAIT_RE.search(body)
    if m:
        return float(m.group(1))
    return _RATE_LIMIT_DEFAULT_WAIT


# ── Prompt shaping ────────────────────────────────────────────────────────────
# Diffusion quality lives in the prompt. Small deterministic shaping beats
# hoping the 4B model wrote a good one — photo vs illustration, canvas aspect,
# and a quality tail (never baked into the visible prompt text).
_STYLE_TAIL = ", sharp focus, high detail, no text, no watermark"


def shape_request(message: str) -> tuple[str, int, int]:
    """(diffusion prompt, width, height) from the raw user message."""
    m = (message or "").strip()
    low = m.lower()

    photo = bool(
        re.search(r"\b(photo|photograph|photorealistic|realistic|real[- ]life)\b", low)
    )
    portrait = bool(
        re.search(
            r"\b(portrait|tall|vertical|poster|phone (wallpaper|background))\b", low
        )
    )
    landscape = bool(
        re.search(r"\b(banner|wide|panorama|scenery|landscape|wallpaper)\b", low)
    )

    verb_clean = re.sub(
        r"^\s*(please\s+)?(draw|generate|create|paint|make|sketch|illustrate|give)\s+"
        r"(me\s+)?(an?\s+|the\s+|my\s+)?",
        "",
        m,
        flags=re.IGNORECASE,
    ).strip()
    verb_clean = re.sub(
        r"^\s*((wide|tall|big|simple|nice|cool)\s+)?(an?\s+|the\s+)?"
        r"(image|picture|illustration|poster|drawing|artwork|photo|banner|"
        r"visual|scenery)s?\s*(of|showing|about|from)?\s*",
        "",
        verb_clean,
        flags=re.IGNORECASE,
    ).strip()
    # Combined asks ("generate an image and flashcards", "poster with a quiz")
    # leave the other deliverable stuck to the prompt as "and flashcards".
    # Drop the leading conjunction so the image subject stays clean.
    verb_clean = re.sub(
        r"^(and|plus|with|along with|together with|as well as)\b\s*",
        "",
        verb_clean,
        flags=re.IGNORECASE,
    ).strip()
    _stop = {"a", "an", "the", "of", "for", "with", "and", "to", "my"}
    _words = verb_clean.split()
    # Keep the cleaned subject unless it is empty or a lone stop-word ("a",
    # "the", "and"…). "a volcano" is fine; bare "flashcards" is fine too.
    _usable = bool(_words) and not (len(_words) == 1 and _words[0].lower() in _stop)
    subject = (verb_clean if _usable else m)[:380].strip(" ,.")

    if photo:
        head = "photorealistic educational photo, natural lighting: "
        style = "documentary photography, realistic textures, shallow depth of field"
    else:
        head = "educational, child-friendly, colourful illustration: "
        style = "clean educational art style, vivid colours, friendly composition"
    prompt = f"{head}{subject}, {style}{_STYLE_TAIL}"

    if portrait and not landscape:
        width, height = 512, 688
    elif landscape and not portrait:
        width, height = 688, 512
    else:
        width, height = 576, 576
    return prompt, width, height


@TRANSIENT_HTTP_RETRY
async def _fetch_pollinations(client: httpx.AsyncClient, url: str) -> httpx.Response:
    """GET with retries on timeouts/disconnects/5xx. 402/429 rate-limit
    JSON is returned (not raised) so the caller falls back to local SD."""
    r = await client.get(url, follow_redirects=True)
    if r.status_code >= 500:
        raise httpx.HTTPStatusError(
            f"Pollinations server error {r.status_code}",
            request=r.request,
            response=r,
        )
    return r


class ImageGenService:
    #: "rate_limited" | "network" — why the last generate() gave up
    _last_error: str | None = None

    @staticmethod
    def _mflux_ready() -> bool:
        """True only when mflux and the complete FLUX.2 weights are installed."""
        if not os.path.isfile(_MFLUX_BIN):
            return False
        if os.path.isdir(_MFLUX_LOCAL_DIR):
            try:
                return all(
                    os.path.isfile(os.path.join(_MFLUX_LOCAL_DIR, rel))
                    and os.path.getsize(os.path.join(_MFLUX_LOCAL_DIR, rel)) == size
                    for rel, size in _MFLUX_REQUIRED.items()
                )
            except OSError:
                # A download replacing a shard can briefly race this check.
                return False
        return os.path.isdir(_MFLUX_CACHE)

    @staticmethod
    def _mflux_model() -> str:
        """Prefer the explicitly downloaded local copy over the HF cache."""
        return _MFLUX_LOCAL_DIR if os.path.isdir(_MFLUX_LOCAL_DIR) else _MFLUX_MODEL

    @staticmethod
    async def _unload_text_models() -> None:
        """Free Ollama's text models before local diffusion uses unified memory.

        This is best-effort: image generation must still work if Ollama is
        stopped or a model is already unloaded. Embedding models are left
        alone; they are small and memory retrieval may still need them.
        """
        try:
            # Runtime import: orchestrator already imports this module, so a
            # top-level import would be circular. Its ``ollama`` singleton is
            # the one the chat path actually uses.
            from services.orchestrator import ollama

            # Unload every resident generation model, not just the names in
            # today's config: a stale model from a previous chat can still hold
            # several GB. Embeddings are tiny and may still be needed.
            for model in await ollama.running_models():
                if "embed" in (model or "").lower():
                    continue
                try:
                    await ollama.unload_model(model)
                    logger.info("Unloaded %s before local image generation", model)
                except Exception:
                    pass
        except Exception as exc:
            logger.debug(
                "Could not unload text models before image generation: %s", exc
            )

    async def generate(
        self,
        prompt: str,
        negative: str = "",
        width: int = 512,
        height: int = 512,
        model: str = "flux",  # "flux" | "turbo" | "sana"
    ) -> dict:
        """
        Generate an image. Returns {"image": "data:image/...",
        "source": "pollinations"|"mflux"|"stable_diffusion"}.

        Pollinations is the default. Set IMAGE_GEN_BACKEND=mflux to run the
        local FLUX.2 Klein fallback first, or IMAGE_LOCAL_FALLBACK=1 to use it
        only when Pollinations is unreachable. A rate-limited Pollinations
        request still waits/retries first — local generation is too slow to
        make a 45-second free-tier window feel better.
        """
        self._last_error = None
        backend = (
            (os.environ.get("IMAGE_GEN_BACKEND") or "pollinations").strip().lower()
        )

        # Explicit local mode: try FLUX.2 before the network, then fall back.
        if backend == "mflux":
            result = await self._mflux(prompt, negative, width, height)
            if result:
                return {"image": result, "source": "mflux"}

        # Try Pollinations.ai (free, no GPU, no disk) — this IS diffusion (FLUX DiT)
        result = await self._pollinations(prompt, width, height, model)
        if result:
            return {"image": result, "source": "pollinations"}

        # Optional local FLUX.2 fallback. Skip it for rate limits: Pollinations
        # already waited, and local diffusion would add another minute.
        local_fallback = os.environ.get("IMAGE_LOCAL_FALLBACK", "").strip().lower()
        if (
            backend != "mflux"
            and local_fallback in {"1", "true", "yes", "on"}
            and self._last_error != "rate_limited"
        ):
            result = await self._mflux(prompt, negative, width, height)
            if result:
                return {"image": result, "source": "mflux"}

        # Try local Stable Diffusion (only if user has it running)
        result = await self._stable_diffusion(prompt, negative, width, height)
        if result:
            return {"image": result, "source": "stable_diffusion"}

        if self._last_error == "rate_limited":
            return {
                "error": (
                    "Pollinations' free tier allows one image every 45 seconds — "
                    "ARIA waited and retried, but the slot is still busy. "
                    "Try again in ~30 seconds."
                )
            }
        return {
            "error": (
                "Image generation unavailable — ARIA couldn't reach Pollinations.ai. "
                "Check the internet connection and try again."
            )
        }

    async def _pollinations(
        self, prompt: str, width: int, height: int, model: str
    ) -> str | None:
        """
        Pollinations.ai — free image generation via remote diffusion (FLUX/Sana).
        Same latent diffusion as top models, just hosted remotely.
        """
        try:
            # Safe, educational prefix — keeps ARIA kid-friendly
            safe_prompt = (
                f"educational, child-friendly, colourful illustration: {prompt}"
            )
            encoded = urllib.parse.quote(safe_prompt)

            # Pollinations direct image URL — supports flux, turbo, sana
            # enhance=true lets Pollinations refine prompt via LLM before diffusion
            url = (
                f"https://image.pollinations.ai/prompt/{encoded}"
                f"?width={width}&height={height}&model={model}"
                f"&nologo=true&enhance=true"
            )

            tries_left = _RATE_LIMIT_MAX_RETRIES
            waited = 0.0
            async with httpx.AsyncClient(timeout=60, follow_redirects=True) as client:
                while True:
                    try:
                        r = await _fetch_pollinations(client, url)
                    except httpx.HTTPStatusError:
                        # 503 while the free window is still opening. Only
                        # tolerate it mid-recovery: if the very first call is
                        # broken the service is down, fail fast instead.
                        retryable = (
                            self._last_error == "rate_limited"
                            and tries_left > 0
                            and waited + _RATE_LIMIT_RECOVERY_WAIT
                            <= _RATE_LIMIT_MAX_WAIT
                        )
                        if not retryable:
                            raise
                        tries_left -= 1
                        waited += _RATE_LIMIT_RECOVERY_WAIT
                        logger.info(
                            "Pollinations 5xx during rate-limit recovery — "
                            "waiting %.0fs then retrying (%.0fs waited)",
                            _RATE_LIMIT_RECOVERY_WAIT,
                            waited,
                        )
                        await asyncio.sleep(_RATE_LIMIT_RECOVERY_WAIT)
                        continue
                    ct = r.headers.get("content-type", "")
                    # Success: image/*
                    if r.status_code == 200 and ct.startswith("image/"):
                        b64 = base64.b64encode(r.content).decode()
                        mime = ct.split(";")[0] or "image/jpeg"
                        return f"data:{mime};base64,{b64}"
                    # Rate limit / x402 (free tier) — wait it out
                    wait = _rate_limit_wait(r)
                    if wait is not None:
                        if waited == 0:
                            # First retry: probe cheaply, hints are unreliable.
                            wait = min(
                                wait + _RATE_LIMIT_WAIT_MARGIN,
                                _RATE_LIMIT_QUICK_WAIT_CAP,
                            )
                        else:
                            # Repeat 402: the short probe did not open the
                            # window — escalate to a longer wait.
                            wait = _RATE_LIMIT_LATER_WAIT
                    if (
                        wait is not None
                        and tries_left > 0
                        and waited + wait <= _RATE_LIMIT_MAX_WAIT
                    ):
                        tries_left -= 1
                        waited += wait
                        self._last_error = "rate_limited"
                        logger.info(
                            "Pollinations rate-limited — waiting %.0fs before retry "
                            "(%.0fs waited, %d retries left)",
                            wait,
                            waited,
                            tries_left,
                        )
                        await asyncio.sleep(wait)
                        continue
                    if wait is not None:
                        self._last_error = "rate_limited"
                        logger.warning(
                            "Pollinations still rate-limited after waiting %.0fs",
                            waited,
                        )
                    else:
                        logger.warning(
                            "Pollinations returned %s: %s", r.status_code, r.text[:300]
                        )
                    return None
        except Exception as e:
            self._last_error = self._last_error or "network"
            logger.debug("Pollinations failed: %s", e)
        return None

    async def _mflux(
        self, prompt: str, negative: str, width: int, height: int
    ) -> str | None:
        """Run the local FLUX.2 Klein 4B model through the mflux CLI.

        Returns a data URL, or None when the model is missing, generation times
        out, or the process fails. Never downloads weights: first-run download
        is a deliberate install step, not something a chat request should
        trigger.
        """
        if not self._mflux_ready():
            return None

        # Local diffusion and a 4B/9B text model do not fit together on a
        # fanless 16 GB Mac. Free the text side only when we are actually
        # about to run FLUX locally.
        await self._unload_text_models()

        out_path: str | None = None
        try:
            fd, out_path = tempfile.mkstemp(suffix=".png")
            os.close(fd)
            os.unlink(out_path)  # mflux wants to create the file itself

            # FLUX.2 does not support --negative-prompt. Keep the positive
            # prompt safe and explicit, and never pass a negative prompt.
            safe_prompt = (
                f"educational, child-friendly, colourful, clean: {prompt}. "
                "No text, labels, watermarks, logos, gore or adult content."
            )
            cmd = [
                _MFLUX_BIN,
                "--model",
                self._mflux_model(),
                "--base-model",
                _MFLUX_BASE_MODEL,
                "--quantize",
                "4",
                "--prompt",
                safe_prompt,
                "--width",
                str(max(256, width)),
                "--height",
                str(max(256, height)),
                "--steps",
                "4",
                "--seed",
                "42",
                "--low-ram",
                "--mlx-cache-limit-gb",
                "10",
                "--output",
                out_path,
            ]
            lora = os.environ.get("ARIA_FLUX_LORA", "").strip()
            if lora and os.path.isfile(os.path.expanduser(lora)):
                cmd.extend(["--lora", os.path.expanduser(lora), "1.0"])

            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                _, stderr = await asyncio.wait_for(
                    proc.communicate(), timeout=_MFLUX_TIMEOUT
                )
            except TimeoutError:
                proc.kill()
                await proc.wait()
                logger.warning("Local FLUX.2 timed out after %.0fs", _MFLUX_TIMEOUT)
                return None
            except asyncio.CancelledError:
                # A cancelled job must not leave an orphaned diffusion process
                # holding several gigabytes of unified memory.
                proc.kill()
                await proc.wait()
                raise

            if proc.returncode != 0:
                detail = (stderr or b"").decode("utf-8", "replace")[-400:]
                logger.warning("Local FLUX.2 failed (%s): %s", proc.returncode, detail)
                return None
            if not os.path.exists(out_path):
                logger.warning("Local FLUX.2 finished without an output file")
                return None

            data = await asyncio.to_thread(Path(out_path).read_bytes)
            if not data:
                return None
            return "data:image/png;base64," + base64.b64encode(data).decode()
        except Exception as e:
            logger.debug("Local FLUX.2 failed: %s", e)
            return None
        finally:
            if out_path and os.path.exists(out_path):
                try:
                    os.unlink(out_path)
                except OSError:
                    pass

    async def _stable_diffusion(
        self, prompt: str, negative: str, width: int, height: int
    ) -> str | None:
        """Local Stable Diffusion (optional, user must have A1111 running at 127.0.0.1:7860)."""
        try:
            # Allow env override for SD URL
            import os

            sd_url = os.environ.get("SD_URL", "http://127.0.0.1:7860")
            payload = {
                "prompt": f"educational, child-friendly, colourful: {prompt}",
                "negative_prompt": f"nsfw, violent, adult, {negative}",
                "steps": 20,
                "width": width,
                "height": height,
                "cfg_scale": 7,
            }
            async with httpx.AsyncClient(timeout=90) as client:
                r = await client.post(f"{sd_url}/sdapi/v1/txt2img", json=payload)
                if r.status_code == 200:
                    images = r.json().get("images", [])
                    if images:
                        return f"data:image/png;base64,{images[0]}"
        except Exception as e:
            logger.debug("Local SD failed: %s", e)
        return None

    async def is_available(self) -> dict:
        """Check which image generation backends are available."""
        status = {
            "pollinations": False,
            "stable_diffusion": False,
            "mflux": self._mflux_ready(),
        }

        # Check Pollinations (needs internet) — HEAD is lighter than GET
        try:
            async with httpx.AsyncClient(timeout=8) as client:
                r = await client.get(
                    "https://image.pollinations.ai/", timeout=8, follow_redirects=True
                )
                # Pollinations returns HTML on root; 200 means reachable
                status["pollinations"] = r.status_code < 500
        except Exception:
            pass

        # Check local SD
        try:
            import os

            sd_url = os.environ.get("SD_URL", "http://127.0.0.1:7860")
            async with httpx.AsyncClient(timeout=3) as client:
                r = await client.get(f"{sd_url}/sdapi/v1/sd-models")
                status["stable_diffusion"] = r.status_code == 200
        except Exception:
            pass

        return status
