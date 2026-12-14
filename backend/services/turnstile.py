"""Cloudflare Turnstile verification for public registration.

The online instance is the only place this service does real work: it is
enabled only when ``TURNSTILE_SECRET_KEY`` is set, so local mode keeps its
exact pre-existing sign-up behaviour (no widget, no token, no outbound
call).

Verification uses Cloudflare's documented siteverify endpoint with a 10
second timeout. Failures are deliberately split in two:

- an invalid/expired/missing token → ``False`` (the request is rejected), and
- a network/upstream problem → :class:`TurnstileUnavailable`, which the
  router turns into a clear 503. We fail closed: never silently accept a
  sign-up we could not verify.
"""

from __future__ import annotations

import logging
import os

import httpx

logger = logging.getLogger(__name__)

SITEVERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
_TIMEOUT_SECONDS = 10.0


class TurnstileUnavailable(RuntimeError):
    """The verification service could not be reached or answered badly."""


def secret_key() -> str:
    return os.environ.get("TURNSTILE_SECRET_KEY", "").strip()


def site_key() -> str:
    return os.environ.get("TURNSTILE_SITE_KEY", "").strip()


def enabled() -> bool:
    """Turnstile is active exactly when a secret is configured."""
    return bool(secret_key())


def configured() -> bool:
    """Both halves are present: the widget key and the server secret."""
    return bool(site_key() and secret_key())


def widget_site_key() -> str:
    """The public site key the login page may render.

    The site key is not a secret. It is returned whenever it is configured,
    independently of the server secret, so a half-configured deployment is
    visible in the browser rather than mysteriously missing its widget. The
    launcher refuses that half-configuration for open public registration.
    """
    return site_key()


async def verify(token: str, remote_ip: str | None = None) -> bool:
    """Verify a Turnstile response token with Cloudflare.

    Returns ``True`` for a verified human, ``False`` for a missing or
    rejected token (the caller should answer 4xx), and raises
    :class:`TurnstileUnavailable` when verification could not be completed
    (the caller should answer 503 — fail closed).
    """
    if not enabled():
        # Local/offline mode and accounts mode without bot protection.
        return True

    token = (token or "").strip()
    if not token:
        return False

    payload = {"secret": secret_key(), "response": token}
    if remote_ip:
        payload["remoteip"] = remote_ip

    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS) as client:
            response = await client.post(SITEVERIFY_URL, data=payload)
    except httpx.HTTPError as e:
        logger.warning("Turnstile siteverify request failed: %s", e)
        raise TurnstileUnavailable("Turnstile siteverify request failed") from e

    if response.status_code != 200:
        logger.warning("Turnstile siteverify returned HTTP %s", response.status_code)
        raise TurnstileUnavailable(
            f"Turnstile siteverify returned HTTP {response.status_code}"
        )

    try:
        body = response.json()
    except ValueError as e:
        logger.warning("Turnstile siteverify returned non-JSON content")
        raise TurnstileUnavailable("Turnstile siteverify returned non-JSON") from e
    if not isinstance(body, dict):
        logger.warning("Turnstile siteverify returned an unexpected JSON shape")
        raise TurnstileUnavailable("Turnstile siteverify returned an unexpected shape")

    if body.get("success") is not True:
        logger.info(
            "Turnstile rejected a signup token (codes=%s)",
            body.get("error-codes"),
        )
        return False
    return True
