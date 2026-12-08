"""Regression guard: grounded web answers + real-browser verification.

These pin the failure that produced a confidently wrong answer for
"what is AAS for newington" (answered as the American Antiquarian Society):

* an off-topic source must never score as relevant;
* an acronym the question asked about must actually appear in the results,
  otherwise the HTTP results are "weak" and the real browser is used;
* the real browser surfaces verification/login pages as a screenshot and
  waits for the student instead of guessing;
* fake hex citation IDs are stripped from the stream;
* prompt grounding rules are present whenever research notes are injected.
"""

from __future__ import annotations

import time

import services.orchestrator as orch
import services.research_service as research_mod
from services.browser_service import BrowserService
from services.orchestrator import (
    _browser_target,
    _build_system_prompt,
    _CitationIdFilter,
    _looks_like_factual_lookup,
)
from services.research_service import (
    ResearchService,
    _acronyms,
    _has_explainer_signal,
    _is_causal_question,
    _natural_question,
    _published_date,
    _query_variants,
    _relevance_score,
    search_is_weak,
)

# ═════════════════════ 1. AAS: relevance + query expansion ══════════════════


def test_relevance_drops_the_american_antiquarian_society_answer():
    # This is the exact irrelevant source Wikipedia returned for "AAS
    # Newington": it mentions the acronym but not the entity asked about.
    robert_calef = {
        "title": "Robert Calef",
        "snippet": "Calef's book was published by the American Antiquarian Society (AAS).",
    }
    assert _relevance_score("aas newington", robert_calef) == 0


def test_relevance_requires_all_keywords_when_the_title_has_none():
    partial = {"title": "Some page", "snippet": "This mentions AAS only."}
    complete = {"title": "Some page", "snippet": "AAS and Newington together."}
    assert _relevance_score("aas newington", partial) == 0
    assert _relevance_score("aas newington", complete) > 0


def test_relevance_keeps_a_title_anchored_result():
    result = {"title": "Newington College", "snippet": "A Sydney school."}
    assert _relevance_score("aas newington", result) > 0


def test_query_variants_try_both_acronym_entity_orders():
    variants = _query_variants("what is AAS for newington")
    assert "aas newington" in variants
    assert "newington aas" in variants


def test_acronyms_only_pick_codes_not_proper_nouns():
    assert _acronyms("what is AAS for newington") == ["aas"]
    assert _acronyms("do you know about HSC scaling") == ["hsc"]
    assert _acronyms("what is the capital of Australia") == []
    assert _acronyms("Mars rover latest news") == []


def test_search_is_weak_when_results_never_mention_the_acronym():
    generic_newington = [
        {"title": "Newington College", "snippet": "A Sydney school."},
        {"title": "Newington, New South Wales", "snippet": "A suburb."},
    ]
    assert search_is_weak("what is AAS for newington", generic_newington) is True

    with_answer = generic_newington + [
        {
            "title": "AAS Newington College Scholarships 2028",
            "snippet": "Academic Assessment Services (AAS) runs the entrance test.",
        }
    ]
    assert search_is_weak("what is AAS for newington", with_answer) is False


def test_search_is_weak_for_empty_or_single_results():
    assert search_is_weak("who wrote Pride and Prejudice", []) is True
    assert (
        search_is_weak(
            "who wrote Pride and Prejudice", [{"title": "Pride and Prejudice"}]
        )
        is True
    )


def test_weak_search_catches_a_generic_mount_match():
    bad = [
        {"title": "Mount Yasur", "snippet": "361 m high in Vanuatu"},
        {
            "title": "Mount Magellan (New Zealand)",
            "snippet": "A mountain in Aoraki / Mount Cook National Park, 3,049 m",
        },
    ]
    assert search_is_weak("how tall is mount cook", bad) is True

    good = bad + [{"title": "Aoraki / Mount Cook", "snippet": "3,724 m (12,218 ft)"}]
    assert search_is_weak("how tall is mount cook", good) is False


def test_wikipedia_strips_measurement_words_from_the_query(monkeypatch):
    class _FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"query": {"search": []}}

    seen = []

    def fake_get(url, params=None, **kwargs):
        seen.append((params or {}).get("srsearch"))
        return _FakeResp()

    monkeypatch.setattr(research_mod, "_get", fake_get)
    ResearchService()._search_wikipedia("How tall is Mount Cook?", 5)
    assert seen == ["mount cook"]


def test_news_search_is_not_penalised_for_missing_keywords():
    results = [{"title": "SpaceX launches Starship", "snippet": "Today."}]
    assert search_is_weak("latest SpaceX news", results) is False


def test_explanatory_question_is_rewritten_naturally():
    # "explain why the sky is blue" makes Bing return dictionary pages for
    # "explain"; the natural interrogative returns NASA/BBC/Britannica.
    assert _natural_question("explain why the sky is blue") == "why is the sky blue"
    assert _natural_question("how tall is mount cook") == "how tall is mount cook"
    variants = _query_variants("explain why the sky is blue")
    assert variants[0] == "why is the sky blue"
    assert "sky blue" in variants


def test_wikipedia_uses_natural_question_for_why_queries(monkeypatch):
    class _FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"query": {"search": []}}

    seen = []

    def fake_get(url, params=None, **kwargs):
        seen.append((params or {}).get("srsearch"))
        return _FakeResp()

    monkeypatch.setattr(research_mod, "_get", fake_get)
    ResearchService()._search_wikipedia("explain why the sky is blue", 5)
    assert seen == ["why is the sky blue"]


def test_causal_question_needs_a_real_explainer():
    colour_only = [
        {
            "title": "Sky blue",
            "snippet": "A shade of cyan comparable to a clear daytime sky.",
            "url": "https://en.wikipedia.org/wiki/Sky_blue",
        },
        {
            "title": "Sky Blue Sky",
            "snippet": "The sixth studio album by Wilco.",
            "url": "https://en.wikipedia.org/wiki/Sky_Blue_Sky",
        },
    ]
    assert _is_causal_question("why is the sky blue") is True
    assert not any(_has_explainer_signal(r) for r in colour_only)
    assert search_is_weak("why is the sky blue", colour_only) is True

    explainers = colour_only + [
        {
            "title": "Why Is the Sky Blue? | NASA Space Place",
            "snippet": "Blue light is scattered in all directions by air molecules.",
            "url": "https://spaceplace.nasa.gov/blue-sky/en/",
        },
        {
            "title": "Why is the sky blue? - BBC Bitesize",
            "snippet": "The sky looks blue because blue light is scattered more.",
            "url": "https://www.bbc.co.uk/bitesize/articles/example",
        },
    ]
    assert search_is_weak("why is the sky blue", explainers) is False


def test_causal_ranking_drops_colour_pages_and_keeps_explainers(monkeypatch):
    svc = ResearchService()
    colours = [
        {
            "title": "Sky blue",
            "snippet": "A shade of cyan.",
            "url": "https://en.wikipedia.org/wiki/Sky_blue",
        },
        {
            "title": "Sky Blue Sky",
            "snippet": "An album by Wilco.",
            "url": "https://en.wikipedia.org/wiki/Sky_Blue_Sky",
        },
        {
            "title": "Blue Sky Studios",
            "snippet": "An animation studio.",
            "url": "https://en.wikipedia.org/wiki/Blue_Sky_Studios",
        },
    ]
    explainers = [
        {
            "title": "Why Is the Sky Blue? | NASA Space Place",
            "snippet": "Blue light is scattered by air molecules.",
            "url": "https://spaceplace.nasa.gov/blue-sky/en/",
        },
        {
            "title": "Why is the sky blue? - BBC Bitesize",
            "snippet": "Blue light is scattered more than red light.",
            "url": "https://www.bbc.co.uk/bitesize/articles/example",
        },
        {
            "title": "Why Is the Sky Blue? | Britannica",
            "snippet": "Shorter wavelengths are scattered more strongly.",
            "url": "https://www.britannica.com/story/why-is-the-sky-blue",
        },
    ]
    monkeypatch.setattr(svc, "_search_wikipedia", lambda *a, **k: colours)
    monkeypatch.setattr(svc, "_search_bing", lambda *a, **k: explainers)
    monkeypatch.setattr(svc, "_search_ddg_instant", lambda *a, **k: [])
    monkeypatch.setattr(svc, "_search_google", lambda *a, **k: [])
    monkeypatch.setattr(svc, "_page_text", lambda *a, **k: "")

    results = svc._search_all("why is the sky blue", 8)
    titles = " ".join(r.get("title", "") for r in results)
    assert "Sky Blue Sky" not in titles
    assert "NASA" in titles
    assert "BBC" in titles
    assert "Britannica" in titles


def test_wikipedia_keeps_body_matches_and_drops_off_topic_acronyms(monkeypatch):
    class _FakeResp:
        def __init__(self, data):
            self._data = data

        def raise_for_status(self):
            return None

        def json(self):
            return self._data

    def fake_get(url, params=None, **kwargs):
        if (params or {}).get("list") == "search":
            return _FakeResp(
                {
                    "query": {
                        "search": [
                            {
                                "title": "Robert Calef",
                                "snippet": "The American Antiquarian Society (AAS) published it.",
                            },
                            {
                                "title": "Canberra",
                                "snippet": "Canberra is the capital city of Australia.",
                            },
                        ]
                    }
                }
            )
        return _FakeResp(
            {
                "query": {
                    "pages": {
                        "1": {
                            "title": "Canberra",
                            "extract": "Canberra is the capital city of Australia.",
                        }
                    }
                }
            }
        )

    monkeypatch.setattr(research_mod, "_get", fake_get)
    svc = ResearchService()

    aas = svc._search_wikipedia("aas newington", 5)
    assert not any(r["title"] == "Robert Calef" for r in aas)

    capital = svc._search_wikipedia("capital of australia", 5)
    assert any(r["title"] == "Canberra" for r in capital)


# ═════════════════════ 2. Intent + browser routing ═════════════════════════


def test_factual_lookup_detects_acronym_questions():
    assert _looks_like_factual_lookup("what is AAS for newington") is True
    assert _looks_like_factual_lookup("do you know about aas y8 for newington") is True
    assert _looks_like_factual_lookup("What is the capital of Australia") is True
    assert _looks_like_factual_lookup("what is 2+2") is False
    assert _looks_like_factual_lookup("explain photosynthesis") is False


def test_measurement_lookups_search_but_personal_ones_do_not():
    assert _looks_like_factual_lookup("how tall is mount cook") is True
    assert _looks_like_factual_lookup("How old is the universe") is True
    assert _looks_like_factual_lookup("how far is the moon from earth") is True
    assert _looks_like_factual_lookup("how old are you") is False
    assert _looks_like_factual_lookup("how tall is it") is False
    assert _looks_like_factual_lookup("how tall is my brother") is False
    assert _looks_like_factual_lookup("how many apples do I have") is False

    intents = orch.detect_intents("how tall is mount cook")
    assert "factual_lookup" in intents
    assert (
        orch._needs_web_search(
            "how tall is mount cook", intents, False, {"google_first": True}
        )
        is True
    )


def test_aas_question_gets_factual_lookup_intent():
    intents = orch.detect_intents("what is AAS for newington")
    assert "factual_lookup" in intents


def test_simple_percentage_question_stays_local():
    intents = orch.detect_intents("What is 15% of 80?")
    assert "math" in intents, intents
    assert (
        orch._needs_web_search(
            "What is 15% of 80?", intents, False, {"google_first": True}
        )
        is False
    )


def test_factual_lookup_searches_even_without_memory():
    intents = ["factual_lookup", "explain"]
    cfg = {"google_first": True}
    assert (
        orch._needs_web_search("what is AAS for newington", intents, False, cfg) is True
    )
    # A knowledge-base hit still wins — it is the student's own material.
    assert (
        orch._needs_web_search("what is AAS for newington", intents, True, cfg) is False
    )


def test_browser_target_parses_search_and_page_requests():
    assert _browser_target("open google and search for AAS Newington") == (
        "search",
        "AAS Newington",
    )
    assert _browser_target("search AAS newington in my browser") == (
        "search",
        "AAS newington",
    )
    assert _browser_target("open https://newington.nsw.edu.au") == (
        "page",
        "https://newington.nsw.edu.au",
    )
    assert _browser_target("log in to newington.nsw.edu.au") == (
        "page",
        "https://newington.nsw.edu.au",
    )
    assert _browser_target("check the page") == ("page", "")


def test_resume_phrases_only_match_short_confirmations():
    assert orch._RESUME_RE.match("done")
    assert orch._RESUME_RE.match("Done!")
    assert orch._RESUME_RE.match("done ✅")
    assert orch._RESUME_RE.match("I've logged in")
    assert orch._RESUME_RE.match("verified")
    assert not orch._RESUME_RE.match("done my homework")
    assert not orch._RESUME_RE.match("okay what is next")


# ═════════════════════ 3. Browser verification state ═══════════════════════


def test_verification_detects_google_captcha():
    svc = BrowserService()
    assert (
        svc._verification(
            {
                "url": "https://www.google.com/sorry/index",
                "text": "Our systems have detected unusual traffic",
            }
        )
        == "captcha"
    )


def test_verification_detects_login_forms(monkeypatch):
    svc = BrowserService()
    monkeypatch.setattr(svc, "_eval", lambda expr: False)
    assert (
        svc._verification(
            {
                "url": "https://portal.school.nsw.edu.au/login",
                "text": "Sign in to continue",
            }
        )
        == "login"
    )
    assert svc._verification({"url": "https://school.nsw.edu.au", "text": "Home"}) == ""


def test_verification_detects_a_password_field(monkeypatch):
    svc = BrowserService()
    monkeypatch.setattr(svc, "_eval", lambda expr: True)
    assert svc._verification({"url": "https://example.com", "text": ""}) == "login"


def test_verification_screenshot_waits_for_the_student(monkeypatch):
    svc = BrowserService()
    monkeypatch.setattr(svc, "_screenshot", lambda: "data:image/png;base64,AAA")
    monkeypatch.setattr(svc, "focus", lambda: None)
    out = svc._blocked(
        "conv-1",
        "captcha",
        {"url": "https://google.com/sorry", "title": "Verify"},
        "what is AAS for newington",
        "https://google.com/sorry",
    )
    assert out["status"] == "verification"
    assert out["screenshot"].startswith("data:image/")
    assert svc.pending("conv-1")["query"] == "what is AAS for newington"


def test_resume_keeps_pending_until_the_page_is_clear(monkeypatch):
    svc = BrowserService()
    svc._pending["conv-2"] = {
        "kind": "captcha",
        "query": "q",
        "url": "u",
        "created": time.time(),
    }
    monkeypatch.setattr(svc, "_ensure_browser", lambda: None)
    monkeypatch.setattr(
        svc,
        "_state",
        lambda: {
            "url": "https://google.com/sorry",
            "title": "",
            "text": "unusual traffic",
        },
    )
    monkeypatch.setattr(svc, "_verification", lambda state: "captcha")
    monkeypatch.setattr(svc, "_screenshot", lambda: "data:image/png;base64,BBB")
    monkeypatch.setattr(svc, "focus", lambda: None)

    out = svc.resume_check("conv-2")
    assert out["status"] == "verification"
    assert svc.pending("conv-2") is not None


def test_resume_returns_the_page_after_verification(monkeypatch):
    svc = BrowserService()
    svc._pending["conv-3"] = {
        "kind": "login",
        "query": "q",
        "url": "u",
        "created": time.time(),
    }
    monkeypatch.setattr(svc, "_ensure_browser", lambda: None)
    monkeypatch.setattr(
        svc,
        "_state",
        lambda: {"url": "https://portal/home", "title": "Home", "text": "Welcome"},
    )
    monkeypatch.setattr(svc, "_verification", lambda state: "")

    out = svc.resume_check("conv-3")
    assert out["status"] == "ok"
    assert out["text"] == "Welcome"
    assert out["pending"]["kind"] == "login"


def test_expired_pending_is_forgotten():
    svc = BrowserService()
    svc._pending["conv-4"] = {"created": time.time() - 10_000}
    assert svc.pending("conv-4") is None


def test_login_intent_opens_the_login_path_first(monkeypatch):
    svc = BrowserService()
    seen = []

    def fake_navigate(url, selector=None, timeout=15.0):
        seen.append(url)
        return {
            "url": "https://github.com/login",
            "title": "Sign in to GitHub",
            "text": "Sign in",
            "ready": "complete",
        }

    monkeypatch.setattr(svc, "_ensure_browser", lambda: None)
    monkeypatch.setattr(svc, "_navigate", fake_navigate)
    monkeypatch.setattr(svc, "_verification", lambda state: "login")
    monkeypatch.setattr(
        svc,
        "_blocked",
        lambda cid, kind, state, q, u: {
            "status": "verification",
            "kind": kind,
            "url": state["url"],
        },
    )

    out = svc.open_page(
        "github.com", "conv-5", "log in to github.com", login_intent=True
    )
    assert seen[0] == "https://github.com/login"
    assert out["status"] == "verification"
    assert out["kind"] == "login"


def test_plain_open_does_not_guess_a_login_path(monkeypatch):
    svc = BrowserService()
    seen = []

    def fake_navigate(url, selector=None, timeout=15.0):
        seen.append(url)
        return {"url": url, "title": "Home", "text": "Home", "ready": "complete"}

    monkeypatch.setattr(svc, "_ensure_browser", lambda: None)
    monkeypatch.setattr(svc, "_navigate", fake_navigate)
    monkeypatch.setattr(svc, "_verification", lambda state: "")

    out = svc.open_page("example.com", "conv-6", "open example.com")
    assert seen == ["https://example.com"]
    assert out["status"] == "ok"


# ═════════════════════ 4. Grounding prompt + citations ═════════════════════


def test_research_prompt_has_grounding_rules_and_extracts():
    results = [
        {
            "title": "AAS Newington College Scholarships",
            "snippet": "Academic Assessment Services runs the test.",
            "url": "https://practicetestsandexams.com.au/x",
            "content": "Every applicant sits a scholarship test run by AAS.",
        }
    ]
    prompt = _build_system_prompt(
        ["factual_lookup"], results, None, None, "", None, {}, None, None
    )
    assert "AAS Newington College Scholarships" in prompt
    assert "Every applicant sits a scholarship test run by AAS." in prompt
    assert "GROUNDING RULES" in prompt
    assert "Never invent citation IDs" in prompt
    assert "Stay on the exact subject asked" in prompt
    assert "use only a source whose title names that thing" in prompt


def test_empty_search_results_forbid_guessing():
    prompt = _build_system_prompt(
        ["factual_lookup"], [], None, None, "", None, {}, None, None
    )
    assert "NO USABLE SOURCES" in prompt
    assert "Do not invent an answer" in prompt


def test_factual_lookup_skips_the_tutoring_quiz_loop():
    prompt = _build_system_prompt(
        ["factual_lookup"], None, None, None, "", None, {}, None, None
    )
    assert "FACTUAL LOOKUP MODE" in prompt
    assert "MASTERY LOOP" not in prompt
    tutoring = _build_system_prompt(
        ["explain"], None, None, None, "", None, {}, None, None
    )
    assert "MASTERY LOOP" in tutoring


def test_browser_page_context_is_injected():
    prompt = _build_system_prompt(
        [], None, None, None, "", None, {}, None, None, "Live page body"
    )
    assert "LIVE BROWSER PAGE" in prompt
    assert "Live page body" in prompt
    assert "Never claim you cannot use a browser" in prompt
    assert "You can open a real browser" in prompt


def test_hex_citation_ids_are_stripped_from_the_stream():
    flt = _CitationIdFilter()
    chunks = ["Founded in 1888, ", "[77", "143f", "7e", "]. It is in Sydney [1]."]
    out = "".join(flt.feed(c) for c in chunks) + flt.flush()
    assert "[77143f7e]" not in out
    assert "Founded in 1888" in out
    assert "[1]" in out


def test_numeric_and_year_brackets_survive_the_citation_filter():
    flt = _CitationIdFilter()
    out = (
        "".join(flt.feed(c) for c in ["Nile [1], ", "[2024]", " and [2]."])
        + flt.flush()
    )
    assert "[1]" in out
    assert "[2024]" in out
    assert "[2]" in out


def test_unknown_numeric_citations_are_stripped_when_sources_exist():
    flt = _CitationIdFilter({1, 2})
    out = "".join(flt.feed(c) for c in ["Nile [1] ", "and [99]."]) + flt.flush()
    assert "[1]" in out
    assert "[99]" not in out


def test_rss_pubdate_is_normalised_for_freshness():
    assert _published_date("Thu, 04 Dec 2026 08:30:00 GMT") == "2026-12-04"
    assert _published_date("") == ""
    assert _published_date("not a date") == ""
