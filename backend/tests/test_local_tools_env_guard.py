"""Environment-profile hard stops for local tools.

The online/tunnel profile sets ``ARIA_LOCAL_TOOLS=0`` (plus the specific
computer flags). Tunneled requests can appear to come from loopback, so these
tests prove the environment gate blocks actions even when config says enabled.
"""

from __future__ import annotations

import pytest

from services import computer_service, computer_use_service

_ENV_NAMES = (
    "ARIA_LOCAL_TOOLS",
    "ARIA_COMPUTER_DISABLED",
    "ARIA_COMPUTER_USE_DISABLED",
)


@pytest.fixture(autouse=True)
def _clear_env(monkeypatch):
    for name in _ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def _blocked_calls():
    cfg = {}
    return [
        lambda: computer_service.screenshot(cfg),
        lambda: computer_service.system_status(cfg),
        lambda: computer_service.list_dir(".", cfg),
        lambda: computer_service.read_file("notes.txt", cfg),
        lambda: computer_service.open_path("https://example.com", cfg),
        lambda: computer_service.browser_search("photosynthesis"),
        lambda: computer_service.list_apps(),
        lambda: computer_service.list_browser_tabs(),
        lambda: computer_service.run_shell("ls", cfg),
        lambda: computer_service.handle("what's on my screen?", cfg),
    ]


@pytest.mark.parametrize(
    "name,value",
    [
        ("ARIA_LOCAL_TOOLS", "0"),
        ("ARIA_LOCAL_TOOLS", "false"),
        ("ARIA_COMPUTER_DISABLED", "1"),
    ],
)
def test_env_profile_blocks_every_local_action(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    for call in _blocked_calls():
        with pytest.raises(PermissionError, match="disabled on this instance"):
            call()


def test_computer_use_config_cannot_override_env(monkeypatch):
    monkeypatch.setenv("ARIA_COMPUTER_USE_DISABLED", "1")
    monkeypatch.setattr(computer_service, "has_grant", lambda scope: True)
    cfg = {
        "computer_use_enabled": True,
        "computer_use_allow_apps": ["com.apple.Safari"],
    }
    with pytest.raises(PermissionError, match="disabled on this instance"):
        computer_use_service.execute({"type": "click", "x": 1, "y": 1}, cfg)


def test_status_reports_env_disabled(monkeypatch):
    monkeypatch.setenv("ARIA_LOCAL_TOOLS", "0")
    snap = computer_use_service.status({})
    assert snap["disabled_by_env"] is True


def test_local_profile_is_not_disabled():
    assert computer_service._env_disabled() is False
    assert computer_use_service.status({})["disabled_by_env"] is False
