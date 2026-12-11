"""Voice service — Whisper STT + local TTS (multilingual)."""

import asyncio
import html
import logging
import re
import subprocess
import tempfile
import unicodedata
import uuid
from pathlib import Path

logger = logging.getLogger(__name__)

# macOS `say` pronounces Markdown symbols literally ("asterisk asterisk"),
# so every TTS request is converted to plain spoken prose first. Keep the
# output cap below the request cap: long answers are trimmed at a sentence
# boundary rather than rejected by the API.
_MAX_SPEECH_CHARS = 4000
_MAX_SPEECH_INPUT_CHARS = 12000

_FENCED_CODE_RE = re.compile(r"```[^\n]*\n?.*?```", re.DOTALL)
_OPEN_FENCE_RE = re.compile(r"```.*$", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]+\)")
_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_AUTOLINK_RE = re.compile(r"<https?://[^>]+>")
_URL_RE = re.compile(r"\b(?:https?://|www\.)\S+", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"</?[A-Za-z][^>]*>|<!--.*?-->", re.DOTALL)
_CITATION_RE = re.compile(r"\[(?:\d{1,3}|\^[\w-]+)\]")
_FOOTNOTE_RE = re.compile(r"^\s*\[\^[^\]]+\]:.*$", re.MULTILINE)
_TABLE_SEPARATOR_RE = re.compile(r"^\s*\|?[\s:|-]+\|?\s*$")
_HORIZONTAL_RULE_RE = re.compile(r"^\s*([-*_]\s*){3,}$")
_HEADING_RE = re.compile(r"^#{1,6}\s+")
_QUOTE_RE = re.compile(r"^>\s*")
_BULLET_RE = re.compile(r"^(?:[-*+•]|\d{1,3}[.)])\s+")
_ORDERED_RE = re.compile(r"^(\d{1,3})[.)]\s+(.*)$")
_EMPHASIS_RE = re.compile(r"(\*\*|__)(.*?)\1")
_ITALIC_STAR_RE = re.compile(r"(?<![\w*])\*([^\s*](?:[^*\n]*?[^\s*])?)\*(?![\w*])")
_ITALIC_UNDER_RE = re.compile(r"(?<![\w_])_([^\s_](?:[^_\n]*?[^\s_])?)_(?![\w_])")
_MULTI_SPACE_RE = re.compile(r"[ \t]+")
_MULTI_PUNCT_RE = re.compile(r"([,.!?;:])(?:\s*\1)+")

_SPEECH_SYMBOLS = (
    ("→", " to "),
    ("←", " from "),
    ("↔", " both ways "),
    ("⇒", " so "),
    ("≤", " less than or equal to "),
    ("≥", " greater than or equal to "),
    ("≈", " about "),
    ("±", " plus or minus "),
    ("×", " times "),
    ("÷", " divided by "),
    ("°", " degrees "),
    ("&", " and "),
    ("%", " percent "),
    ("+", " plus "),
    ("=", " equals "),
    ("<", " less than "),
    (">", " greater than "),
    ("^", " to the power of "),
    ("*", " times "),
    ("_", " "),
    ("~", " about "),
    ("—", ", "),
    ("–", ", "),
    ("…", "..."),
    ("•", " "),
    ("·", " "),
    ("|", " "),
)

_LATEX_WORDS = {
    r"\times": " times ",
    r"\div": " divided by ",
    r"\pm": " plus or minus ",
    r"\approx": " about ",
    r"\leq": " less than or equal to ",
    r"\geq": " greater than or equal to ",
    r"\le": " less than or equal to ",
    r"\ge": " greater than or equal to ",
    r"\neq": " not equal to ",
    r"\ne": " not equal to ",
    r"\pi": " pi ",
    r"\theta": " theta ",
    r"\alpha": " alpha ",
    r"\beta": " beta ",
    r"\gamma": " gamma ",
    r"\delta": " delta ",
    r"\lambda": " lambda ",
    r"\mu": " mu ",
    r"\sigma": " sigma ",
    r"\infty": " infinity ",
    r"\cdot": " times ",
}


def _latex_to_speech(expr: str) -> str:
    """Make common school-level LaTeX readable instead of punctuation soup."""
    expr = re.sub(r"\\frac\s*\{([^{}]+)\}\s*\{([^{}]+)\}", r"\1 over \2", expr)
    expr = re.sub(r"\\sqrt\s*\{([^{}]+)\}", r"square root of \1", expr)
    for command, words in _LATEX_WORDS.items():
        # Word-boundary match: a plain replace turns \\left into
        # "less than or equal to ft".
        expr = re.sub(re.escape(command) + r"(?![A-Za-z])", words, expr)
    expr = re.sub(r"\\[a-zA-Z]+", " ", expr)
    expr = expr.replace("{", " ").replace("}", " ")
    expr = expr.replace("^", " to the power of ").replace("_", " ")
    return expr


def _replace_math(text: str) -> str:
    text = re.sub(
        r"\$\$(.+?)\$\$",
        lambda m: f" {_latex_to_speech(m.group(1))} ",
        text,
        flags=re.DOTALL,
    )
    text = re.sub(
        r"\\\[(.+?)\\\]",
        lambda m: f" {_latex_to_speech(m.group(1))} ",
        text,
        flags=re.DOTALL,
    )
    text = re.sub(
        r"\\\((.+?)\\\)",
        lambda m: f" {_latex_to_speech(m.group(1))} ",
        text,
        flags=re.DOTALL,
    )

    def inline(match):
        expr = match.group(1)
        # Leave prices like "$5" alone; convert clear formula/variable spans.
        if not (re.search(r"[\\^_=<>]", expr) or len(expr.strip()) <= 3):
            return match.group(0)
        return f" {_latex_to_speech(expr)} "

    return re.sub(r"(?<![A-Za-z0-9])\$([^$\n]+)\$(?![A-Za-z0-9])", inline, text)


def _is_emoji(ch: str) -> bool:
    code = ord(ch)
    return (
        0x1F000 <= code <= 0x1FAFF
        or 0x1F1E6 <= code <= 0x1F1FF
        or 0x2600 <= code <= 0x27BF
        or 0x2B00 <= code <= 0x2BFF
        or 0xFE00 <= code <= 0xFE0F
        or code == 0x200D
    )


def _audio_suffix(mime_type: str | None) -> str:
    """Pick a truthful temp-file suffix so PyAV probes the right container.

    Safari records MP4/AAC, not WebM. Naming an MP4 payload ``.wav`` made the
    demuxer guess wrong on some machines; the suffix comes from the actual
    upload MIME type instead.
    """
    mime = (mime_type or "").lower()
    if "webm" in mime:
        return ".webm"
    if "ogg" in mime or "opus" in mime:
        return ".ogg"
    if "mp4" in mime or "m4a" in mime or "aac" in mime:
        return ".m4a"
    if "mpeg" in mime or "mp3" in mime:
        return ".mp3"
    if "wav" in mime or "wave" in mime:
        return ".wav"
    if "aiff" in mime or "aif" in mime:
        return ".aiff"
    return ".webm"


def _trim_for_speech(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    suffix = " The rest is on screen."
    budget = max(0, limit - len(suffix))
    cut = text[:budget]
    matches = list(re.finditer(r"[.!?](?:\s|$)", cut))
    if matches and matches[-1].end() >= budget * 0.55:
        cut = cut[: matches[-1].end()].rstrip()
    else:
        cut = cut.rsplit(" ", 1)[0].rstrip()
    return (cut + suffix).strip()


def sanitize_for_speech(text: str) -> str:
    """Convert Markdown/HTML/LaTeX answer text into natural spoken prose.

    This is intentionally conservative: it keeps the meaning and removes
    syntax the TTS engine would otherwise pronounce literally. It never
    raises; callers can always fall back to the original text.
    """
    text = html.unescape(str(text or ""))
    text = _FENCED_CODE_RE.sub(" Code example shown on screen. ", text)
    text = _OPEN_FENCE_RE.sub(" ", text)
    text = _IMAGE_RE.sub(r"\1", text)
    text = _LINK_RE.sub(r"\1", text)
    text = _AUTOLINK_RE.sub(" link ", text)
    text = _URL_RE.sub(" ", text)
    text = _replace_math(text)
    text = _HTML_TAG_RE.sub(" ", text)
    text = _FOOTNOTE_RE.sub("", text)
    text = _CITATION_RE.sub(" ", text)

    lines: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if (
            not line
            or _TABLE_SEPARATOR_RE.match(line)
            or _HORIZONTAL_RULE_RE.match(line)
        ):
            continue
        ordered = _ORDERED_RE.match(line)
        is_heading = bool(_HEADING_RE.match(line))
        is_list = (
            ordered is not None or bool(_BULLET_RE.match(line)) or line.startswith("|")
        )
        line = _HEADING_RE.sub("", line)
        line = _QUOTE_RE.sub("", line)
        if ordered:
            line = f"Step {ordered.group(1)}: {ordered.group(2)}"
        else:
            line = _BULLET_RE.sub("", line)
        if "|" in line:
            cells = [c.strip() for c in line.strip("|").split("|")]
            cells = [c for c in cells if c and not _TABLE_SEPARATOR_RE.match(c)]
            if cells:
                line = ", ".join(cells)
                is_list = True
        line = _IMAGE_RE.sub(r"\1", line)
        line = _LINK_RE.sub(r"\1", line)
        line = _INLINE_CODE_RE.sub(r"\1", line)
        line = _EMPHASIS_RE.sub(r"\2", line)
        line = _ITALIC_STAR_RE.sub(r"\1", line)
        line = _ITALIC_UNDER_RE.sub(r"\1", line)
        line = line.replace("`", "").replace("~~", "")
        line = line.replace("**", "").replace("__", "").replace("#", "")
        line = line.strip(" \t|")
        if not line:
            continue
        if (is_heading or is_list) and not re.search(r"[.!?;:]$", line):
            line += "."
        lines.append(line)

    text = " ".join(lines)
    for symbol, words in _SPEECH_SYMBOLS:
        text = text.replace(symbol, words)
    text = "".join(ch if not _is_emoji(ch) else " " for ch in text)
    text = "".join(
        ch
        for ch in text
        if unicodedata.category(ch) not in {"Cc", "Cf", "Cs", "Co", "Cn"}
    )
    text = text.replace("\\", " ")
    text = _MULTI_SPACE_RE.sub(" ", text)
    text = _MULTI_PUNCT_RE.sub(r"\1", text)
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    text = re.sub(r"\s+", " ", text).strip()
    if text and text[-1] not in ".!?":
        text += "."
    return text


# Cache models — reloading on every request was slow + broke language detection.
# small (244M, fast) for everyday use, large-v3-turbo (809M, near-large accuracy)
# as fallback for low-confidence / low-resource languages. Both fit M4 16GB with int8.
_WHISPER_MODELS: dict = {}

# Full Whisper language set (99) — code -> name, for hint normalization + UI list
WHISPER_LANGS = {
    "en": "English",
    "ta": "Tamil",
    "hi": "Hindi",
    "te": "Telugu",
    "kn": "Kannada",
    "ml": "Malayalam",
    "mr": "Marathi",
    "gu": "Gujarati",
    "pa": "Punjabi",
    "bn": "Bengali",
    "ur": "Urdu",
    "ar": "Arabic",
    "fa": "Persian",
    "tr": "Turkish",
    "fr": "French",
    "de": "German",
    "es": "Spanish",
    "pt": "Portuguese",
    "it": "Italian",
    "nl": "Dutch",
    "ru": "Russian",
    "uk": "Ukrainian",
    "pl": "Polish",
    "zh": "Chinese",
    "ja": "Japanese",
    "ko": "Korean",
    "vi": "Vietnamese",
    "th": "Thai",
    "id": "Indonesian",
    "ms": "Malay",
    "tl": "Tagalog",
    "sw": "Swahili",
    "am": "Amharic",
    "he": "Hebrew",
    "el": "Greek",
    "hu": "Hungarian",
    "cs": "Czech",
    "sk": "Slovak",
    "ro": "Romanian",
    "bg": "Bulgarian",
    "hr": "Croatian",
    "sr": "Serbian",
    "da": "Danish",
    "fi": "Finnish",
    "sv": "Swedish",
    "no": "Norwegian",
    "af": "Afrikaans",
    "az": "Azerbaijani",
    "be": "Belarusian",
    "bs": "Bosnian",
    "et": "Estonian",
    "ka": "Georgian",
    "hy": "Armenian",
    "kk": "Kazakh",
    "ky": "Kyrgyz",
    "lt": "Lithuanian",
    "lv": "Latvian",
    "mk": "Macedonian",
    "mn": "Mongolian",
    "my": "Burmese",
    "ne": "Nepali",
    "ps": "Pashto",
    "si": "Sinhala",
    "sl": "Slovenian",
    "sq": "Albanian",
    "tg": "Tajik",
    "uz": "Uzbek",
    "yo": "Yoruba",
    "zu": "Zulu",
    "ca": "Catalan",
    "cy": "Welsh",
    "eu": "Basque",
    "gl": "Galician",
    "ht": "Haitian",
    "haw": "Hawaiian",
    "jw": "Javanese",
    "km": "Khmer",
    "la": "Latin",
    "lb": "Luxembourgish",
    "lo": "Lao",
    "mi": "Maori",
    "mt": "Maltese",
    "oc": "Occitan",
    "sa": "Sanskrit",
    "sd": "Sindhi",
    "so": "Somali",
    "su": "Sundanese",
    "tk": "Turkmen",
    "tt": "Tatar",
    "ug": "Uyghur",
    "yi": "Yiddish",
}

_NAME_TO_CODE = {v.lower(): k for k, v in WHISPER_LANGS.items()}
_NAME_TO_CODE.update(
    {
        "tamil": "ta",
        "tamilnadu": "ta",
        "hindi": "hi",
        "korean": "ko",
        "chinese": "zh",
        "mandarin": "zh",
        "cantonese": "yue",
    }
)


def _normalize_lang(language: str | None) -> str | None:
    if not language:
        return None
    s = language.strip().lower().split("-")[0].split("_")[0]
    if s in WHISPER_LANGS:
        return s
    if s in _NAME_TO_CODE:
        return _NAME_TO_CODE[s]
    return None


def _get_model(name: str = "small"):
    """Cached singleton per model name."""
    if name in _WHISPER_MODELS:
        return _WHISPER_MODELS[name]
    from faster_whisper import WhisperModel

    try:
        _WHISPER_MODELS[name] = WhisperModel(name, device="cpu", compute_type="int8")
    except Exception as e:
        logger.warning(
            "Could not load whisper '%s' (%s), falling back to small", name, e
        )
        if name != "small":
            return _get_model("small")
        _WHISPER_MODELS[name] = WhisperModel("base", device="cpu", compute_type="int8")
    return _WHISPER_MODELS[name]


class VoiceService:
    MAX_AUDIO_BYTES = 25 * 1024 * 1024  # 25 MB — mirrors router cap (defense in depth)
    MAX_INPUT_CHARS = _MAX_SPEECH_INPUT_CHARS
    MAX_SYNTH_CHARS = _MAX_SPEECH_CHARS

    async def transcribe(
        self,
        audio_data: bytes,
        mime_type: str = "audio/webm",
        language: str | None = None,
    ) -> dict:
        """Speech-to-text, multilingual. Returns {text, language, language_prob}.
        language: optional BCP-47 hint from browser (e.g. 'ta', 'ta-IN', 'hi').
        It is a fallback hint, not a forced language — Whisper detection wins
        when it is confident, so an English browser can still dictate Tamil."""
        if len(audio_data) > self.MAX_AUDIO_BYTES:
            raise ValueError("Audio too large (max 25MB)")
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            None, self._transcribe_sync, audio_data, mime_type, language
        )

    def _transcribe_sync(
        self, audio_data: bytes, mime_type: str, language: str | None = None
    ) -> dict:
        ext = _audio_suffix(mime_type)
        with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as f:
            f.write(audio_data)
            tmp_path = f.name
        try:
            try:
                model = _get_model("small")
            except ImportError:
                return {
                    "text": "Voice transcription not available. Please install faster-whisper: pip install faster-whisper",
                    "language": "en",
                    "language_prob": 0.0,
                    "model": "none",
                }
            hint = _normalize_lang(language)

            def _run(m, lang_override=None):
                # Pass 1: detect (multilingual, VAD on). Never translate — that rewrites Tamil into English.
                try:
                    _, info = m.transcribe(
                        tmp_path,
                        task="transcribe",
                        beam_size=5,
                        vad_filter=True,
                        multilingual=True,
                    )
                    detected = (getattr(info, "language", None) or "").lower()
                    prob = float(getattr(info, "language_probability", 0.0) or 0.0)
                except Exception as e:
                    logger.warning("Whisper language detect failed: %s", e)
                    detected, prob = "", 0.0
                # Detection wins when confident; the browser language is only
                # a fallback. Forcing the browser hint made English-browser
                # users' Tamil/Hindi speech transcribe as English.
                if lang_override:
                    use_lang = lang_override
                else:
                    use_lang = (
                        detected
                        if (detected and prob >= 0.6)
                        else (hint or detected or None)
                    )
                kwargs: dict = {
                    "task": "transcribe",
                    "beam_size": 5,
                    "vad_filter": True,
                    "multilingual": True,
                    "condition_on_previous_text": False,
                }
                if use_lang:
                    kwargs["language"] = use_lang
                segments, info2 = m.transcribe(tmp_path, **kwargs)
                text = " ".join(s.text for s in segments).strip()
                final_lang = (
                    getattr(info2, "language", None) or use_lang or detected or "en"
                ).lower()
                final_prob = float(
                    getattr(info2, "language_probability", prob) or prob or 0.0
                )
                return text, final_lang, final_prob, use_lang

            # Do not force the browser hint: Whisper auto-detection handles
            # multilingual speech better, and the hint is used only when
            # detection is unavailable or low-confidence.
            text, final_lang, final_prob, _use_lang = _run(model)
            model_used = "small"

            # Cascade: if unsure (<0.7), empty, or very short — retry with large-v3-turbo (much better for all 99 langs)
            needs_big = (not text) or (final_prob < 0.7 and len(text.split()) < 4)
            if needs_big:
                try:
                    big = _get_model("large-v3-turbo")
                    t2, l2, p2, _ = _run(big)
                    # Prefer big if it produced text with higher confidence
                    if t2 and (p2 > final_prob or not text):
                        text, final_lang, final_prob = t2, l2, p2
                        model_used = "large-v3-turbo"
                except Exception as e:
                    logger.warning(
                        "large-v3-turbo fallback failed (will download ~1.6GB on first use): %s",
                        e,
                    )

            if not text:
                return {
                    "text": "",
                    "language": final_lang,
                    "language_prob": round(final_prob, 3),
                    "model": model_used,
                }
            return {
                "text": text,
                "language": final_lang,
                "language_prob": round(final_prob, 3),
                "model": model_used,
            }
        finally:
            Path(tmp_path).unlink(missing_ok=True)

    async def synthesize(self, text: str) -> bytes:
        """Text-to-speech — returns audio bytes (m4a on macOS, mp3 fallback).

        Markdown/LaTeX is converted to plain prose before synthesis. Long
        answers are trimmed at a sentence boundary with a spoken pointer to
        the rest, instead of failing the whole Listen action.
        """
        clean = sanitize_for_speech(text)
        if not clean:
            return b""
        clean = _trim_for_speech(clean, self.MAX_SYNTH_CHARS)
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._tts_sync, clean)

    def _tts_sync(self, text: str) -> bytes:
        # 1) macOS built-in `say` — zero deps, natural voices.
        # A unique path avoids two simultaneous Listen requests for the same
        # answer clobbering each other's output file.
        out = Path(tempfile.gettempdir()) / f"aria_tts_{uuid.uuid4().hex}.m4a"
        try:
            cmd = [
                "say",
                "-o",
                str(out),
                "--data-format=aac",
                "--file-format=m4af",
                text,
            ]
            result = subprocess.run(cmd, capture_output=True, timeout=120, check=False)
            if result.returncode == 0 and out.exists() and out.stat().st_size > 0:
                return out.read_bytes()
        except Exception:
            pass
        finally:
            out.unlink(missing_ok=True)
        # 2) pyttsx3 fallback (mp3)
        try:
            import pyttsx3

            engine = pyttsx3.init()
            engine.setProperty("rate", 150)
            with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
                tmp = f.name
            engine.save_to_file(text, tmp)
            engine.runAndWait()
            with open(tmp, "rb") as f:
                data = f.read()
            Path(tmp).unlink(missing_ok=True)
            return data
        except Exception:
            return b""
