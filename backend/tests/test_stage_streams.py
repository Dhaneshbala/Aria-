"""§14A — per-stage customisation + gated advancement regression tests.

These would have caught the "app is always Stage 5" family of bugs:

- grade→stage resolution is the full K→ES1 … 11-12→S6 map (no Stage 4/5
  cap, Year 5 students no longer get Stage 4 worksheet context);
- the Maths Accelerator serves each student THEIR stage's topic bank;
- the Extension tier serves the NEXT stage's bank (Stage 4 ext ⇒ Stage 5
  material, Stage 5 ext ⇒ Stage 6, Stage 6 ext ⇒ Ext 1 bridge) and is
  gated on confident syllabus outcomes;
- per-subject streams advance one subject only, per account, admin
  bypasses the gate, and retreating is always allowed;
- syllabus stage validation rejects nonsense stages;
- chat prompt carries the NSW stage.
"""

from __future__ import annotations

import json
import os
import sys

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.test_accounts_rbac import (
    ACCOUNTS,
    bearer,
    client,
    local_mode,
    login,
    make_user,
    register,
    set_envs,
)

# ── helpers ──────────────────────────────────────────────────────────────────


def _set_grade(year: str) -> None:
    from models.database import save_config

    save_config({"student_grade": year})


def _stream_file():
    from services.scoping import store_path

    return store_path("subject_streams.json")


def _reset_streams() -> None:
    p = _stream_file()
    if p.exists():
        p.unlink()


def _mark_confident(kla: str, stage: str) -> None:
    from services import syllabus_service as syll

    for row in syll.outcomes_with_status(kla, stage):
        syll.set_status(kla, stage, row["code"], "confident")


# ── 1. grade → stage resolution (the "always Stage 5" bug) ──────────────────


def test_detect_stage_uses_full_map():
    from data.nsw_curriculum import detect_stage

    assert detect_stage("Year 9") == "Stage 5"
    assert detect_stage("Year 10") == "Stage 5"
    assert detect_stage("Year 7") == "Stage 4"
    assert detect_stage("Year 8") == "Stage 4"
    assert detect_stage("Year 5") == "Stage 3"  # was: Stage 4 (wrong)
    assert detect_stage("Year 3") == "Stage 2"  # was: Stage 4 (wrong)
    assert detect_stage("Year 1") == "Stage 1"
    assert detect_stage("Kindergarten") == "Early Stage 1"  # was: Stage 4 (wrong)
    assert detect_stage("Year 11") == "Stage 6"
    assert detect_stage(12) == "Stage 6"


def test_worksheet_context_names_no_other_stages_topics():
    """Stage 3 student must NOT receive Stage 4/5 topic lists in prompts."""
    from data.nsw_curriculum import get_curriculum_context

    ctx_y5 = get_curriculum_context("Mathematics", "Stage 3", "fractions")
    assert "Stage 3" in ctx_y5
    assert "surds" not in ctx_y5.lower(), "Stage 5 topics leaked into a Year 5 prompt"
    # curated stage keeps its real data
    ctx_y9 = get_curriculum_context("Mathematics", "Stage 5", "quadratics")
    assert "quadratics" in ctx_y9.lower()


# ── 2. maths accelerator serves the student's stage ─────────────────────────


def test_accelerator_serves_stage_banks(monkeypatch):
    local_mode(monkeypatch)  # local-mode semantics
    _reset_streams()
    from services import maths_accelerator_service as mas

    _set_grade("Year 7")
    resp = mas.topics_response()
    assert resp["stage_code"] == "S4"
    ids = {t["id"] for t in resp["topics"]}
    assert "s4_algebra" in ids and "quadratics" not in ids

    _set_grade("Year 5")
    resp = mas.topics_response()
    assert resp["stage_code"] == "S3"
    assert {t["id"] for t in resp["topics"]} >= {"s3_fractions"}

    _set_grade("Year 11")
    resp = mas.topics_response()
    assert resp["stage_code"] == "S6"

    # Extension stage label = the NEXT stage  (Stage N ext ⇒ N+1 rule)
    _set_grade("Year 8")  # S4 → extension shows S5 topics
    resp = mas.topics_response()
    assert resp["extension_stage_label"] == "Stage 5"

    _set_grade("Year 9")  # S5 → extension is S6
    resp = mas.topics_response()
    assert "Stage 6" in resp["extension_stage_label"]

    _set_grade("Year 11")  # S6 → extension is the Ext 1 bridge
    resp = mas.topics_response()
    assert resp["extension_stage_label"] == "Extension 1 bridge"
    assert resp["extension_topics"][0]["id"].startswith("ext_")
    _set_grade("Year 7")


def test_accelerator_extension_gated_on_completion(monkeypatch):
    local_mode(monkeypatch)
    _reset_streams()
    from services import maths_accelerator_service as mas

    _set_grade("Year 8")  # S4: extension = S5 topics, gated
    gate = mas._extension_gate()
    assert gate and gate["error"]["type"] == "stage_locked"

    _mark_confident("mathematics", "S4")
    gate = mas._extension_gate()
    assert gate is None, "completing all S4 maths outcomes must unlock extension"

    # Clear again so tests stay re-run-safe
    from services import syllabus_service as syll

    for row in syll.outcomes_with_status("mathematics", "S4"):
        syll.set_status("mathematics", "S4", row["code"], "none")


def test_tier_style_is_stage_aware():
    from services.maths_accelerator_service import _build_prompt, topic_bank

    topic = next(t for t in topic_bank("S4") if t["id"] == "s4_algebra")
    prompt = _build_prompt(topic, "foundation", 3)
    assert "Stage 4" in prompt and "12-14 y.o." in prompt

    topic_s6 = topic_bank("S6")[0]
    prompt = _build_prompt(topic_s6, "selective", 5)
    assert "Stage 6" in prompt and "16-18 y.o." in prompt


def test_router_topics_shape(monkeypatch):
    local_mode(monkeypatch)
    _reset_streams()
    _set_grade("Year 7")
    import main

    c = TestClient(main.app)
    r = c.get("/api/maths/topics")
    assert r.status_code == 200
    body = r.json()
    assert body["stage_code"] == "S4"
    assert body["extension_locked"] is True
    # Next-stage topics stay visible (what finishing unlocks) …
    assert {t["id"] for t in body["extension_topics"]} >= {"quadratics"}
    # … but the stage label points at Stage 5, the NEXT stage.
    assert body["extension_stage_label"] == "Stage 5"


# ── 3. streams + advancement (per account) ──────────────────────────────────


def test_streams_advance_and_retreat(monkeypatch):
    local_mode(monkeypatch)
    _reset_streams()
    from services import stage_service as stg

    _set_grade("Year 7")  # base S4

    # Not finished → locked error dict
    res = stg.advance("mathematics")
    assert res["error"]["type"] == "stage_locked"
    assert res["completion"]["total"] > 0

    # Finish all outcomes → advance succeeds, maths bumps to S5 only
    _mark_confident("mathematics", "S4")
    res = stg.advance("mathematics")
    assert "error" not in res
    assert res["stream"] == "extension"
    assert res["advanced_to"] == "S5"
    assert stg.effective_stage("mathematics") == "S5"
    assert stg.effective_stage("english") == "S4", "other subjects must stay put"
    assert stg.student_stage() == "S4", "base stage unchanged"

    # Streams persist to the per-account file
    assert json.loads(_stream_file().read_text())["mathematics"] == "extension"

    # Retreat is always allowed and unsets (no 'standard' residue)
    assert stg.set_stream("mathematics", "standard")["ok"]
    assert stg.effective_stage("mathematics") == "S4"
    assert "mathematics" not in json.loads(_stream_file().read_text())


def test_advance_top_stage_refuses(monkeypatch):
    local_mode(monkeypatch)
    _reset_streams()
    from services import stage_service as stg

    _set_grade("Year 11")
    res = stg.advance("mathematics")  # S6 → no next stage
    assert res["error"].startswith("Stage 6 is already the top stage")
    _set_grade("Year 7")


def test_stage_map_shows_streams(monkeypatch):
    local_mode(monkeypatch)
    _reset_streams()
    from services import stage_service as stg

    _set_grade("Year 7")
    stg.set_stream("mathematics", "extension")
    smap = stg.stage_map()
    codes = [s["code"] for s in smap["stages"]]
    assert codes == ["ES1", "S1", "S2", "S3", "S4", "S5", "S6"]
    maths = next(s for s in smap["subjects"] if s["kla"] == "mathematics")
    assert maths["effective_stage"] == "S5" and maths["stream"] == "extension"
    subj_codes = {s["kla"]: s["effective_stage"] for s in smap["subjects"]}
    assert subj_codes["english"] == "S4"
    stg.set_stream("mathematics", "standard")


# ── 4. HTTP behaviour end-to-end (accounts mode: per-user stores) ───────────


def test_syllabus_http_overview_advance_retreat(monkeypatch):
    set_envs(monkeypatch, ACCOUNTS)
    make_user("tde_stage_admin", role="superadmin")
    register(client(), "tde_stage_student")

    import main
    from services.nsw_curriculum_service import get_curriculum_service

    c = TestClient(main.app, client=("203.0.113.9", 1234))
    adm = bearer(login(c, "tde_stage_admin")["token"])
    stu = bearer(login(c, "tde_stage_student")["token"])

    smap = c.get("/api/v2/syllabus/stage-map", headers=stu).json()
    assert smap["stages"][0]["code"] == "ES1"
    base_stage = smap["student_stage"]  # fresh config default → S4

    # Locked advance over the wires → 403 with the honest reason
    r = c.post("/api/v2/syllabus/advance", json={"kla": "mathematics"}, headers=stu)
    assert r.status_code == 403, r.text
    assert r.json()["error"]["type"] == "stage_locked"

    # Student does the WORK: marks every mathematics outcome confident
    codes = get_curriculum_service().get_outcomes("mathematics", base_stage)
    assert codes, "curriculum data must list outcomes for the base stage"
    for code in codes:
        pr = c.post(
            "/api/v2/syllabus/progress",
            json={
                "kla": "mathematics",
                "stage": base_stage,
                "code": code,
                "status": "confident",
            },
            headers=stu,
        )
        assert pr.status_code == 200, pr.text

    # Now the student earns the advance — their OWN stream, their OWN store
    r = c.post("/api/v2/syllabus/advance", json={"kla": "mathematics"}, headers=stu)
    assert r.status_code == 200, r.text
    assert r.json()["advanced_to"]

    # The student's map shows the extension stream (per-account, not shared)
    smap = c.get("/api/v2/syllabus/stage-map", headers=stu).json()
    maths = next(s for s in smap["subjects"] if s["kla"] == "mathematics")
    assert maths["stream"] == "extension"

    # The ADMIN account is untouched by the student's advance
    amap = c.get("/api/v2/syllabus/stage-map", headers=adm).json()
    assert (
        next(s for s in amap["subjects"] if s["kla"] == "mathematics")["stream"]
        == "standard"
    )

    # Admin bypass: advance without completing anything — own account only
    r = c.post("/api/v2/syllabus/advance", json={"kla": "english"}, headers=adm)
    assert r.status_code == 200, r.text
    amap = c.get("/api/v2/syllabus/stage-map", headers=adm).json()
    assert (
        next(s for s in amap["subjects"] if s["kla"] == "english")["stream"]
        == "extension"
    )

    # Retreat always allowed (student drops maths back)
    r = c.post("/api/v2/syllabus/retreat", json={"kla": "mathematics"}, headers=stu)
    assert r.status_code == 200 and r.json()["ok"]
    smap = c.get("/api/v2/syllabus/stage-map", headers=stu).json()
    assert (
        next(s for s in smap["subjects"] if s["kla"] == "mathematics")["stream"]
        == "standard"
    )


def test_overview_validates_stage_input(monkeypatch):
    local_mode(monkeypatch)
    _set_grade("Year 7")
    import main

    c = TestClient(main.app)
    bad = c.get("/api/v2/syllabus/overview", params={"stage": "Stage 99"})
    assert bad.status_code == 400
    ok = c.get("/api/v2/syllabus/overview", params={"stage": "Stage 6"})
    assert ok.status_code == 200 and ok.json()["stage"] == "S6"
    # Label form also accepted
    ok2 = c.get("/api/v2/syllabus/overview", params={"stage": "Early Stage 1"})
    assert ok2.json()["stage"] == "ES1"


def test_chat_prompt_carries_the_stage(monkeypatch):
    local_mode(monkeypatch)
    _reset_streams()
    _set_grade("Year 7")
    from services.orchestrator import _build_system_prompt

    prompt = _build_system_prompt([], [], "", "", "", "", {"student_grade": "Year 7"})
    assert "Stage 4" in prompt
    prompt11 = _build_system_prompt(
        [], [], "", "", "", "", {"student_grade": "Year 11"}
    )
    assert "Stage 6" in prompt11
