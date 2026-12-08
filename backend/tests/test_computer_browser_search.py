"""Browser search: ARIA opens a real search in the browser it runs in.

The in-chat web search (research_service) answers inside ARIA. This is the
literal "search on the browser" path — explicit browser phrasings open a
Google results page in the Mac's default browser. A plain "search the web
for X" must NOT be hijacked into opening a browser window.
"""

import services.computer_service as comp
import services.orchestrator as orch


class _PopenRecorder:
    def __init__(self):
        self.calls = []

    def __call__(self, cmd, *args, **kwargs):
        self.calls.append(cmd)


def _run(monkeypatch, ask):
    rec = _PopenRecorder()
    monkeypatch.setattr(comp.subprocess, "Popen", rec)
    out = comp.handle(ask, {})
    assert len(rec.calls) == 1, rec.calls
    cmd = rec.calls[0]
    assert cmd[0] == "open"
    assert cmd[1].startswith("https://www.google.com/search?q=")
    return cmd[1], out


def test_open_google_and_search_opens_the_default_browser(monkeypatch):
    url, out = _run(
        monkeypatch, "open google and search for the latest Mars rover news"
    )
    assert "Mars+rover" in url
    assert "Searching Google" in out["text"]
    assert "Mars rover" in out["text"]


def test_search_the_web_in_my_browser(monkeypatch):
    url, _ = _run(monkeypatch, "search the web for photosynthesis in my browser")
    assert "photosynthesis" in url


def test_search_in_my_browser(monkeypatch):
    url, _ = _run(monkeypatch, "search in my browser for the water cycle")
    assert "water+cycle" in url


def test_open_safari_and_look_up(monkeypatch):
    url, _ = _run(monkeypatch, "open safari and look up the rock cycle")
    assert "rock+cycle" in url


def test_plain_search_asks_are_not_hijacked():
    """These stay in-chat searches — no browser window may open."""
    for ask in (
        "search the web for photosynthesis",
        "search google for photosynthesis",
        "look up photosynthesis",
        "what's the latest news about SpaceX",
    ):
        assert not any(rx.search(ask) for rx in comp._BROWSER_SEARCH_RES), ask


def test_orchestrator_routes_browser_search_to_the_computer_path():
    intents = orch.detect_intents("open google and search for mars rover")
    assert "computer" in intents, intents

    intents = orch.detect_intents("search the web for mars rover in my browser")
    assert "computer" in intents, intents

    intents = orch.detect_intents("search in my browser for the water cycle")
    assert "computer" in intents, intents


def test_plain_search_stays_an_in_chat_web_search():
    intents = orch.detect_intents("search the web for mars rover")
    assert "web_search" in intents, intents
    assert "computer" not in intents, intents
    assert (
        orch._needs_web_search("search the web for mars rover", intents, False, {})
        is True
    )


def test_browser_search_skips_the_in_chat_search():
    """The computer path replies directly — don't burn a parallel search."""
    ask = "open google and search for mars rover"
    intents = orch.detect_intents(ask)
    assert "computer" in intents, intents
    assert orch._needs_web_search(ask, intents, False, {}) is False


def test_special_characters_are_url_encoded(monkeypatch):
    url, _ = _run(monkeypatch, "open google and search for C++ vector push_back")
    assert "C%2B%2B+vector+push_back" in url
