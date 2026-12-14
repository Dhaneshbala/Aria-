"""Computer-use service: gates, allowlist, rails, audit and graceful absence.

Every test that could reach PyObjC replaces Quartz/AppKit/ApplicationServices
with recorders. No real mouse/keyboard event, app focus, screenshot or
permission prompt is ever created.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import services.computer_use_service as cus
from models import database
from services import computer_service

SAFARI = "com.apple.Safari"
FINDER = "com.apple.finder"
TERMINAL = "com.apple.Terminal"


# ── Fake macOS frameworks ─────────────────────────────────────────────────
class FakeQuartz:
    kCGEventLeftMouseDown = 1
    kCGEventLeftMouseUp = 2
    kCGEventRightMouseDown = 3
    kCGEventRightMouseUp = 4
    kCGEventMouseMoved = 5
    kCGEventLeftMouseDragged = 6
    kCGMouseButtonLeft = 0
    kCGMouseButtonRight = 1
    kCGHIDEventTap = 0
    kCGMouseEventClickState = 1
    kCGEventFlagMaskCommand = 1 << 20
    kCGEventFlagMaskAlternate = 1 << 19
    kCGEventFlagMaskControl = 1 << 18
    kCGEventFlagMaskShift = 1 << 17
    kCGEventFlagMaskSecondaryFn = 1 << 23
    kCGScrollEventUnitLine = 1

    def __init__(self):
        self.created = []
        self.posted = []

    def CGMainDisplayID(self):
        return 1

    def CGDisplayBounds(self, _display):
        return SimpleNamespace(
            origin=SimpleNamespace(x=0, y=0),
            size=SimpleNamespace(width=1920, height=1080),
        )

    def CGPreflightScreenCaptureAccess(self):
        return True

    def CGEventCreateMouseEvent(self, _source, kind, point, button):
        event = {
            "kind": "mouse",
            "event": kind,
            "point": point,
            "button": button,
            "fields": {},
        }
        self.created.append(event)
        return event

    def CGEventCreateKeyboardEvent(self, _source, keycode, down):
        event = {
            "kind": "keyboard",
            "keycode": keycode,
            "down": bool(down),
            "flags": 0,
            "text": "",
        }
        self.created.append(event)
        return event

    def CGEventCreateScrollWheelEvent(self, _source, _units, count, *wheel):
        event = {"kind": "scroll", "count": count, "wheel": wheel}
        self.created.append(event)
        return event

    def CGEventSetFlags(self, event, flags):
        event["flags"] = flags

    def CGEventSetIntegerValueField(self, event, field, value):
        event["fields"][field] = value

    def CGEventKeyboardSetUnicodeString(self, event, length, text):
        event["text"] = text
        event["length"] = length

    def CGEventPost(self, tap, event):
        assert tap == self.kCGHIDEventTap
        self.posted.append(event)


class FakeApplicationServices:
    def __init__(self, trusted=True):
        self.trusted = trusted

    def AXIsProcessTrusted(self):
        return self.trusted


class FakeApp:
    def __init__(self, mac, name, bundle_id, pid, workspace):
        self.mac = mac
        self.name = name
        self.bundle_id = bundle_id
        self.pid = pid
        self.workspace = workspace
        self.activated = []

    def localizedName(self):
        return self.name

    def bundleIdentifier(self):
        return self.bundle_id

    def processIdentifier(self):
        return self.pid

    def activateWithOptions_(self, options):
        self.activated.append(options)
        self.workspace.frontmost = self


class FakeWorkspace:
    def __init__(self, mac):
        self.mac = mac
        self.urls: dict[str, str] = {}
        self.paths: dict[str, str] = {}
        self.frontmost: FakeApp | None = None

    def URLForApplicationWithBundleIdentifier_(self, bundle_id):
        return self.urls.get(bundle_id)

    def fullPathForApplication_(self, name):
        return self.paths.get(name)

    def frontmostApplication(self):
        return self.frontmost

    def runningApplications(self):
        return list(self.mac.apps)


class _FakeBundle:
    def __init__(self, bundle_id):
        self._bundle_id = bundle_id

    def bundleIdentifier(self):
        return self._bundle_id


class FakeAppKit:
    NSApplicationActivateIgnoringOtherApps = 2

    def __init__(self, mac):
        self.mac = mac
        self.workspace = FakeWorkspace(mac)
        self.NSWorkspace = SimpleNamespace(sharedWorkspace=lambda: self.workspace)
        self.NSBundle = SimpleNamespace(bundleWithURL_=self._bundle)
        self.NSRunningApplication = SimpleNamespace(
            runningApplicationsWithBundleIdentifier_=self._running
        )

    def _bundle(self, url):
        bundle_id = self.mac.bundle_ids.get(url)
        return _FakeBundle(bundle_id) if bundle_id else None

    def _running(self, bundle_id):
        return [app for app in self.mac.apps if app.bundle_id == bundle_id]


class FakeMac:
    def __init__(self):
        self.bundle_ids: dict[str, str] = {}
        self.apps: list[FakeApp] = []
        self.quartz = FakeQuartz()
        self.appkit = FakeAppKit(self)
        self.appservices = FakeApplicationServices()

    def install(self, name, bundle_id):
        url = f"file:///Applications/{name}.app"
        self.bundle_ids[url] = bundle_id
        self.appkit.workspace.urls[bundle_id] = url
        self.appkit.workspace.paths[name] = url
        self.appkit.workspace.paths[f"{name}.app"] = url
        app = FakeApp(
            self, name, bundle_id, 100 + len(self.apps), self.appkit.workspace
        )
        self.apps.append(app)
        if self.appkit.workspace.frontmost is None:
            self.appkit.workspace.frontmost = app
        return app

    def set_frontmost(self, bundle_id):
        self.appkit.workspace.frontmost = next(
            app for app in self.apps if app.bundle_id == bundle_id
        )

    @property
    def created(self):
        return self.quartz.created

    @property
    def posted(self):
        return self.quartz.posted


# ── Fixtures / helpers ────────────────────────────────────────────────────
@pytest.fixture(autouse=True)
def audit_file(tmp_path, monkeypatch):
    path = tmp_path / "computer_use_audit.jsonl"
    monkeypatch.setattr(cus, "_audit_path", lambda: path)
    computer_service._GRANTS.clear()
    cus._reset_rate_limit()
    yield path
    computer_service._GRANTS.clear()
    cus._reset_rate_limit()


@pytest.fixture
def mac(monkeypatch):
    fake = FakeMac()
    fake.install("Safari", SAFARI)
    fake.install("Finder", FINDER)
    fake.install("Terminal", TERMINAL)
    fake.set_frontmost(SAFARI)
    monkeypatch.setattr(cus, "Quartz", fake.quartz)
    monkeypatch.setattr(cus, "AppKit", fake.appkit)
    monkeypatch.setattr(cus, "ApplicationServices", fake.appservices)
    return fake


def config(**overrides):
    cfg = {
        "computer_use_enabled": True,
        "computer_use_allow_apps": [SAFARI],
    }
    cfg.update(overrides)
    return cfg


def allow_grant():
    computer_service.grant("computer_use", minutes=5, by="test")


def run(action, cfg=None):
    return cus.execute(action, cfg or config())


# ── Status / optional imports ─────────────────────────────────────────────
def test_status_shape(mac):
    allow_grant()
    status = cus.status(config(computer_use_allow_apps=["Safari"]))
    assert status["available"] is True
    assert status["scope"] == "computer_use"
    assert status["enabled"] is True
    assert status["grant_active"] is True
    assert status["permissions"] == {
        "accessibility": True,
        "screen_recording": True,
    }
    assert status["frontmost"]["bundle_id"] == SAFARI
    assert status["allowlist"]["configured"] == ["Safari"]
    assert status["allowlist"]["resolved"] == [SAFARI]
    assert status["allowlist"]["unresolved"] == []
    assert status["rate_limit"]["limit"] == cus.RATE_LIMIT_ACTIONS


def test_missing_pyobjc_degrades_without_crashing(monkeypatch):
    monkeypatch.setattr(cus, "Quartz", None)
    monkeypatch.setattr(cus, "AppKit", None)
    monkeypatch.setattr(cus, "ApplicationServices", None)
    status = cus.status(config())
    assert status["available"] is False
    assert status["permissions"] == {
        "accessibility": None,
        "screen_recording": None,
    }
    assert status["frontmost"] is None

    allow_grant()
    with pytest.raises(cus.ComputerUseUnavailable):
        run({"type": "click", "x": 10, "y": 10})


# ── Gates ─────────────────────────────────────────────────────────────────
def test_operator_gate_blocks_before_any_event(mac):
    allow_grant()
    with pytest.raises(PermissionError, match="switched off"):
        run({"type": "click", "x": 10, "y": 10}, config(computer_use_enabled=False))
    assert mac.created == []
    assert mac.posted == []


def test_grant_gate_blocks_before_any_event(mac):
    with pytest.raises(PermissionError, match="grant"):
        run({"type": "type", "text": "hello"})
    assert mac.created == []
    assert mac.posted == []


def test_allowlist_empty_denies_every_action(mac):
    allow_grant()
    with pytest.raises(PermissionError, match="allowlisted"):
        run({"type": "click", "x": 10, "y": 10}, config(computer_use_allow_apps=[]))
    assert mac.created == []


def test_frontmost_app_not_allowlisted_denied(mac):
    allow_grant()
    mac.set_frontmost(FINDER)
    with pytest.raises(PermissionError, match="not allowlisted"):
        run({"type": "click", "x": 10, "y": 10})
    assert mac.created == []


def test_expected_app_must_match_frontmost(mac):
    allow_grant()
    cfg = config(computer_use_allow_apps=[SAFARI, FINDER])
    mac.set_frontmost(FINDER)
    with pytest.raises(PermissionError, match="expected"):
        run({"type": "click", "x": 10, "y": 10, "app": SAFARI}, cfg)
    assert mac.created == []


def test_terminal_needs_explicit_allowlist(mac):
    allow_grant()
    mac.set_frontmost(TERMINAL)
    with pytest.raises(PermissionError, match="Terminal/iTerm"):
        run({"type": "click", "x": 10, "y": 10})
    assert mac.created == []

    cfg = config(computer_use_allow_apps=[SAFARI, TERMINAL])
    result = run({"type": "click", "x": 10, "y": 10}, cfg)
    assert result["x"] == 10
    assert mac.posted


def test_system_apps_never_controllable_even_if_allowlisted(mac):
    allow_grant()
    mac.install("loginwindow", "com.apple.loginwindow")
    mac.set_frontmost("com.apple.loginwindow")
    cfg = config(
        computer_use_allow_apps=[SAFARI, "com.apple.loginwindow"],
    )
    with pytest.raises(PermissionError, match="never control"):
        run({"type": "click", "x": 10, "y": 10}, cfg)
    assert mac.created == []


# ── Pointer / keyboard ────────────────────────────────────────────────────
def test_click_posts_events_and_audits(mac, audit_file):
    allow_grant()
    result = run({"type": "click", "x": 100, "y": 200})
    assert result == {"x": 100, "y": 200, "button": "left", "double": False}
    kinds = [event["event"] for event in mac.posted]
    assert kinds == [
        mac.quartz.kCGEventMouseMoved,
        mac.quartz.kCGEventLeftMouseDown,
        mac.quartz.kCGEventLeftMouseUp,
    ]
    entry = json.loads(audit_file.read_text(encoding="utf-8").splitlines()[-1])
    assert entry["action"] == "click"
    assert entry["target_app"] == SAFARI
    assert entry["params"] == {"x": 100, "y": 200}
    assert entry["ok"] is True


def test_right_and_double_click(mac):
    allow_grant()
    run({"type": "click", "x": 5, "y": 6, "button": "right"})
    assert mac.posted[-1]["event"] == mac.quartz.kCGEventRightMouseUp

    mac.posted.clear()
    run({"type": "click", "x": 7, "y": 8, "double": True})
    states = [
        event["fields"][mac.quartz.kCGMouseEventClickState]
        for event in mac.posted
        if event.get("fields")
    ]
    assert states == [1, 1, 2, 2]


def test_move_drag_and_scroll(mac):
    allow_grant()
    assert run({"type": "move", "x": 1, "y": 2}) == {"x": 1, "y": 2}
    drag_result = run({"type": "drag", "x1": 1, "y1": 2, "x2": 30, "y2": 40})
    assert drag_result == {"x1": 1, "y1": 2, "x2": 30, "y2": 40}
    scroll_result = run({"type": "scroll", "dy": -3, "dx": 1})
    assert scroll_result == {"dy": -3, "dx": 1}
    assert any(event["kind"] == "scroll" for event in mac.posted)


def test_coordinate_bounds_reject_before_events(mac):
    allow_grant()
    for x, y in [(-1, 10), (10, -1), (1920, 10), (10, 1080)]:
        with pytest.raises(ValueError, match="outside the screen"):
            run({"type": "click", "x": x, "y": y})
    assert mac.created == []


def test_text_type_cap_and_audit_redaction(mac, audit_file):
    allow_grant()
    secret = "TOP SECRET VALUE 1234567890 — never log this"
    run({"type": "type", "text": secret})
    typed = "".join(
        event["text"]
        for event in mac.created
        if event["kind"] == "keyboard" and event["down"]
    )
    assert typed == secret

    raw = audit_file.read_text(encoding="utf-8")
    assert secret not in raw
    entry = json.loads(raw.splitlines()[-1])
    assert entry["action"] == "type"
    assert entry["params"]["length"] == len(secret)
    assert entry["params"]["preview"] == secret[: cus._AUDIT_PREVIEW]
    assert "text" not in entry["params"]

    with pytest.raises(ValueError, match="too long"):
        run({"type": "type", "text": "x" * (cus.MAX_TEXT_LENGTH + 1)})


def test_key_combo_flags_and_destructive_ban(mac):
    allow_grant()
    result = run({"type": "key", "modifiers": ["cmd"], "key": "s"})
    assert result == {"key": "s", "modifiers": ["cmd"]}
    down = mac.created[0]
    assert down["keycode"] == cus._KEYCODES["s"]
    assert down["flags"] & mac.quartz.kCGEventFlagMaskCommand

    for modifiers, key in [
        (["cmd", "ctrl"], "q"),
        (["command", "option"], "escape"),
        (["cmd", "shift"], "q"),
        (["cmd", "shift"], "delete"),
    ]:
        before = len(mac.created)
        with pytest.raises(PermissionError, match="destructive"):
            run({"type": "key", "modifiers": modifiers, "key": key})
        assert len(mac.created) == before


def test_rate_limit(mac):
    allow_grant()
    for _ in range(cus.RATE_LIMIT_ACTIONS):
        run({"type": "click", "x": 10, "y": 10})
    with pytest.raises(PermissionError, match="rate limit"):
        run({"type": "click", "x": 10, "y": 10})


# ── Apps / focus / screenshot ─────────────────────────────────────────────
def test_focus_only_allowlisted_running_apps(mac):
    allow_grant()
    mac.set_frontmost(FINDER)
    result = run({"type": "focus", "app": "Safari"})
    assert result["focused"] is True
    assert result["app"]["bundle_id"] == SAFARI
    assert mac.appkit.workspace.frontmost.bundle_id == SAFARI

    with pytest.raises(PermissionError, match="not in computer_use_allow_apps"):
        run({"type": "focus", "app": "Finder"})


def test_list_apps_and_frontmost(mac):
    allow_grant()
    listed = run({"type": "list_apps"})
    names = {app["name"] for app in listed["apps"]}
    assert {"Safari", "Finder", "Terminal"} <= names
    assert listed["frontmost"]["bundle_id"] == SAFARI
    assert run({"type": "frontmost"})["frontmost"]["bundle_id"] == SAFARI


def test_screenshot_reuses_existing_capture_after_gates(mac, monkeypatch):
    allow_grant()
    calls = []

    def fake_screenshot(cfg):
        calls.append(cfg)
        return {"text": "shot", "image_data": "data:image/png;base64,AA=="}

    monkeypatch.setattr(computer_service, "screenshot", fake_screenshot)
    result = run({"type": "screenshot"})
    assert result["text"] == "shot"
    assert calls and calls[0]["computer_use_enabled"] is True

    calls.clear()
    with pytest.raises(PermissionError, match="allowlisted"):
        run({"type": "screenshot"}, config(computer_use_allow_apps=[]))
    assert calls == []


# ── Panic / audit ─────────────────────────────────────────────────────────
def test_panic_revokes_only_computer_use(mac, audit_file):
    allow_grant()
    computer_service.grant("computer", minutes=5, by="test")
    before = cus.panic()
    assert before["revoked"] is True
    assert before["was_active"] is True
    assert before["scope"] == "computer_use"
    assert computer_service.has_grant("computer_use") is False
    assert computer_service.has_grant("computer") is True
    entry = json.loads(audit_file.read_text(encoding="utf-8").splitlines()[-1])
    assert entry["action"] == "panic"


def test_audit_rotates_by_size(mac, audit_file, monkeypatch):
    monkeypatch.setattr(cus, "AUDIT_MAX_BYTES", 80)
    cus.audit_event("click", target=SAFARI, params={"x": 1, "y": 2})
    cus.audit_event("click", target=SAFARI, params={"x": 3, "y": 4})
    rotated = audit_file.with_name(audit_file.name + ".1")
    assert rotated.exists()
    assert audit_file.exists()


def test_audit_write_failure_does_not_break_action(mac, monkeypatch):
    allow_grant()

    def broken_path():
        raise OSError("disk full")

    monkeypatch.setattr(cus, "_audit_path", broken_path)
    result = run({"type": "click", "x": 10, "y": 10})
    assert result["x"] == 10


# ── Config defaults ───────────────────────────────────────────────────────
def test_config_defaults_and_merge(tmp_path, monkeypatch):
    assert database.DEFAULT_CONFIG["computer_use_enabled"] is False
    assert database.DEFAULT_CONFIG["computer_use_allow_apps"] == []
    assert "computer_use_enabled" in database.ALLOWED_CONFIG_KEYS
    assert "computer_use_allow_apps" in database.ALLOWED_CONFIG_KEYS

    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps({"student_name": "Ada"}), encoding="utf-8")
    monkeypatch.setattr(database, "CONFIG_FILE", config_file)
    monkeypatch.setattr(database, "_CONFIG_FILE_LOCK", None)

    merged = database.get_config()
    assert merged["student_name"] == "Ada"
    assert merged["computer_use_enabled"] is False
    assert merged["computer_use_allow_apps"] == []

    database.save_config(
        {
            "computer_use_enabled": True,
            "computer_use_allow_apps": [SAFARI],
        }
    )
    saved = database.get_config()
    assert saved["computer_use_enabled"] is True
    assert saved["computer_use_allow_apps"] == [SAFARI]
