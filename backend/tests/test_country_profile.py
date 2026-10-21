"""§14B — country curriculum registry + per-account profile tests.

Regression coverage for the "someone from China or America opens this"
family of gaps:

- the registry maps the shared canonical level to each country's own
  grade labels (au/us/uk Year-vs-Grade names, 七年级（初一） for China,
  Reception for England);
- band (stage) labels render per country while AU keeps the exact NSW
  names the §14A UI already ships (Stage 5 stays "Stage 5");
- new accounts can declare country + teaching language at registration
  (per-account overlay file — isolated between accounts);
- PUT only accepts registry keys; unknown country/language → 400 and no
  partial write;
- a China account's stage map / maths accelerator labels render in the
  China convention, while the family's AU account is untouched;
- the chat system prompt names the account's curriculum system and
  teaching language (and keeps the grade lock);
- study generators' grade-lock line carries the country's system name;
- accounts with no overlay keep the NSW defaults (family upgrade path).
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.test_accounts_rbac import bearer, client, set_envs

# ── helper ───────────────────────────────────────────────────────────────────


def _profile_path(username: str):
    from services.scoping import store_path

    return store_path("student_profile.json", username)


def _set_as(username: str):
    """Enter the request scope for direct (non-HTTP) service calls."""
    from services.request_scope import set_user

    set_user(username)


# ── 1. registry: canonical level → country grade labels ─────────────────────


def test_registry_grade_labels_per_country():
    from data.country_registry import canonical_level, grade_label

    assert canonical_level("Year 7") == 7
    assert canonical_level("Kindergarten") == 0
    assert canonical_level("Year 12") == 12
    assert canonical_level("banana") is None

    # AU keeps its own labels
    assert grade_label("au", "Year 7") == "Year 7"
    assert grade_label("au", "Kindergarten") == "Kindergarten"
    # US renames years to grades
    assert grade_label("us", "Year 7") == "Grade 7"
    assert grade_label("us", "Year 12") == "Grade 12"
    # England keeps Year numbering but has Reception at level 0
    assert grade_label("uk", "Year 7") == "Year 7"
    assert grade_label("uk", "Kindergarten") == "Reception"
    # China uses its own middle/high-school names
    assert grade_label("cn", "Year 7") == "七年级（初一）"
    assert grade_label("cn", "Year 8") == "八年级（初二）"
    assert grade_label("cn", "Year 10") == "高一"
    assert grade_label("cn", "Year 3") == "3年级"


def test_registry_band_and_language_defaults():
    from data.country_registry import band_label, default_language, is_valid_country

    assert is_valid_country("cn") and not is_valid_country("zz")

    # AU keeps the NSW names the §14A UI already ships
    assert band_label("au", "S5") == "Stage 5"
    assert band_label("au", "ES1") == "Early Stage 1"
    # Other countries render their own conventions
    assert band_label("cn", "S4") == "初中 7-8年级"
    assert band_label("us", "S4") == "Middle School · Grades 7-8"
    assert band_label("uk", "S5") == "Key Stage 4 / GCSE · Years 9-10"

    # Teaching language defaults per country
    assert default_language("au") == "en"
    assert default_language("cn") == "zh-Hans"
    assert default_language("us") == "en"


# ── 2. registration records country + language ──────────────────────────────


def test_register_with_country_then_profile_endpoint(monkeypatch):
    set_envs(monkeypatch, {"ARIA_AUTH_MODE": "accounts"})
    c = client()

    cn = c.post(
        "/api/auth/register",
        json={
            "username": "cn_kid",
            "password": "SturdyPass123",
            "country": "cn",
        },
    )
    assert cn.status_code == 200, cn.text

    r = c.get("/api/v2/student/profile", headers=bearer(cn.json()["token"]))
    assert r.status_code == 200, r.text
    prof = r.json()
    assert prof["country"] == "cn"
    assert prof["language"] == "zh-Hans"  # country default applied
    assert "课程标准" in prof["curriculum_system"]
    assert prof["grade_label"] == "七年级（初一）"  # default grade Year 7

    # A US account right after sees its own registry values (no leakage)
    us = c.post(
        "/api/auth/register",
        json={"username": "us_kid", "password": "SturdyPass123", "country": "us"},
    )
    assert us.status_code == 200
    r = c.get("/api/v2/student/profile", headers=bearer(us.json()["token"]))
    assert r.json()["country"] == "us"
    assert r.json()["grade_label"] == "Grade 7"
    assert "Common Core" in r.json()["curriculum_system"]


def test_register_invalid_country_falls_back(monkeypatch):
    set_envs(monkeypatch, {"ARIA_AUTH_MODE": "accounts"})
    c = client()

    me = c.post(
        "/api/auth/register",
        json={
            "username": "zz_kid",
            "password": "SturdyPass123",
            "country": "atlantis",
        },
    )
    assert me.status_code == 200  # sign-up never fails over profile slips
    r = c.get("/api/v2/student/profile", headers=bearer(me.json()["token"]))
    assert r.json()["country"] == "au"  # registry default kept


def test_profile_put_validates_and_is_isolated(monkeypatch):
    set_envs(monkeypatch, {"ARIA_AUTH_MODE": "accounts"})
    c = client()

    a = c.post(
        "/api/auth/register",
        json={"username": "prof_a", "password": "SturdyPass123"},
    ).json()
    b = c.post(
        "/api/auth/register",
        json={"username": "prof_b", "password": "SturdyPass123"},
    ).json()

    # Unknown country / language → 400, nothing written
    r = c.put(
        "/api/v2/student/profile",
        json={"country": "mars"},
        headers=bearer(a["token"]),
    )
    assert r.status_code == 400
    r = c.put(
        "/api/v2/student/profile",
        json={"language": "klingon"},
        headers=bearer(a["token"]),
    )
    assert r.status_code == 400
    r = c.put(
        "/api/v2/student/profile",
        json={},
        headers=bearer(a["token"]),
    )
    assert r.status_code == 400

    # A switches to UK; B stays default AU
    r = c.put(
        "/api/v2/student/profile",
        json={"country": "uk", "language": "en"},
        headers=bearer(a["token"]),
    )
    assert r.status_code == 200, r.text
    assert "England" in r.json()["country_name"]

    # "Default" language resets the explicit choice to the country default
    r = c.put(
        "/api/v2/student/profile",
        json={"language": ""},
        headers=bearer(a["token"]),
    )
    assert r.status_code == 200 and r.json()["language"] == "en"

    prof_files = (_profile_path("prof_a"), _profile_path("prof_b"))
    assert prof_files[0].exists(), "A's choice must persist in A's own file"
    stored = json.loads(prof_files[0].read_text(encoding="utf-8"))
    assert stored.get("country") == "uk"
    assert "language" not in stored, (
        "the Default choice must remove the explicit language override"
    )
    assert not prof_files[1].exists(), (
        "B never wrote anything — no overlay file may appear for B"
    )

    r = c.get("/api/v2/student/profile", headers=bearer(b["token"]))
    assert r.json()["country"] == "au"  # untouched by A's choice

    # Unauthenticated profile access is gated like every /api/v2 route
    assert c.get("/api/v2/student/profile").status_code == 401


# ── 3. stage map + maths labels render per country ──────────────────────────


def test_stage_map_labels_per_country(monkeypatch):
    set_envs(monkeypatch, {"ARIA_AUTH_MODE": "accounts"})
    c = client()

    c.post(
        "/api/auth/register",
        json={"username": "stage_cn", "password": "SturdyPass123", "country": "cn"},
    )

    from services import stage_service

    _set_as("stage_cn")
    try:
        smap = stage_service.stage_map()
        assert smap["country"] == "cn"
        by_code = {s["code"]: s for s in smap["stages"]}
        assert by_code["S4"]["name"] == "初中 7-8年级"
        assert by_code["S6"]["name"] == "高中（高考）"

        # Family AU account on the same machine keeps the NSW names
        c.post(
            "/api/auth/register",
            json={"username": "stage_au", "password": "SturdyPass123"},
        )
        _set_as("stage_au")
        smap_au = stage_service.stage_map()
        by_code_au = {s["code"]: s for s in smap_au["stages"]}
        assert by_code_au["S4"]["name"] == "Stage 4"
    finally:
        _set_as(None)


def test_maths_labels_follow_country(monkeypatch):
    set_envs(monkeypatch, {"ARIA_AUTH_MODE": "accounts"})
    c = client()

    c.post(
        "/api/auth/register",
        json={"username": "maths_cn", "password": "SturdyPass123", "country": "cn"},
    )

    from services import maths_accelerator_service as mas
    from services.request_scope import set_user

    set_user("maths_cn")
    try:
        resp = mas.topics_response()
        assert resp["stage_label"] == "初中 7-8年级"  # default Year 7 → S4
    finally:
        set_user(None)


# ── 4. prompt adaptation (chat + study generators) ──────────────────────────


def test_chat_prompt_names_country_system_and_language(monkeypatch):
    set_envs(monkeypatch, {"ARIA_AUTH_MODE": "accounts"})
    c = client()

    c.post(
        "/api/auth/register",
        json={"username": "chat_cn", "password": "SturdyPass123", "country": "cn"},
    )

    from models.database import get_config
    from services.orchestrator import _build_system_prompt

    _set_as("chat_cn")
    try:
        prompt = _build_system_prompt([], [], "", "", None, None, get_config())
        # Curriculum system named, Chinese teaching language declared,
        # grade lock intact with the China grade label.
        assert "课程标准" in prompt or "China" in prompt
        assert "中文（简体）" in prompt
        assert "GRADE LOCK" in prompt
        # No curated NSW outcome injection for a China student (AU-only edge)
        assert "NSW CURRICULUM CONTEXT" not in prompt

        # AU family account still gets the full NSW context injection
        c.post(
            "/api/auth/register",
            json={"username": "chat_au", "password": "SturdyPass123"},
        )
        _set_as("chat_au")
        prompt_au = _build_system_prompt([], [], "", "", None, None, get_config())
        assert "NSW CURRICULUM CONTEXT" in prompt_au
        assert "Year 7" in prompt_au
    finally:
        _set_as(None)


def test_study_grade_lock_names_country_system(monkeypatch):
    set_envs(monkeypatch, {"ARIA_AUTH_MODE": "accounts"})
    c = client()

    c.post(
        "/api/auth/register",
        json={"username": "quiz_us", "password": "SturdyPass123", "country": "us"},
    )

    from services.study_service import _grade_lock_line

    _set_as("quiz_us")
    try:
        lock = _grade_lock_line()
        assert "Common Core" in lock and "Grade 7" in lock
    finally:
        _set_as(None)


# ── 5. legacy accounts keep NSW defaults ────────────────────────────────────


def test_no_overlay_defaults_to_au(monkeypatch):
    set_envs(monkeypatch, {"ARIA_AUTH_MODE": "accounts"})
    c = client()

    me = c.post(
        "/api/auth/register",
        json={"username": "legacy_au", "password": "SturdyPass123"},
    ).json()
    assert not _profile_path("legacy_au").exists()  # registered without profile

    r = c.get("/api/v2/student/profile", headers=bearer(me["token"]))
    prof = r.json()
    assert prof["country"] == "au"
    assert prof["language"] == "en"
    assert prof["curriculum_system"] == "NSW Syllabus (NESA)"
