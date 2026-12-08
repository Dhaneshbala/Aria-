"""Citation service — Programmatic citation parsing and source grounding.

Extracts structured citations from LLM output, validates them against
available sources, and provides citation metadata for frontend display.
"""

import logging
import re

logger = logging.getLogger(__name__)


class Citation:
    """Represents a single citation reference."""

    def __init__(
        self,
        index: int,
        text: str,
        source_type: str,
        source_url: str = "",
        source_title: str = "",
        snippet: str = "",
        page: int | None = None,
        source_date: str = "",
    ):
        self.index = index
        self.text = text
        self.source_type = source_type  # web, kb, document, youtube, memory
        self.source_url = source_url
        self.source_title = source_title
        self.snippet = snippet
        self.page = page
        self.source_date = source_date

    def to_dict(self):
        d = {
            "index": self.index,
            "text": self.text,
            "source_type": self.source_type,
            "source_url": self.source_url,
            "source_title": self.source_title,
            "snippet": self.snippet,
        }
        if self.page is not None:
            d["page"] = self.page
        if self.source_date:
            d["source_date"] = self.source_date
        return d


class CitationService:
    """Parse and manage citations in LLM responses."""

    # Pattern for [N] style citations
    CITATION_PATTERN = re.compile(r"\[(\d+)\]")
    # Pattern for page citations like "page 3" or "p. 3"
    PAGE_PATTERN = re.compile(r"(?:page|p\.?)\s*(\d+)", re.IGNORECASE)

    def __init__(self):
        self.sources: list[dict] = []
        self.citations: list[Citation] = []

    def register_sources(
        self,
        web_results: list[dict] | None = None,
        kb_results: list[dict] | None = None,
        doc_content: str | None = None,
        youtube_results: dict | None = None,
        memory_context: str | None = None,
        cross_check: list[dict] | None = None,
    ):
        """Register all available sources for citation mapping."""
        self.sources = []
        self.citations = []
        idx = 1

        # Web search results
        if web_results:
            for r in web_results[:8]:
                self.sources.append(
                    {
                        "index": idx,
                        "type": "web",
                        "title": r.get("title", ""),
                        "url": r.get("url", ""),
                        "snippet": r.get("snippet", "")[:300],
                        "content": (r.get("content") or "")[:2000],
                        "date": r.get("published") or r.get("date") or "",
                    }
                )
                idx += 1

        # Cross-check results (if different from web results)
        if cross_check:
            existing_urls = {s.get("url") for s in self.sources if s.get("url")}
            for r in cross_check[:4]:
                url = r.get("url", "")
                if url and url not in existing_urls:
                    self.sources.append(
                        {
                            "index": idx,
                            "type": "web",
                            "title": r.get("title", ""),
                            "url": url,
                            "snippet": r.get("snippet", "")[:300],
                            "content": (r.get("content") or "")[:2000],
                            "date": r.get("published") or r.get("date") or "",
                            "role": "cross-check",
                        }
                    )
                    existing_urls.add(url)
                    idx += 1

        # Knowledge base results
        if kb_results:
            for r in kb_results[:5]:
                self.sources.append(
                    {
                        "index": idx,
                        "type": "kb",
                        "title": r.get("metadata", {}).get("source", "Knowledge Base"),
                        "collection": r.get("collection", ""),
                        "snippet": r.get("text", "")[:200],
                        "content": r.get("text", "")[:2000],
                        "score": r.get("score", 0),
                    }
                )
                idx += 1

        # Document content
        if doc_content:
            pages = self._extract_pages(doc_content)
            for page_num, page_text in pages[:10]:
                self.sources.append(
                    {
                        "index": idx,
                        "type": "document",
                        "title": f"Document (page {page_num})",
                        "page": page_num,
                        "snippet": page_text[:200],
                        "content": page_text[:2000],
                    }
                )
                idx += 1

        # YouTube
        if youtube_results and not youtube_results.get("error"):
            self.sources.append(
                {
                    "index": idx,
                    "type": "youtube",
                    "title": youtube_results.get("title", "YouTube Video"),
                    "url": f"https://youtube.com/watch?v={youtube_results.get('video_id', '')}",
                    "snippet": youtube_results.get("transcript", "")[:200],
                    "content": youtube_results.get("transcript", "")[:2000],
                }
            )
            idx += 1

    def parse_citations(self, text: str) -> tuple[str, list[Citation]]:
        """Parse [N] citations from LLM output and return cleaned text + citation objects."""
        citations = []
        seen_indices = set()

        for match in self.CITATION_PATTERN.finditer(text):
            idx = int(match.group(1))
            if idx in seen_indices:
                continue
            seen_indices.add(idx)

            # Find matching source
            source = next((s for s in self.sources if s["index"] == idx), None)
            if source:
                citation = Citation(
                    index=idx,
                    text=match.group(0),
                    source_type=source.get("type", "unknown"),
                    source_url=source.get("url", ""),
                    source_title=source.get("title", ""),
                    snippet=source.get("snippet", ""),
                    page=source.get("page"),
                    source_date=source.get("date", ""),
                )
                citations.append(citation)

        self.citations = citations
        return text, citations

    def sanitize_text(self, text: str) -> str:
        """Remove citation markers that do not map to a registered source.

        If no sources are registered, leave the text alone: ``[1]`` may be a
        legitimate array/index in a maths or coding answer. When sources do
        exist, a ``[99]`` is a hallucinated citation and must not survive to
        the UI just because it was not in the metadata list.
        """
        if not self.sources or not text:
            return text
        valid = {source["index"] for source in self.sources}

        def _replace(match: re.Match) -> str:
            try:
                index = int(match.group(1))
            except ValueError:
                return match.group(0)
            return match.group(0) if index in valid else ""

        cleaned = self.CITATION_PATTERN.sub(_replace, text)
        cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
        return re.sub(r"\s+([,.;:!?])", r"\1", cleaned)

    def citation_coverage(self, text: str) -> dict:
        """Small diagnostic: how many citations map, and how many are bogus."""
        found = [int(m.group(1)) for m in self.CITATION_PATTERN.finditer(text or "")]
        valid = {source["index"] for source in self.sources}
        return {
            "cited": len([i for i in set(found) if i in valid]),
            "unknown": len([i for i in set(found) if i not in valid]),
            "sources": len(self.sources),
        }

    def verify_quotes(self, text: str) -> list[str]:
        """Return quoted spans (20+ chars) not found in any retrieved source.

        This is deliberately conservative: it only flags exact/near-exact
        quotations, not paraphrases. A fabricated quotation is a high-confidence
        grounding failure, so the caller can warn without pretending to do
        full claim-level fact-checking.
        """
        if not self.sources or not text:
            return []
        haystack = " ".join(
            f"{s.get('title', '')} {s.get('snippet', '')} {s.get('content', '')}"
            for s in self.sources
        )
        haystack = re.sub(r"\s+", " ", haystack).lower()
        unsupported: list[str] = []
        for match in re.finditer(r'[“"]([^”"]{20,300})[”"]', text):
            quote = re.sub(r"\s+", " ", match.group(1)).strip().lower()
            if quote and quote not in haystack:
                unsupported.append(match.group(1)[:120])
        return unsupported

    def extract_inline_citations(self, text: str) -> list[dict]:
        """Extract citations with their surrounding context for highlighting."""
        results = []
        for match in self.CITATION_PATTERN.finditer(text):
            idx = int(match.group(1))
            start = max(0, match.start() - 100)
            end = min(len(text), match.end() + 100)
            context = text[start:end]

            source = next((s for s in self.sources if s["index"] == idx), None)
            if source:
                results.append(
                    {
                        "index": idx,
                        "context": context,
                        "source_type": source.get("type", "unknown"),
                        "source_title": source.get("title", ""),
                        "source_url": source.get("url", ""),
                    }
                )
        return results

    def get_source_list(self) -> list[dict]:
        """Get all registered sources as a list for frontend display."""
        return [
            {
                "index": s["index"],
                "type": s.get("type", "unknown"),
                "title": s.get("title", ""),
                "url": s.get("url", ""),
                "snippet": s.get("snippet", "")[:200],
                "page": s.get("page"),
                "date": s.get("date", ""),
                "score": s.get("score"),
            }
            for s in self.sources
        ]

    def build_citation_footer(self) -> str:
        """Build a formatted sources section for the response."""
        if not self.sources:
            return ""

        lines = ["\n\n---\n**Sources:**\n"]
        for s in self.sources:
            idx = s["index"]
            title = s.get("title", "Unknown")
            url = s.get("url", "")
            stype = s.get("type", "")

            if stype == "web" and url:
                lines.append(f"[{idx}] [{title}]({url})")
            elif stype == "kb":
                lines.append(f"[{idx}] {title} (Knowledge Base)")
            elif stype == "document":
                page = s.get("page", "?")
                lines.append(f"[{idx}] Document — page {page}")
            elif stype == "youtube":
                lines.append(f"[{idx}] {title} (YouTube)")
            else:
                lines.append(f"[{idx}] {title}")

        return "\n".join(lines)

    def _extract_pages(self, doc_text: str) -> list[tuple[int, str]]:
        """Extract page-numbered sections from document text."""
        pages = []
        # Try to split by page markers
        page_splits = re.split(r"(?:---\s*Page\s+(\d+)\s*---|Page\s+(\d+))", doc_text)

        if len(page_splits) > 1:
            current_page = 1
            for i, part in enumerate(page_splits):
                if part and part.isdigit():
                    current_page = int(part)
                elif part and part.strip():
                    pages.append((current_page, part.strip()[:500]))
        else:
            # No page markers — split into chunks
            chunk_size = 2000
            for i in range(0, len(doc_text), chunk_size):
                page_num = (i // chunk_size) + 1
                pages.append((page_num, doc_text[i : i + chunk_size]))

        return pages


def enhance_system_prompt_with_citations(base_prompt: str, sources: list[dict]) -> str:
    """Add citation instructions to the system prompt based on available sources."""
    if not sources:
        return base_prompt

    source_lines = []
    for s in sources[:8]:
        idx = s["index"]
        stype = s.get("type", "")
        title = s.get("title", "")
        url = s.get("url", "")

        if stype == "web" and url:
            source_lines.append(f"[{idx}] {title} — {url}")
        elif stype == "kb":
            source_lines.append(f"[{idx}] {title} (from Knowledge Base)")
        elif stype == "document":
            page = s.get("page", "?")
            source_lines.append(f"[{idx}] Document, page {page}")
        elif stype == "youtube":
            source_lines.append(f"[{idx}] YouTube: {title}")

    if not source_lines:
        return base_prompt

    citation_block = (
        "\n━━ CITATION SOURCES ━━\n"
        "The following sources are available for citation. "
        "When referencing information from these sources, use the format [N] "
        "where N is the source number.\n\n" + "\n".join(source_lines) + "\n\n"
        "After your answer, include a **Sources:** section listing only "
        "the sources you actually cited, with their numbers and titles.\n"
    )

    return base_prompt + citation_block
