"""Country curriculum registry (§14B).

What ARIA supports beyond NSW/Australia, and how honestly:

- **au — Australia (NSW)**: the home system. Full curated outcome lists
  (``services/nsw_curriculum_service.py``), NSW stage labels, NESA-style
  everything. This is what nothing else matches yet.
- **us / uk / cn / intl**: first-class grade labels, stage-band labels,
  currency/unit/example hints and prompt-level curriculum alignment ("US
  Grade 8 — Common Core", "England national curriculum — Year 9", "中国
  课程标准 — 八年级"). The curated NSW outcome lists do NOT apply to
  these; prompts name the country's curriculum and the grade lock
  carries over. Honest, useful, prompt-level only (documented).

Canonical levels: 0 = first school year (Kindergarten / Reception /
幼儿园大班), 1-12 = ordinary years. ``student_grade`` in config stays an
Australia-style "Year N" string — the canonical level is parsed from it
and RE-LABELLED for the account's country, so an England student set at
level 3 sees "Year 3" and a US student at level 3 sees "Grade 3".
"""

from __future__ import annotations

DEFAULT_COUNTRY = "au"

COUNTRIES: dict[str, dict] = {
    "au": {
        "name": "Australia (NSW)",
        "curriculum_system": "NSW Syllabus (NESA)",
        "default_language": "en",
        "grade_0": "Kindergarten",
        "grade_format": "Year {n}",
        "band_labels": {
            "ES1": "Early Stage 1",
            "S1": "Stage 1",
            "S2": "Stage 2",
            "S3": "Stage 3",
            "S4": "Stage 4",
            "S5": "Stage 5",
            "S6": "Stage 6",
        },
        "currency": "AUD",
        "spelling": "en-AU (-ise, colour, mum)",
        "examples": "Australian places, sports and prices",
    },
    "us": {
        "name": "United States",
        "curriculum_system": "Common Core (USA)",
        "default_language": "en",
        "grade_0": "Kindergarten",
        "grade_format": "Grade {n}",
        "band_labels": {
            "ES1": "Kindergarten",
            "S1": "Elementary · Grades 1-2",
            "S2": "Elementary · Grades 3-4",
            "S3": "Elementary · Grades 5-6",
            "S4": "Middle School · Grades 7-8",
            "S5": "High School · Grades 9-10",
            "S6": "High School · Grades 11-12",
        },
        "currency": "USD",
        "spelling": "en-US (-ize, color, mom)",
        "examples": "US places, sports and prices",
    },
    "uk": {
        "name": "United Kingdom (England)",
        "curriculum_system": "England national curriculum (DfE)",
        "default_language": "en",
        "grade_0": "Reception",
        "grade_format": "Year {n}",
        "band_labels": {
            "ES1": "Reception",
            "S1": "Key Stage 1 · Years 1-2",
            "S2": "Key Stage 2 (lower) · Years 3-4",
            "S3": "Key Stage 2 (upper) · Years 5-6",
            "S4": "Key Stage 3 · Years 7-8",
            "S5": "Key Stage 4 / GCSE · Years 9-10",
            "S6": "Key Stage 5 / A-Level · Years 11-12",
        },
        "currency": "GBP",
        "spelling": "en-GB (-ise, colour, mum)",
        "examples": "UK places, football and prices",
    },
    "cn": {
        "name": "中国 China",
        "curriculum_system": "中国课程标准（人教版风格）",
        "default_language": "zh-Hans",
        "grade_0": "幼儿园大班",
        "grade_format": "{n}年级",
        "grade_names": {
            7: "七年级（初一）",
            8: "八年级（初二）",
            9: "九年级（初三）",
            10: "高一",
            11: "高二",
            12: "高三",
        },
        "band_labels": {
            "ES1": "幼儿园大班（入学前）",
            "S1": "小学 1-2年级",
            "S2": "小学 3-4年级",
            "S3": "小学 5-6年级",
            "S4": "初中 7-8年级",
            "S5": "九年级（中考）",
            "S6": "高中（高考）",
        },
        "currency": "CNY",
        "spelling": "Simplified Chinese, Mandarin terms for maths",
        "examples": "中国 places, 单位 metric, 人民币",
    },
    "intl": {
        "name": "International / Other",
        "curriculum_system": "international school curriculum (IB-style)",
        "default_language": "en",
        "grade_0": "Reception / Kindergarten",
        "grade_format": "Level {n}",
        "band_labels": {
            "ES1": "Reception / Kindergarten",
            "S1": "Primary · early years",
            "S2": "Primary · middle",
            "S3": "Primary · upper",
            "S4": "Middle school · Grades 7-8",
            "S5": "Pre-exam · 9-10",
            "S6": "Exam years · 11-12",
        },
        "currency": "USD",
        "spelling": "neutral English",
        "examples": "everyday international examples",
    },
}

LANGUAGES: dict[str, dict] = {
    "en": {"name": "English", "ui_ready": True},
    "zh-Hans": {"name": "中文（简体）", "ui_ready": True},
    # Tuition language without translated UI chrome yet (honest frontier).
    "es": {"name": "Español", "ui_ready": False},
    "hi": {"name": "हिन्दी", "ui_ready": False},
    "ar": {"name": "العربية", "ui_ready": False},
    "vi": {"name": "Tiếng Việt", "ui_ready": False},
    "ja": {"name": "日本語", "ui_ready": False},
    "ko": {"name": "한국어", "ui_ready": False},
}

UI_LANGUAGES = ("en", "zh-Hans")


def is_valid_country(code: str) -> bool:
    return code in COUNTRIES


def is_valid_language(code: str) -> bool:
    return code in LANGUAGES


def country(code: str) -> dict:
    return COUNTRIES.get(code or DEFAULT_COUNTRY, COUNTRIES[DEFAULT_COUNTRY])


def canonical_level(grade: str) -> int | None:
    """The shared school-year level from an Australia-style 'Year N'/'K'."""
    import re

    raw = str(grade or "")
    if re.search(r"\bk\b|kinder|prep", raw, re.IGNORECASE):
        return 0
    m = re.search(r"\d{1,2}", raw)
    if not m:
        return None
    return min(int(m.group()), 12)


def grade_label(country_code: str, grade: str) -> str:
    """Country-correct label for the configured level, e.g.:
    au/Year 7 → 'Year 7'; us/Year 7 → 'Grade 7'; cn/Year 7 → '七年级（初一）';
    uk/Year 0 → 'Reception'."""
    cfg = country(country_code)
    level = canonical_level(grade)
    if level is None:
        return str(grade or cfg["grade_0"])
    if level == 0:
        return cfg["grade_0"]
    if level in cfg.get("grade_names", {}):
        return cfg["grade_names"][level]
    return cfg["grade_format"].format(n=level)


def band_label(country_code: str, band: str) -> str:
    """Country-correct label for an internal stage band (S1..S6)."""
    labels = country(country_code).get("band_labels", {})
    return labels.get(band, band)


def band_years(country_code: str, band: str) -> str | None:
    """Year-range string for the band, country-agnostic numbers."""
    labels = band_label(country_code, band)
    import re

    m = re.search(r"(\d{1,2}-\d{1,2})\b", labels)
    return m.group(1) if m else None


def default_language(country_code: str) -> str:
    return country(country_code).get("default_language", "en")
