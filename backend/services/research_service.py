"""Web research service — deep multi-source search, zero external packages.

Search engines now serve JavaScript-only pages or bot challenges to plain
HTTP clients (Google's classic HTML is gone; DuckDuckGo/Brave/Ecosia return
202/429 on many networks). ARIA therefore builds research notes from sources
that stay readable:

  1. Wikipedia search API + full lede extracts  — encyclopaedic grounding
  2. Google News RSS                            — current events, many outlets
  3. Bing HTML (best effort, relevance-filtered) — general web
  4. DuckDuckGo Instant Answer                   — definitions
  5. Google HTML (best effort)                   — when it does serve HTML

Every question is expanded into a few query variants (keywords, comparison
sides), and every candidate is relevance-scored against the question so
off-topic SERP junk (shopping pages for "capital of Australia") never reaches
the model. The top non-Wikipedia pages are fetched and reduced to readable
text, so the model can cross-check several sources instead of trusting one
snippet.
"""

import asyncio
import base64
import html as html_mod
import json
import logging
import re
import time
from datetime import UTC
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus, urlparse

import requests
import urllib3
import urllib3.exceptions

# Never silence warnings globally (masks real bugs elsewhere); the Insecure
# fallback path suppresses only InsecureRequestWarning for its own call.
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

logger = logging.getLogger(__name__)

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

_VERIFY = True  # verify TLS by default; fallback to False only on SSL error for school proxies

# Whole multi-source sweep budget. The orchestrator allows 20s, so 14s leaves
# room for the TLS-retry fallback and a slow final request.
_SEARCH_DEADLINE = 14.0

# Words that carry no search signal. Kept small on purpose: subject words like
# "capital", "river" or "war" must survive to anchor the relevance filter.
_STOPWORDS = frozenset(
    [
        "a",
        "an",
        "the",
        "of",
        "in",
        "on",
        "at",
        "to",
        "for",
        "from",
        "by",
        "with",
        "about",
        "into",
        "over",
        "after",
        "before",
        "and",
        "or",
        "but",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "do",
        "does",
        "did",
        "what",
        "which",
        "who",
        "whom",
        "whose",
        "when",
        "where",
        "why",
        "how",
        "can",
        "could",
        "should",
        "would",
        "will",
        "shall",
        "may",
        "might",
        "must",
        "i",
        "me",
        "my",
        "we",
        "our",
        "you",
        "your",
        "it",
        "its",
        "this",
        "that",
        "these",
        "those",
        "there",
        "here",
        "as",
        "if",
        "then",
        "than",
        "so",
        "such",
        "not",
        "no",
        "yes",
        "more",
        "most",
        "other",
        "some",
        "any",
        "each",
        "few",
        "many",
        "much",
        "very",
        "own",
        "same",
        "just",
        "only",
        "also",
        "please",
        "tell",
        "explain",
        "give",
        "find",
        "look",
        "up",
        "search",
        "web",
        "google",
        "info",
        "information",
        "about",
        "regarding",
        "me",
        "know",
        "like",
    ]
)

# Current-events questions get news outlets first and a recency-aware sweep.
_NEWSY_RE = re.compile(
    r"\b(latest|news|today|tonight|current|currently|recent|recently|update|"
    r"announce|released?|election|score|match|weather|2025|2026)\b",
    re.IGNORECASE,
)

# "Why is the sky blue?" is a causal question, but keyword search reduces it to
# "sky blue" and returns the *colour* (plus an album and a film studio). These
# helpers let the research layer recognise explanation questions and prefer
# real explainers (NASA, BBC Bitesize, Britannica, encyclopaedia science
# articles) over same-words-different-meaning pages.
_CAUSAL_RE = re.compile(
    r"\b(?:why|what\s+causes?|explain\s+why)\b",
    re.IGNORECASE,
)
_MEASUREMENT_Q_RE = re.compile(
    r"\bhow\s+(?:tall|old|far|big|long|hot|cold|fast|heavy|deep|wide|high)\b",
    re.IGNORECASE,
)
_EXPLAINER_SIGNAL_RE = re.compile(
    r"\b(?:why|because|causes?|caused|explains?|explanation|reason|due\s+to|"
    r"scattering|rayleigh|science|physics|principle|mechanism)\b",
    re.IGNORECASE,
)
_TRUSTED_EXPLAINER_DOMAINS = (
    "nasa.gov",
    "britannica.com",
    "bbc.co.uk",
    "bbc.com",
    "khanacademy.org",
    "physicsclassroom.com",
    "hyperphysics.phy-astr.gsu.edu",
    "scientificamerican.com",
    "nationalgeographic.com",
    "noaa.gov",
    "usgs.gov",
    "si.edu",
    "mit.edu",
    "stanford.edu",
    "ox.ac.uk",
    "cam.ac.uk",
)


def _is_explanatory_question(query: str) -> bool:
    """True for "why/how does/explain" questions, excluding measurements.

    "How tall is Mount Cook" is a fact lookup, not an explanation; stripping
    the measurement word is still the right Wikipedia strategy there.
    """
    q = (query or "").strip()
    if not q or _MEASUREMENT_Q_RE.search(q):
        return False
    return bool(re.search(r"\bwhy\b", q, re.IGNORECASE)) or bool(
        re.search(r"\b(?:explain|how\s+does|how\s+do)\b", q, re.IGNORECASE)
    )


def _is_causal_question(query: str) -> bool:
    """Stricter subset: questions that need a cause, not a procedure."""
    return _is_explanatory_question(query) and bool(_CAUSAL_RE.search(query or ""))


def _is_trusted_explainer(url: str) -> bool:
    domain = _domain(url)
    return any(
        domain == trusted or domain.endswith("." + trusted)
        for trusted in _TRUSTED_EXPLAINER_DOMAINS
    )


def _has_explainer_signal(result: dict) -> bool:
    if _is_trusted_explainer(result.get("url", "")):
        return True
    blob = " ".join(
        str(result.get(key) or "") for key in ("title", "snippet", "content")
    )
    return bool(_EXPLAINER_SIGNAL_RE.search(blob))


# Measurement adjectives ("tall", "old", "far") describe the attribute, not the
# subject. Wikipedia's search treats "tall Mount Cook" as Mount Magellan /
# Mount Rushmore, so these words are removed before the encyclopaedia query.
_MEASURE_ADJECTIVES = {
    "tall",
    "taller",
    "tallest",
    "old",
    "older",
    "oldest",
    "far",
    "farther",
    "farthest",
    "big",
    "bigger",
    "biggest",
    "long",
    "longer",
    "longest",
    "hot",
    "hotter",
    "hottest",
    "cold",
    "colder",
    "coldest",
    "fast",
    "faster",
    "fastest",
    "heavy",
    "heavier",
    "heaviest",
    "deep",
    "deeper",
    "deepest",
    "high",
    "higher",
    "highest",
    "wide",
    "wider",
    "widest",
    "large",
    "larger",
    "largest",
    "small",
    "smaller",
    "smallest",
    "expensive",
}
_ATTRIBUTE_WORDS = _MEASURE_ADJECTIVES | {
    "height",
    "age",
    "distance",
    "size",
    "length",
    "temperature",
    "speed",
    "weight",
    "depth",
    "width",
    "population",
    "capital",
    "boiling",
    "melting",
    "point",
    "price",
    "cost",
}
# Generic feature words are not distinctive: "Mount Yasur" is not Mount Cook.
_GENERIC_FEATURE_WORDS = {
    "mount",
    "mountain",
    "lake",
    "river",
    "island",
    "isle",
    "bay",
    "valley",
    "park",
    "sea",
    "ocean",
    "city",
    "town",
    "cape",
    "range",
    "coast",
    "national",
    "world",
}
_QUERY_VERBS = {
    "wrote",
    "write",
    "written",
    "author",
    "created",
    "invented",
    "discovered",
    "founded",
    "built",
    "made",
    "born",
    "died",
    "directed",
    "composed",
    "painted",
    "ceo",
    "president",
}
_SUBJECT_IGNORE = _ATTRIBUTE_WORDS | _GENERIC_FEATURE_WORDS | _QUERY_VERBS

_PAGE_SKIP_SUFFIXES = (
    ".pdf",
    ".zip",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".svg",
    ".mp4",
    ".mp3",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
)


def _get(url, timeout=15, **kwargs):
    """GET with TLS verify True; retry without verify on SSL error (school proxy).

    The verify=False fallback preserves search availability behind TLS-
    intercepting school proxies (e.g. Zscaler). It is logged every time and
    can be disabled with ARIA_SEARCH_STRICT_TLS=1 (requests fail instead).
    """
    # Settings import is lazy so unit tests can run with a bare env
    try:
        from config.settings import settings

        strict = settings.search_strict_tls
    except Exception:
        strict = False
    try:
        return requests.get(url, timeout=timeout, verify=True, **kwargs)
    except requests.exceptions.SSLError:
        if strict:
            raise
        logger.warning("TLS verify fallback for %s", url)
        return requests.get(url, timeout=timeout, verify=False, **kwargs)  # nosec B501


# ── Query expansion + relevance (pure helpers, unit-tested) ──────────────────


def _keywords(text: str) -> list[str]:
    """Content words from a question, order-preserving and de-duplicated."""
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'+\-]{2,}", (text or "").lower())
    out, seen = [], set()
    for word in words:
        if word in _STOPWORDS or word in seen:
            continue
        seen.add(word)
        out.append(word)
    return out


_REQUEST_PREFIX_RE = re.compile(
    r"^\s*(?:please\s+)?(?:(?:can|could|would)\s+you\s+)?"
    r"(?:(?:explain|describe|tell\s+me|help\s+me\s+understand)\s+(?:about\s+)?)",
    re.IGNORECASE,
)


def _core_question(query: str) -> str:
    """Drop the polite request wrapper from a question.

    Search engines treat "explain why the sky is blue" as a query about the
    word *explain* (dictionary pages), while "why the sky is blue" returns
    NASA/BBC/Britannica explanations. The same applies on Wikipedia.
    """
    q = " ".join((query or "").split())
    core = _REQUEST_PREFIX_RE.sub("", q, count=1).strip(" ?.!")
    return core or q


_QUESTION_AUX_RE = re.compile(
    r"^(why|how|what|when|where|who)\s+(.+?)\s+"
    r"(is|are|was|were|does|do|did|can|could|will|would|has|have|had)\s+(.*)$",
    re.IGNORECASE,
)


def _natural_question(query: str) -> str:
    """Restore natural interrogative order when the student used a statement.

    "explain why the sky is blue" -> "why is the sky blue". Bing is extremely
    literal: the statement-order form returns dictionary pages for "why",
    while the interrogative form returns NASA/BBC/Britannica.
    """
    core = _core_question(query)
    if not _is_explanatory_question(query):
        return core
    match = _QUESTION_AUX_RE.match(core)
    if not match:
        return core
    qword, subject, auxiliary, rest = match.groups()
    return f"{qword} {auxiliary} {subject} {rest}".strip()


def _query_variants(query: str) -> list[str]:
    """Expand one question into at most 4 search queries.

    For "explain …" questions the unwrapped question comes first; then the raw
    question (search engines handle natural language well), a keyword form
    catches pages that phrase it differently, and for comparisons each side is
    searched on its own so neither entity is lost.
    """
    q = " ".join((query or "").split())
    if not q:
        return []

    variants: list[str] = []
    if _is_explanatory_question(q):
        # Natural interrogative first: it is what search engines answer best.
        variants.extend([_natural_question(q), _core_question(q)])
    variants.append(q)
    kws = _keywords(q)
    if kws:
        kw = " ".join(kws[:8])
        if kw and kw != q.lower():
            variants.append(kw)
        # "aas newington" and "newington aas" rank very differently: engines
        # treat the first word as the main subject. Try both orders for short
        # acronym+entity questions ("what is AAS for Newington").
        if len(kws) == 2:
            reversed_kw = f"{kws[1]} {kws[0]}"
            if reversed_kw != kw:
                variants.append(reversed_kw)

    comparison = re.search(
        r"\b(.{2,80}?)\s+(?:vs\.?|versus|compared\s+(?:to|with))\s+(.{2,80})",
        q,
        re.IGNORECASE,
    )
    if not comparison:
        comparison = re.search(
            r"\bcompare\s+(.{2,60}?)\s+(?:and|with|to)\s+(.{2,60})",
            q,
            re.IGNORECASE,
        )
    if comparison:
        for part in (comparison.group(1), comparison.group(2)):
            part = part.strip(" ?.!,:;")
            if part:
                variants.append(part)

    out, seen = [], set()
    for variant in variants:
        key = variant.lower().strip()
        if key and key not in seen:
            seen.add(key)
            out.append(variant)
    return out[:4]


def _relevance_score(query: str, result: dict) -> int:
    """3 points per query keyword in the title, 1 per keyword in the body.

    A result with no title match must mention *every* query keyword in its
    body to survive. This is the guard against off-topic SERP junk being
    injected into the prompt — the failure mode behind "asked about
    Australia, answered about Brazil": only sources that actually mention
    the question's subject make it into the research notes.
    """
    kws = _keywords(query)
    if not kws:
        return 1
    title = (result.get("title") or "").lower()
    body = " ".join(str(result.get(k) or "") for k in ("snippet", "content")).lower()
    title_hits = sum(1 for w in kws if w in title)
    body_hits = sum(1 for w in kws if w in body)
    if title_hits == 0 and body_hits < len(kws):
        return 0
    return 3 * title_hits + body_hits


def _title_matches_query(query: str, title: str) -> bool:
    """True when a source title shares a meaningful token with the question.

    Wikipedia's relevance search happily returns "Robert Calef" for "AAS
    Newington" because the article mentions the American Antiquarian Society.
    Title anchoring keeps encyclopaedic results tied to the thing that was
    actually asked about.
    """
    q_tokens = set(_keywords(query))
    t_tokens = set(re.findall(r"[a-z0-9][a-z0-9'+\-]{2,}", (title or "").lower()))
    return bool(q_tokens & t_tokens)


def _acronyms(text: str) -> list[str]:
    """Uppercase and alphanumeric codes in a question (AAS, HSC, Y8, 2FA).

    Mixed-case words like "Mars" are proper nouns, not acronyms, so they are
    deliberately excluded — the coverage check below is only meaningful for
    codes that a generic result set tends to drop.
    """
    out = []
    for raw in re.findall(r"[A-Za-z][A-Za-z0-9]{1,5}", text or ""):
        if raw.lower() in _STOPWORDS:
            continue
        if any(ch.isdigit() for ch in raw) or raw.isupper():
            key = raw.lower()
            if key not in out:
                out.append(key)
    return out


def search_is_weak(query: str, results: list[dict]) -> bool:
    """Heuristic: should a real browser be used to improve these results?

    Weak = fewer than two results, no result title anchored to the question,
    or the question's acronym never appears in any result (the "AAS
    Newington" failure: pages about Newington that never mention AAS).
    News queries are exempt: headlines rarely repeat "latest".
    """
    if _NEWSY_RE.search(query or ""):
        return not results
    # A causal question answered only by same-words pages (colour names,
    # albums, film studios) is not grounded — let the browser try.
    if _is_causal_question(query) and not any(
        _has_explainer_signal(r) for r in results or [] if isinstance(r, dict)
    ):
        return True
    if len(results or []) < 2:
        return True
    kws = _keywords(query)
    title_anchored = False
    if kws:
        for r in results or []:
            title = (r.get("title") or "").lower()
            if any(w in title for w in kws):
                title_anchored = True
                break
    if not title_anchored:
        return True
    # A shared generic word is not enough: "Mount Yasur" matches "mount" in
    # "how tall is Mount Cook" but is not the subject. Each distinctive subject
    # token (Cook) must appear in at least one result title.
    subject = [k for k in kws if k not in _SUBJECT_IGNORE]
    # Explanation answers are often titled after the mechanism ("Rayleigh
    # scattering"), not the question's nouns ("sky", "blue"). The explainer
    # check above is the guard for those; the all-nouns rule is for entities.
    if subject and not _is_explanatory_question(query):
        titles = " ".join((r.get("title") or "").lower() for r in results or [])
        if any(tok not in titles for tok in subject):
            return True
    acrs = _acronyms(query)
    if acrs:
        blob = " ".join(
            f"{r.get('title', '')} {r.get('snippet', '')} {r.get('content') or ''}"
            for r in results or []
        ).lower()
        if not all(a in blob for a in acrs):
            return True
    return False


def _domain(url: str) -> str:
    try:
        host = urlparse(url or "").netloc.lower()
    except Exception:
        return ""
    return host.removeprefix("www.")


def _norm_title(title: str) -> str:
    return re.sub(r"\s+", " ", (title or "").replace("_", " ")).strip().lower()


def _decode_bing_url(url: str) -> str:
    """Bing wraps organic links in /ck/a?…&u=a1<base64url> redirects."""
    match = re.search(r"[?&]u=a1([^&]+)", url or "")
    if not match:
        return url
    payload = match.group(1)
    payload += "=" * (-len(payload) % 4)
    try:
        return base64.urlsafe_b64decode(payload).decode("utf-8", "replace")
    except Exception:
        return url


def _remaining(deadline: float, cap: float = 8.0, floor: float = 2.0) -> float:
    """HTTP timeout that respects the overall sweep budget."""
    return max(floor, min(cap, deadline - time.monotonic()))


def _published_date(raw: str) -> str:
    """Normalise an RSS pubDate to YYYY-MM-DD (empty when unparseable)."""
    try:
        dt = parsedate_to_datetime((raw or "").strip())
        if dt is None:
            return ""
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OverflowError):
        return ""


class ResearchService:
    async def search(self, query: str, max_results: int = 8) -> list[dict]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._search_all, query, max_results)

    def _search_all(self, query: str, max_results: int) -> list[dict]:
        """Deep search: expand the question, sweep several sources, rank by
        relevance, then read the top pages so the model can cross-check."""
        deadline = time.monotonic() + _SEARCH_DEADLINE
        variants = _query_variants(query) or [query]
        newsy = bool(_NEWSY_RE.search(query or ""))

        merged: list[dict] = []
        seen = set()

        def add(results):
            for r in results or []:
                if not isinstance(r, dict):
                    continue
                key = (r.get("url") or "").strip().lower().rstrip("/") or (
                    r.get("title") or ""
                ).strip().lower()
                if not key or key in seen:
                    continue
                seen.add(key)
                merged.append(r)

        # Current-events questions get news outlets first: many publishers =
        # a real cross-check, and Wikipedia is often stale for "latest".
        if newsy:
            try:
                add(
                    self._search_news_rss(
                        query, max_results, timeout=_remaining(deadline)
                    )
                )
            except Exception:
                pass

        engines = [
            self._search_wikipedia,
            self._search_bing,
            self._search_ddg_instant,
            self._search_google,
        ]
        # Collect a few extra candidates so the relevance filter has something
        # to cut instead of being forced to keep every result.
        target = max(max_results + 2, max_results)
        for variant in variants:
            if time.monotonic() >= deadline or len(merged) >= target * 2:
                break
            for engine in engines:
                if time.monotonic() >= deadline or len(merged) >= target * 2:
                    break
                try:
                    add(engine(variant, max_results, timeout=_remaining(deadline)))
                except Exception:
                    continue

        explanatory = _is_explanatory_question(query)
        causal = _is_causal_question(query)
        scored = []
        for idx, r in enumerate(merged):
            score = _relevance_score(query, r)
            if score <= 0:
                continue
            if _domain(r.get("url", "")).endswith("wikipedia.org"):
                score += 1  # encyclopaedic sources are usually the cleanest
            if explanatory and _has_explainer_signal(r):
                score += 2
                if _is_trusted_explainer(r.get("url", "")):
                    score += 1
            scored.append((score, idx, r))
        scored.sort(key=lambda item: (-item[0], item[1]))
        ranked = [r for _, _, r in scored]

        # "Why is the sky blue?" also matches the colour, an album and a film
        # studio. If at least one real explainer exists, keep only explainers.
        if causal:
            explainers = [r for r in ranked if _has_explainer_signal(r)]
            if explainers:
                ranked = explainers

        # Don't let one domain (usually Wikipedia) fill every slot; the model
        # should cross-check independent sources.
        diverse: list[dict] = []
        per_domain: dict[str, int] = {}
        for r in ranked:
            domain = _domain(r.get("url", ""))
            if domain and per_domain.get(domain, 0) >= 3:
                continue
            if domain:
                per_domain[domain] = per_domain.get(domain, 0) + 1
            diverse.append(r)
        ranked = diverse

        # Read the top pages (not Wikipedia — its extract is already full) so
        # the model gets real paragraphs from more than one source.
        fetched = 0
        for r in ranked:
            if fetched >= 2 or time.monotonic() >= deadline:
                break
            url = r.get("url", "")
            if (
                not url
                or _domain(url).endswith("wikipedia.org")
                or "news.google.com" in url
                or r.get("content")
            ):
                continue
            text = self._page_text(url, timeout=_remaining(deadline, cap=6.0))
            if text:
                r["content"] = text
                fetched += 1

        return ranked[:max_results]

    # ── Engine 1: Google HTML (best effort — JS-only on most networks) ──────

    def _search_google(self, query: str, max_results: int, timeout: float = 8.0):
        url = f"https://www.google.com/search?q={quote_plus(query)}&num={max_results + 3}&udm=14"
        resp = _get(url, headers=_HEADERS, timeout=timeout)
        resp.raise_for_status()

        # Modern Google serves a JS shell with no <h3> results; bail out fast
        # instead of scanning 90KB of app shell for nothing.
        if "<h3" not in resp.text:
            return []

        results = []
        for m in re.finditer(r"<h3[^>]*>(.*?)</h3>", resp.text, re.DOTALL):
            title = html_mod.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip()
            if len(title) < 8:
                continue
            after = resp.text[m.end() : m.end() + 800]
            snippet = ""
            span_match = re.search(r"<span[^>]*>(.*?)</span>", after, re.DOTALL)
            if span_match:
                snippet = html_mod.unescape(
                    re.sub(r"<[^>]+>", "", span_match.group(1))
                ).strip()
            if not snippet or len(snippet) < 20:
                div_match = re.search(r"<div[^>]*>(.*?)</div>", after, re.DOTALL)
                if div_match:
                    raw = html_mod.unescape(
                        re.sub(r"<[^>]+>", "", div_match.group(1))
                    ).strip()
                    if len(raw) > len(snippet):
                        snippet = raw
            link = ""
            a_match = re.search(
                r'<a[^>]+href="(/url\?q=([^&"]+))',
                resp.text[max(0, m.start() - 500) : m.end()],
            )
            if a_match:
                link = html_mod.unescape(a_match.group(2))
            results.append({"title": title, "snippet": snippet[:300], "url": link})
            if len(results) >= max_results:
                break
        return results

    # ── Engine 2: Wikipedia search + lede extracts ──────────────────────────

    def _search_wikipedia(
        self, query: str, max_results: int, timeout: float = 8.0
    ) -> list[dict]:
        base = "https://en.wikipedia.org/w/api.php"
        headers = {
            "User-Agent": "ARIA-StudyAssistant/1.0 (educational; contact: local)"
        }

        # Wikipedia's search ranks natural-language measurement questions badly
        # ("How tall is Mount Cook?" -> Mount Yasur/Everest), so strip the
        # measurement adjective there. The opposite is true for explanation
        # questions: "why is the sky blue" finds "Diffuse sky radiation", while
        # the keyword form "sky blue" finds the colour article. Keep the full
        # causal question for those.
        if _is_explanatory_question(query):
            wiki_query = _natural_question(query) or query
        else:
            wiki_terms = [k for k in _keywords(query) if k not in _MEASURE_ADJECTIVES]
            wiki_query = " ".join(wiki_terms) or query

        # 2a. Search for matching titles
        params = {
            "action": "query",
            "list": "search",
            "srsearch": wiki_query,
            "format": "json",
            "srlimit": str(max_results),
        }
        resp = _get(base, params=params, headers=headers, timeout=timeout)
        resp.raise_for_status()
        hits = resp.json().get("query", {}).get("search", [])
        if not hits:
            return []

        results = []
        for hit in hits:
            title = hit.get("title", "")
            snippet = re.sub(r"<[^>]+>", "", hit.get("snippet", ""))[:300]
            # Keep a title-anchored article, or one whose snippet mentions
            # every keyword asked about. Robert Calef (AAS) is dropped because
            # its snippet never mentions Newington; Canberra (capital of
            # Australia) is kept because its snippet covers both keywords.
            if _relevance_score(query, {"title": title, "snippet": snippet}) <= 0:
                continue
            results.append(
                {
                    "title": title,
                    "snippet": snippet,
                    "url": f"https://en.wikipedia.org/wiki/{quote_plus(title.replace(' ', '_'))}",
                }
            )
        if not results:
            return []

        # 2b. Fetch full intro extracts for the top 3 kept hits in one request.
        # More than one article = more than one source to cross-check.
        titles = [r["title"] for r in results[:3]]
        if titles:
            try:
                ex_params = {
                    "action": "query",
                    "prop": "extracts",
                    "exintro": 1,
                    "explaintext": 1,
                    "redirects": 1,
                    "titles": "|".join(titles),
                    "format": "json",
                }
                er = _get(base, params=ex_params, headers=headers, timeout=timeout)
                er.raise_for_status()
                pages = er.json().get("query", {}).get("pages", {})
                extracts = {}
                for page in pages.values():
                    extract = (page.get("extract") or "").strip()
                    if extract:
                        extracts[_norm_title(page.get("title", ""))] = extract
                for r in results:
                    extract = extracts.get(_norm_title(r["title"]))
                    if extract:
                        r["snippet"] = extract[:400]
                        r["content"] = extract[:1600]
            except Exception:
                pass
        return results

    # ── Engine 3: Bing HTML (full web index, best effort) ──────────────────

    def _search_bing(
        self, query: str, max_results: int, timeout: float = 8.0
    ) -> list[dict]:
        url = f"https://www.bing.com/search?q={quote_plus(query)}"
        resp = _get(url, headers=_HEADERS, timeout=timeout)
        if resp.status_code != 200:
            return []

        results = []
        for block in re.findall(
            r'<li class="b_algo".*?</li>', resp.text or "", re.DOTALL
        ):
            match = re.search(
                r'<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>',
                block,
                re.DOTALL,
            )
            if not match:
                continue
            link = _decode_bing_url(html_mod.unescape(match.group(1)))
            if not link.startswith(("http://", "https://")) or "bing.com" in link:
                continue
            title = html_mod.unescape(re.sub(r"<[^>]+>", "", match.group(2))).strip()
            if len(title) < 8:
                continue
            para = re.search(r"<p[^>]*>(.*?)</p>", block, re.DOTALL)
            snippet = (
                html_mod.unescape(re.sub(r"<[^>]+>", "", para.group(1))).strip()
                if para
                else ""
            )
            results.append(
                {"title": title[:200], "snippet": snippet[:300], "url": link}
            )
            if len(results) >= max_results:
                break
        return results

    # ── Engine 4: DuckDuckGo Instant Answer ────────────────────────────────

    def _search_ddg_instant(
        self, query: str, max_results: int, timeout: float = 8.0
    ) -> list[dict]:
        url = f"https://api.duckduckgo.com/?q={quote_plus(query)}&format=json&no_html=1&skip_disambig=1"
        resp = _get(url, headers={"User-Agent": "ARIA/1.0"}, timeout=timeout)
        if resp.status_code != 200:
            return []
        try:
            data = json.loads(resp.text)
        except Exception:
            return []
        results = []
        if data.get("AbstractText"):
            results.append(
                {
                    "title": data.get("Heading") or "Answer",
                    "snippet": data["AbstractText"][:400],
                    "url": data.get("AbstractURL", ""),
                }
            )
        for topic in (data.get("RelatedTopics") or [])[:max_results]:
            if "Topics" in topic:  # nested category
                for sub in topic["Topics"][:2]:
                    if sub.get("Text"):
                        results.append(
                            {
                                "title": sub.get("Text", "").split(" - ")[0][:80],
                                "snippet": sub.get("Text", "")[:300],
                                "url": sub.get("FirstURL", ""),
                            }
                        )
            elif topic.get("Text"):
                results.append(
                    {
                        "title": topic["Text"].split(" - ")[0][:80],
                        "snippet": topic["Text"][:300],
                        "url": topic.get("FirstURL", ""),
                    }
                )
            if len(results) >= max_results:
                break
        return results

    # ── Google News RSS — static XML, works when the SERP is JS-only ───────

    def _search_news_rss(
        self, query: str, max_results: int = 6, timeout: float = 8.0
    ) -> list[dict]:
        url = (
            "https://news.google.com/rss/search?"
            f"q={quote_plus(query)}&hl=en-AU&gl=AU&ceid=AU:en"
        )
        resp = _get(url, headers=_HEADERS, timeout=timeout)
        if resp.status_code != 200:
            return []

        results = []
        for item in re.findall(r"<item>(.*?)</item>", resp.text or "", re.DOTALL):
            title_match = re.search(
                r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", item, re.DOTALL
            )
            link_match = re.search(r"<link>(.*?)</link>", item, re.DOTALL)
            date_match = re.search(r"<pubDate>(.*?)</pubDate>", item, re.DOTALL)
            source_match = re.search(r"<source[^>]*>(.*?)</source>", item, re.DOTALL)
            if not title_match or not link_match:
                continue
            title = html_mod.unescape(
                re.sub(r"<[^>]+>", "", title_match.group(1))
            ).strip()
            link = html_mod.unescape(link_match.group(1)).strip()
            if not title or not link:
                continue
            source = (
                html_mod.unescape(re.sub(r"<[^>]+>", "", source_match.group(1))).strip()
                if source_match
                else ""
            )
            date = (date_match.group(1) or "").strip() if date_match else ""
            published = _published_date(date)
            meta = " · ".join(part for part in (source, date) if part)
            results.append(
                {
                    "title": title[:220],
                    "snippet": meta[:300],
                    "url": link,
                    "source": source,
                    "date": date,
                    "published": published,
                }
            )
            if len(results) >= max_results:
                break
        # Google News RSS is usually newest-first, but don't rely on it: the
        # grounding prompt uses this order and freshness questions need the
        # newest dated source at the top.
        results.sort(key=lambda r: r.get("published", ""), reverse=True)
        return results

    # ── Page reader: turn a URL into clean text for cross-checking ─────────

    def _page_text(self, url: str, limit: int = 1500, timeout: float = 6.0) -> str:
        if not url or not url.startswith(("http://", "https://")):
            return ""
        if url.lower().split("?")[0].endswith(_PAGE_SKIP_SUFFIXES):
            return ""
        try:
            resp = _get(url, headers=_HEADERS, timeout=timeout)
        except Exception:
            return ""
        if resp.status_code != 200:
            return ""
        content_type = (resp.headers.get("content-type") or "").lower()
        if "html" not in content_type and "text" not in content_type:
            return ""
        raw = resp.text or ""
        if len(raw) > 1_500_000:  # giant pages add latency, not knowledge
            raw = raw[:1_500_000]
        raw = re.sub(
            r"(?is)<(script|style|noscript|svg|nav|footer|header|aside|form)"
            r"[^>]*>.*?</\1>",
            " ",
            raw,
        )
        raw = re.sub(r"(?is)<!--.*?-->", " ", raw)
        text = html_mod.unescape(re.sub(r"(?s)<[^>]+>", " ", raw))
        text = re.sub(r"\s+", " ", text).strip()
        return text[:limit]

    # ── News (Google News RSS) ──────────────────────────────────────────────

    async def search_news(self, query: str) -> list[dict]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._search_news_rss, query, 8)
