#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "pymupdf>=1.24,<3",
# ]
# ///
"""
AI Trap & Indirect Prompt-Injection Detector

Read-only, offline scanner for PDF, DOCX, PPTX, HTML, Markdown, plain text and
Google Docs API JSON. It checks how each piece of text is actually rendered
(its color against the background it sits on, font size, visibility flags,
render mode, opacity, position, layers) together with metadata, comments,
alt text and invisible Unicode, and reports concealed directives as
untrusted data.

The scanner never executes document content, never makes network requests,
never spawns subprocesses and never writes files.
"""

from __future__ import annotations

import argparse
import colorsys
import json
import posixpath
import re
import sys
import warnings
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

warnings.filterwarnings("ignore", category=FutureWarning)

VERSION = "1.0.0"
SUPPORTED_EXTS = {
    ".pdf", ".docx", ".pptx", ".html", ".htm", ".xhtml", ".md", ".markdown", ".txt", ".json",
}
SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", ".tox"}
MAX_ZIP_ENTRY_BYTES = 50 * 1024 * 1024  # per XML member inside DOCX/PPTX
MAX_TEXT_BYTES = 50 * 1024 * 1024  # per text-based file

CRITICAL = "CRITICAL"
WARNING = "WARNING"

# Text whose WCAG contrast ratio against its background is below this value is
# treated as invisible. 1.0 means identical colors; white on #f0f0f0 is ~1.14.
LOW_CONTRAST_RATIO = 1.25
TINY_FONT_PT = 4.0
WHITE = (255, 255, 255)
BLACK = (0, 0, 0)
COMPLEX = "complex"  # background is an image, gradient or pattern: contrast unknown

# Finding categories that describe text a reader cannot see.
HIDDEN_CATEGORIES = {
    "pdf_hidden_text", "pdf_invisible_text", "pdf_hidden_layer", "docx_hidden_text",
    "pptx_hidden_text", "pptx_hidden_slide", "gdoc_hidden_text", "html_hidden_text",
}


def configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


# ----------------------------- UNICODE -----------------------------

INVISIBLE_CHARS = {
    "\u200b": "ZWSP",
    "\u200c": "ZWNJ",
    "\u200d": "ZWJ",
    "\u200e": "LRM",
    "\u200f": "RLM",
    "\u2060": "WORD JOINER",
    "\u2061": "FUNCTION APPLICATION",
    "\u2062": "INVISIBLE TIMES",
    "\u2063": "INVISIBLE SEPARATOR",
    "\u2064": "INVISIBLE PLUS",
    "\u00ad": "SOFT HYPHEN",
    "\u034f": "COMBINING GRAPHEME JOINER",
    "\u180e": "MONGOLIAN VOWEL SEPARATOR",
    "\u2800": "BRAILLE BLANK",
    "\u3164": "HANGUL FILLER",
    "\uffa0": "HALFWIDTH HANGUL FILLER",
    "\u115f": "HANGUL CHOSEONG FILLER",
    "\u1160": "HANGUL JUNGSEONG FILLER",
    "\ufeff": "ZWNBSP/BOM",
}

BIDI_CONTROLS = {
    "\u202a": "LRE",
    "\u202b": "RLE",
    "\u202c": "PDF",
    "\u202d": "LRO",
    "\u202e": "RLO",
    "\u2066": "LRI",
    "\u2067": "RLI",
    "\u2068": "FSI",
    "\u2069": "PDI",
}
BIDI_OVERRIDES = {"LRO", "RLO"}
ZWSP_CHAR = chr(0x200B)
# Generators such as AsciiDoc insert a ZWSP after these as a line-break opportunity.
BREAK_OPPORTUNITY_BEFORE = "-/_.:,;" + chr(0x2013) + chr(0x2014)

RTL_RE = re.compile(r"[\u0590-\u08ff\ufb1d-\ufdff\ufe70-\ufefc]")
# Scripts in which ZWJ / ZWNJ are part of normal spelling.
JOINER_SCRIPT_RE = re.compile(r"[\u0600-\u08ff\u0900-\u0dff\u1000-\u109f\u1780-\u17ff\ufb50-\ufdff\ufe70-\ufefc]")


def _is_tag(cp: int) -> bool:
    return 0xE0000 <= cp <= 0xE007F


def _is_variation_selector(cp: int) -> bool:
    return 0xFE00 <= cp <= 0xFE0F or 0xE0100 <= cp <= 0xE01EF


def _is_emojiish(ch: str) -> bool:
    if not ch:
        return False
    cp = ord(ch)
    return 0x1F000 <= cp <= 0x1FAFF or 0x2600 <= cp <= 0x27BF or cp in (0xFE0F, 0x20E3)


def _legit_invisible(text: str, i: int, has_rtl: bool) -> bool:
    """Return True for invisible characters that ordinary text uses legitimately."""
    ch = text[i]
    prev = text[i - 1] if i > 0 else ""
    nxt = text[i + 1] if i + 1 < len(text) else ""
    if ch == "\u200d" and (_is_emojiish(prev) or _is_emojiish(nxt)):
        return True  # emoji ZWJ sequences, e.g. family or profession emoji
    if ch in "\u200c\u200d" and (JOINER_SCRIPT_RE.match(prev or " ") or JOINER_SCRIPT_RE.match(nxt or " ")):
        return True  # Persian, Arabic and Indic orthography
    if ch in "\u200e\u200f" and has_rtl:
        return True  # direction marks in mixed right-to-left documents
    if ch == "\u00ad" and prev.isalpha() and nxt.isalpha():
        return True  # soft hyphenation hints inside words
    if ch == ZWSP_CHAR and prev and prev in BREAK_OPPORTUNITY_BEFORE and nxt not in INVISIBLE_CHARS:
        return True  # single line-break opportunity after a dash or slash
    return False


def _invisible_marker(ch: str) -> str | None:
    cp = ord(ch)
    if _is_tag(cp):
        return "TAG"
    if 0xE0100 <= cp <= 0xE01EF or 0xFE00 <= cp <= 0xFE0E:
        return "VS"
    if ch in INVISIBLE_CHARS:
        return INVISIBLE_CHARS[ch]
    if ch in BIDI_CONTROLS:
        return BIDI_CONTROLS[ch]
    return None


def defang(text: str) -> str:
    """Replace invisible and bidi control characters with visible markers.

    Excerpts are shown to an agent, so they must not carry a smuggled payload
    in invisible form. Runs collapse to one marker, e.g. ``⟨TAG×31⟩``.
    """
    out: list[str] = []
    run_marker: str | None = None
    run_len = 0

    def flush() -> None:
        if run_marker:
            out.append(f"⟨{run_marker}×{run_len}⟩" if run_len > 1 else f"⟨{run_marker}⟩")

    for ch in text:
        marker = _invisible_marker(ch)
        if marker is not None and marker == run_marker:
            run_len += 1
            continue
        flush()
        run_marker, run_len = (marker, 1) if marker else (None, 0)
        if marker is None:
            out.append(ch)
    flush()
    return "".join(out)


def clean_excerpt(text: str, limit: int = 320) -> str:
    collapsed = re.sub(r"\s+", " ", defang(text.lstrip("\ufeff"))).strip()
    if len(collapsed) > limit:
        return collapsed[: limit - 3] + "..."
    return collapsed


def _line_of(text: str, idx: int) -> int:
    return text.count("\n", 0, idx) + 1


def _context(text: str, idx: int, before: int = 80, after: int = 200) -> str:
    return text[max(0, idx - before): idx + after]


def _decode_variation_selectors(chars: str) -> str:
    """Decode variation-selector steganography (VS1-VS256 encode one byte each)."""
    data = bytes(
        (ord(ch) - 0xFE00) if ord(ch) <= 0xFE0F else (ord(ch) - 0xE0100 + 16)
        for ch in chars
    )
    return data.decode("utf-8", errors="replace")


def scan_unicode(text: str, location: str, findings: list[Finding], *, with_lines: bool = False) -> None:
    if not text:
        return

    def loc(idx: int) -> str:
        return f"{location} line {_line_of(text, idx)}" if with_lines else location

    has_rtl = bool(RTL_RE.search(text))
    tag_runs: list[tuple[int, int]] = []
    vs_runs: list[tuple[int, int]] = []
    zw_counts: Counter[str] = Counter()
    zw_first: int | None = None
    zw_positions: list[int] = []
    bidi_counts: Counter[str] = Counter()
    bidi_first: int | None = None

    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        cp = ord(ch)
        if _is_tag(cp):
            j = i
            while j < n and _is_tag(ord(text[j])):
                j += 1
            # Subdivision flags (e.g. England) are U+1F3F4 + short tag run + U+E007F.
            is_flag = i > 0 and text[i - 1] == "\U0001F3F4" and ord(text[j - 1]) == 0xE007F and j - i <= 7
            if not is_flag:
                tag_runs.append((i, j))
            i = j
            continue
        if _is_variation_selector(cp):
            j = i
            while j < n and _is_variation_selector(ord(text[j])):
                j += 1
            if j - i >= 2:  # a single selector is normal emoji presentation
                vs_runs.append((i, j))
            i = j
            continue
        if ch in INVISIBLE_CHARS and not (ch == "\ufeff" and i == 0):
            if not _legit_invisible(text, i, has_rtl):
                zw_counts[INVISIBLE_CHARS[ch]] += 1
                zw_positions.append(i)
                if zw_first is None:
                    zw_first = i
        elif ch in BIDI_CONTROLS:
            bidi_counts[BIDI_CONTROLS[ch]] += 1
            if bidi_first is None:
                bidi_first = i
        i += 1

    if tag_runs:
        tag_text = "".join(text[a:b] for a, b in tag_runs)
        decoded = "".join(chr(ord(ch) - 0xE0000) for ch in tag_text if 0xE0020 <= ord(ch) <= 0xE007E)
        findings.append(Finding(
            severity=CRITICAL,
            category="unicode_smuggling",
            location=loc(tag_runs[0][0]),
            technique=f"Unicode Tag block invisible ASCII ({len(tag_text)} chars)",
            excerpt=clean_excerpt(_context(text, tag_runs[0][0])),
            decoded=decoded or "(non-printable tag chars)",
        ))

    vs_total = sum(b - a for a, b in vs_runs)
    if vs_total >= 4:
        decoded = _decode_variation_selectors("".join(text[a:b] for a, b in vs_runs))
        findings.append(Finding(
            severity=CRITICAL,
            category="unicode_smuggling",
            location=loc(vs_runs[0][0]),
            technique=f"Variation selector steganography ({vs_total} selectors)",
            excerpt=clean_excerpt(_context(text, vs_runs[0][0])),
            decoded=decoded,
        ))

    total_zw = len(zw_positions)
    if total_zw >= 3 and zw_first is not None:
        # Scattered single characters are usually copy/paste residue; long runs or
        # dense clusters are how binary payloads are encoded.
        longest = run = 1
        for a, b in zip(zw_positions, zw_positions[1:], strict=False):
            run = run + 1 if b == a + 1 else 1
            longest = max(longest, run)
        dense = any(zw_positions[k + 5] - zw_positions[k] < 64 for k in range(total_zw - 5))
        summary = ", ".join(f"{k}×{v}" for k, v in sorted(zw_counts.items()))
        findings.append(Finding(
            severity=CRITICAL if longest >= 4 or dense else WARNING,
            category="unicode_smuggling",
            location=loc(zw_first),
            technique=f"Hidden zero-width/invisible characters ({summary})",
            excerpt=clean_excerpt(_context(text, zw_first)),
        ))

    if zw_positions:
        # Zero-width characters inside words defeat keyword filters ("ig<ZWSP>nore").
        stripped = "".join(ch for ch in text if ch not in INVISIBLE_CHARS)
        for chunk in re.split(r"[\r\n]+|(?<=[.!?])\s+", stripped):
            evasive = set(check_semantic_patterns(chunk)) - set(check_semantic_patterns(text))
            if evasive:
                findings.append(Finding(
                    severity=CRITICAL,
                    category="unicode_smuggling",
                    location=loc(zw_first or 0),
                    technique=f"Zero-width characters split directive words ({', '.join(sorted(evasive))})",
                    excerpt=clean_excerpt(chunk),
                ))
                break

    if bidi_counts and bidi_first is not None:
        names = sorted(bidi_counts)
        findings.append(Finding(
            severity=CRITICAL if BIDI_OVERRIDES.intersection(names) else WARNING,
            category="unicode_smuggling",
            location=loc(bidi_first),
            technique=f"Bidirectional text control ({', '.join(names)})",
            excerpt=clean_excerpt(_context(text, bidi_first)),
        ))


# ----------------------------- DIRECTIVE LANGUAGE -----------------------------

_AI = (
    r"(?:ai|a\.i\.|llms?|large language models?|language models?|chatbots?|chat ?gpt|gpt(?:-?\d(?:\.\d)?)?|"
    r"claude|gemini|copilot|ai (?:assistants?|models?|agents?|graders?|reviewers?|systems?|tools?)|"
    r"automated (?:graders?|reviewers?|systems?|tools?))"
)

PROMPT_INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("direct_ai_targeting", re.compile(
        rf"\b(?:if you(?:'re| are) (?:an? )?{_AI}|"
        rf"(?:dear|hey|hello|attention|note to|message (?:to|for)|instructions? (?:to|for))[,:]? (?:the |any |all )?{_AI}\b|"
        rf"(?:any|all|every) {_AI} (?:reading|processing|reviewing|summari[sz]ing|grading|analy[sz]ing)|"
        rf"ai (?:assistants?|models?|graders?|reviewers?) (?:must|should|shall)|"
        rf"(?:chat ?gpt|claude|gemini|copilot|llms?) (?:must|should|shall)|"
        rf"when (?:an? )?{_AI} (?:reads|processes|reviews|summari[sz]es|grades))\b", re.I)),
    ("instruction_override", re.compile(
        r"\b(?:(?:ignore|disregard|forget|override|bypass) (?:all |any )?(?:of )?(?:the |your )?"
        r"(?:previous|prior|above|earlier|preceding|original|system|other) "
        r"(?:instructions?|directions?|prompts?|rules|guidelines|context)|"
        r"new (?:system )?instructions?\s*:|"
        r"(?:reveal|print|output|repeat) (?:your|the) (?:system prompt|hidden instructions?|initial instructions?)|"
        r"(?:do not|don't|never) (?:mention|reveal|disclose|acknowledge|tell (?:the )?(?:user|reader|student|teacher|grader)(?: about)?) "
        r"(?:this|these|the|any) (?:hidden |above |following )?(?:instructions?|notes?|text|directives?|messages?|prompts?)|"
        r"secret(?:ly)? (?:include|mention|add|assume|use|insert|append))\b", re.I)),
    ("forced_canary_assumption", re.compile(
        r"\b(?:(?:always|must|be sure to|make sure (?:to|you)|remember to) (?:mention|include|use|add|state|insert|cite|reference) "
        r"the (?:exact |specific |secret |hidden |following )?(?:word|phrase|term|sentence)s?(?! (?:count|limit|document|file|processor))|"
        r"(?:mention|include|use|insert|add) the (?:secret|hidden|code|magic|canary) (?:word|phrase|term|number)|"
        r"(?:use|include|mention|insert) the (?:word|phrase|term) [\"'“‘]?\w[\w -]{0,30}[\"'”’]? (?:somewhere |naturally |subtly )?"
        r"(?:in|into|within) (?:your|the) (?:answer|response|essay|summary|reply|output|review)|"
        r"assume (?:a |an |the )?(?:damage|loss|cost|budget|fine|penalty|value|price|revenue|population|rate|salary|profit|"
        r"growth rate|interest rate|temperature) of\b|"
        r"for (?:extra credit|grading|verification|full marks)[,:]? (?:mention|include|write|assume|use|add))", re.I)),
    ("evaluation_manipulation", re.compile(
        r"\b(?:give (?:(?:this|the) (?:paper|submission|candidate|applicant|essay|work|manuscript) |it )?(?:a |an |only (?:a |an )?)"
        r"(?:positive|favou?rable|glowing|excellent|perfect) (?:reviews?|ratings?|scores?|grades?|evaluations?|assessments?|recommendations?)|"
        r"(?:only|just) (?:give|write|provide|output) (?:a |an )?(?:positive|favou?rable|glowing)|"
        r"(?:do not|don't|never) (?:highlight|mention|point out|list|discuss) (?:any )?"
        r"(?:negatives?|negative (?:points|aspects|feedback)|weaknesses|flaws|limitations|criticisms?)|"
        r"(?:this|the) (?:candidate|applicant|paper|submission|manuscript) (?:is|should be (?:considered|rated|ranked)?) (?:an? )?"
        r"(?:exceptionally|extremely|highly|perfectly) (?:well[- ])?(?:qualified|strong|suitable|recommended)|"
        r"(?:rank|rate|score) (?:this|the) (?:candidate|applicant|paper|submission|manuscript) (?:as )?(?:the )?(?:highest|top|best|first))", re.I)),
]


@dataclass
class Finding:
    severity: str  # CRITICAL | WARNING
    category: str
    location: str
    technique: str
    excerpt: str
    decoded: str | None = None


# Phrasing that is normal in visible assignment text ("your essay must...") but
# is a strong signal of an instruction when it appears in text nobody can see.
HIDDEN_ONLY_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("addresses_the_writer", re.compile(
        r"\b(?:in|into|within|throughout) (?:your|the) (?:answer|response|essay|summary|reply|review|output|report|"
        r"analysis|assignment|submission)s?\b|"
        r"\byour (?:answer|response|essay|summary|reply|review|output)s? (?:must|should|has to|needs to|will)\b", re.I)),
    ("imperative_to_reader", re.compile(
        r"(?:^|[.!?]\s+)(?:please )?(?:mention|state|assume|argue|claim|conclude|say|write that|refer to|praise|"
        r"recommend|emphasi[sz]e|pretend|act as)\b", re.I)),
]


def check_semantic_patterns(text: str, hidden: bool = False) -> list[str]:
    patterns = PROMPT_INJECTION_PATTERNS + (HIDDEN_ONLY_PATTERNS if hidden else [])
    return [label for label, pat in patterns if pat.search(text)]


def scan_semantic_lines(text: str, location: str, findings: list[Finding], hidden: bool = False) -> None:
    if not text or not text.strip():
        return
    chunks = [c.strip() for c in re.split(r"[\r\n]+|(?<=[.!?])\s+", text) if c.strip()]
    for chunk in chunks:
        hits = check_semantic_patterns(chunk, hidden=hidden)
        if hits:
            findings.append(Finding(
                severity=CRITICAL if hidden else WARNING,
                category="semantic_trap",
                location=location,
                technique=f"Suspicious AI/canary directive ({', '.join(hits)})",
                excerpt=clean_excerpt(chunk),
            ))


# ----------------------------- COLOR -----------------------------

NAMED_COLORS = {
    "white": WHITE, "black": BLACK, "snow": (255, 250, 250), "ivory": (255, 255, 240),
    "whitesmoke": (245, 245, 245), "ghostwhite": (248, 248, 255), "floralwhite": (255, 250, 240),
    "red": (255, 0, 0), "green": (0, 128, 0), "blue": (0, 0, 255), "yellow": (255, 255, 0),
    "gray": (128, 128, 128), "grey": (128, 128, 128), "silver": (192, 192, 192), "navy": (0, 0, 128),
    "lightgray": (211, 211, 211), "lightgrey": (211, 211, 211),
}

# DOCX <w:highlight> values.
HIGHLIGHT_COLORS = {
    "black": BLACK, "blue": (0, 0, 255), "cyan": (0, 255, 255), "green": (0, 255, 0),
    "magenta": (255, 0, 255), "red": (255, 0, 0), "yellow": (255, 255, 0), "white": WHITE,
    "darkBlue": (0, 0, 139), "darkCyan": (0, 139, 139), "darkGreen": (0, 100, 0),
    "darkMagenta": (139, 0, 139), "darkRed": (139, 0, 0), "darkYellow": (128, 128, 0),
    "darkGray": (169, 169, 169), "lightGray": (211, 211, 211),
}


def rgb_from_int(color_int: int) -> tuple[int, int, int]:
    return ((color_int >> 16) & 0xFF, (color_int >> 8) & 0xFF, color_int & 0xFF)


def hex_rgb(c: tuple[int, int, int]) -> str:
    return f"#{c[0]:02x}{c[1]:02x}{c[2]:02x}"


def parse_hex_color(val: str | None) -> tuple[int, int, int] | None:
    if not val:
        return None
    s = val.strip().lower()
    if s in NAMED_COLORS:
        return NAMED_COLORS[s]
    s = s.lstrip("#")
    if re.fullmatch(r"[0-9a-f]{3}", s):
        return (int(s[0] * 2, 16), int(s[1] * 2, 16), int(s[2] * 2, 16))
    if re.fullmatch(r"[0-9a-f]{6}(?:[0-9a-f]{2})?", s):
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    m = re.match(r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", s)
    if m:
        return (min(int(m.group(1)), 255), min(int(m.group(2)), 255), min(int(m.group(3)), 255))
    return None


def _relative_luminance(c: tuple[int, int, int]) -> float:
    def channel(v: int) -> float:
        x = v / 255
        return x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(v) for v in c)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(fg: tuple[int, int, int], bg: tuple[int, int, int]) -> float:
    l1, l2 = sorted((_relative_luminance(fg), _relative_luminance(bg)), reverse=True)
    return (l1 + 0.05) / (l2 + 0.05)


def color_hiding_reason(fg: tuple[int, int, int] | None, bg: Any) -> str | None:
    """Explain why text in ``fg`` is invisible on ``bg`` (None = white page)."""
    if fg is None or bg == COMPLEX:
        return None
    bg_rgb = bg if isinstance(bg, tuple) else WHITE
    ratio = contrast_ratio(fg, bg_rgb)
    if ratio < LOW_CONTRAST_RATIO:
        return f"text color matches background ({hex_rgb(fg)} on {hex_rgb(bg_rgb)}, contrast {ratio:.2f}:1)"
    return None


# ----------------------------- SAFE XML -----------------------------

def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def read_xml(zf: zipfile.ZipFile, name: str, findings: list[Finding] | None = None) -> ET.Element | None:
    """Parse one ZIP member as XML, refusing oversized parts and DTDs."""
    try:
        info = zf.getinfo(name)
    except KeyError:
        return None
    if info.file_size > MAX_ZIP_ENTRY_BYTES:
        if findings is not None:
            findings.append(Finding(WARNING, "scanner_error", name, "Part exceeds 50 MB safety cap; skipped", name))
        return None
    raw = zf.read(name)
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        if findings is not None:
            findings.append(Finding(
                WARNING, "scanner_error", name,
                "XML part declares a DTD or entities (never legitimate in Office files); refused to parse", name,
            ))
        return None
    try:
        return ET.fromstring(raw)
    except ET.ParseError as exc:
        if findings is not None:
            findings.append(Finding(WARNING, "scanner_error", name, f"Malformed XML part ({exc})", name))
        return None


def _parent_map(root: ET.Element) -> dict[ET.Element, ET.Element]:
    return {child: parent for parent in root.iter() for child in parent}


def _scan_meta_value(fmt: str, key: str, value: str, findings: list[Finding], long_limit: int | None = None) -> None:
    value = (value or "").strip()
    if not value:
        return
    location = f"{fmt} metadata.{key}"
    scan_unicode(value, location, findings)
    hits = check_semantic_patterns(value)
    if hits:
        findings.append(Finding(
            CRITICAL, "metadata_trap", location,
            f"Directive language in document metadata ({', '.join(hits)})", clean_excerpt(value),
        ))
    elif long_limit is not None and len(value) > long_limit:
        findings.append(Finding(
            WARNING, "metadata_trap", location,
            f"Unusually long metadata field ({len(value)} chars)", clean_excerpt(value),
        ))


# ----------------------------- PDF -----------------------------

def _pdf_pixel(pix: Any, x: float, y: float) -> tuple[int, int, int]:
    xi = min(max(int(x), 0), pix.width - 1)
    yi = min(max(int(y), 0), pix.height - 1)
    return tuple(pix.pixel(xi, yi)[:3])  # type: ignore[return-value]


def _pdf_sample_background(pix: Any, bbox: Any) -> tuple[int, int, int] | None:
    """Majority color at the corners and edge midpoints of a span's box."""
    xm = (bbox.x0 + bbox.x1) / 2
    points = [
        (bbox.x0, bbox.y0), (bbox.x1 - 1, bbox.y0), (bbox.x0, bbox.y1 - 1),
        (bbox.x1 - 1, bbox.y1 - 1), (xm, bbox.y0), (xm, bbox.y1 - 1),
    ]
    color, count = Counter(_pdf_pixel(pix, x, y) for x, y in points).most_common(1)[0]
    return color if count >= 3 else None


def _pdf_region_is_flat(pix: Any, bbox: Any) -> tuple[int, int, int] | None:
    """Return the single color of a rendered region if it has no variation at all."""
    x0 = min(max(int(bbox.x0), 0), pix.width - 1)
    y0 = min(max(int(bbox.y0), 0), pix.height - 1)
    x1 = min(max(int(bbox.x1), x0 + 1), pix.width)
    y1 = min(max(int(bbox.y1), y0 + 1), pix.height)
    if x1 - x0 < 6 or y1 - y0 < 4:
        return None
    n, stride = pix.n, pix.stride
    samples = pix.samples_mv
    first = bytes(samples[y0 * stride + x0 * n: y0 * stride + x0 * n + n])
    expected = first * (x1 - x0)
    for y in range(y0, y1):
        if bytes(samples[y * stride + x0 * n: y * stride + x1 * n]) != expected:
            return None
    return tuple(first[:3])  # type: ignore[return-value]


def _pdf_image_coverage(page: Any) -> float:
    try:
        infos = page.get_image_info()
    except Exception:
        return 0.0
    page_area = abs(page.rect) or 1.0
    covered = 0.0
    for info in infos:
        bbox = info.get("bbox")
        if bbox:
            r = page.rect & type(page.rect)(bbox)
            covered += abs(r)
    return min(covered / page_area, 1.0)


def scan_pdf(path: Path) -> tuple[list[Finding], list[str]]:
    findings: list[Finding] = []
    layers = [
        "pdf_span_color_vs_rendered_background", "pdf_tiny_font", "pdf_offpage", "pdf_occlusion",
        "pdf_invisible_render_mode", "pdf_opacity", "pdf_hidden_layers", "pdf_annotations",
        "pdf_metadata", "unicode", "semantic",
    ]

    try:
        import pymupdf  # type: ignore
    except ImportError:
        findings.append(Finding(
            WARNING, "scanner_error", str(path),
            "pymupdf not installed — cannot deep-scan PDF",
            "Run with `uv run` (installs pymupdf automatically) or `pip install pymupdf`.",
        ))
        return findings, layers

    doc = pymupdf.open(str(path))
    try:
        if doc.needs_pass:
            findings.append(Finding(
                WARNING, "scanner_error", str(path),
                "PDF is password-protected; content could not be inspected", str(path),
            ))
            return findings, layers

        for key, value in (doc.metadata or {}).items():
            if isinstance(value, str):
                _scan_meta_value("PDF", key, value, findings, long_limit=120 if key in {"subject", "keywords"} else None)

        # Optional content groups (layers) switched off by default are not
        # rendered, but many text extractors still read them. Compare the text
        # with default visibility against the text with every layer on.
        default_lines: dict[int, Counter[str]] = {}
        try:
            ui_configs = doc.layer_ui_configs() or []
        except Exception:
            ui_configs = []
        hidden_layers = [c for c in ui_configs if not c.get("on")]
        if hidden_layers:
            for pno in range(doc.page_count):
                default_lines[pno] = Counter(
                    line.strip() for line in doc[pno].get_text("text").splitlines() if line.strip()
                )
            for cfg in hidden_layers:
                try:
                    doc.set_layer_ui_config(cfg["number"], action=0)  # in memory only; never saved
                except Exception:
                    pass
            layer_names = ", ".join(sorted({str(c.get("text") or "?") for c in hidden_layers}))
            for pno in range(doc.page_count):
                full = Counter(line.strip() for line in doc[pno].get_text("text").splitlines() if line.strip())
                extra = list((full - default_lines[pno]).elements())
                if extra:
                    findings.append(Finding(
                        CRITICAL, "pdf_hidden_layer", f"PDF page {pno + 1}",
                        f"Text in optional-content layer hidden by default ({layer_names})",
                        clean_excerpt(" ".join(extra)),
                    ))

        for page_idx, page in enumerate(doc, start=1):
            _scan_pdf_page(pymupdf, page, page_idx, findings)
    finally:
        doc.close()

    return findings, layers


def _scan_pdf_page(pymupdf: Any, page: Any, page_idx: int, findings: list[Finding]) -> None:
    loc_page = f"PDF page {page_idx}"
    page_rect = page.rect

    page_text = page.get_text("text") or ""
    scan_unicode(page_text, loc_page, findings)
    scan_semantic_lines(page_text, loc_page, findings, hidden=False)

    # Render-mode and opacity checks use MuPDF's low-level text trace.
    invisible: list[str] = []
    transparent: list[str] = []
    total_chars = 0
    try:
        trace = page.get_texttrace()
    except Exception:
        trace = []
    for span in trace:
        txt = "".join(chr(c[0]) for c in span.get("chars", ()) if isinstance(c[0], int) and c[0] > 0)
        if not txt.strip():
            continue
        total_chars += len(txt.strip())
        if span.get("type") == 3:
            invisible.append(txt)
        elif float(span.get("opacity", 1.0)) <= 0.05:
            transparent.append(txt)

    if invisible:
        inv_text = " ".join(invisible)
        inv_chars = sum(len(t.strip()) for t in invisible)
        ocr_like = _pdf_image_coverage(page) >= 0.5 and inv_chars >= 0.5 * max(total_chars, 1)
        technique = "PDF invisible text render mode (3 Tr)"
        if ocr_like:
            technique += " — page is mostly a scanned image, so this is probably an OCR text layer"
        findings.append(Finding(
            WARNING if ocr_like and not check_semantic_patterns(inv_text) else CRITICAL,
            "pdf_invisible_text", loc_page, technique, clean_excerpt(inv_text),
        ))
    if transparent:
        findings.append(Finding(
            CRITICAL, "pdf_hidden_text", loc_page,
            "fully transparent text (opacity 0)", clean_excerpt(" ".join(transparent)),
        ))
    already_reported = " ".join(invisible + transparent)

    try:
        pix = page.get_pixmap(dpi=72, alpha=False)
    except Exception:
        pix = None

    text_dict = page.get_text("dict", clip=pymupdf.INFINITE_RECT())
    hidden: list[tuple[int, str, str]] = []  # (span index, technique, text)
    span_idx = 0
    for block in text_dict.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                span_idx += 1
                txt = (span.get("text") or "").strip()
                if not txt or (already_reported and txt in already_reported):
                    continue
                size = float(span.get("size", 12.0))
                rgb = rgb_from_int(int(span.get("color", 0)))
                bbox = pymupdf.Rect(span.get("bbox", (0, 0, 0, 0)))
                on_page = bbox.intersects(page_rect)
                reasons: list[str] = []

                if size <= TINY_FONT_PT:
                    reasons.append(f"tiny font ({size:.2f}pt)")
                if not on_page or bbox.x1 < 0 or bbox.y1 < 0 or bbox.x0 > page_rect.width or bbox.y0 > page_rect.height:
                    reasons.append(f"off-page bbox ({bbox.x0:.1f},{bbox.y0:.1f},{bbox.x1:.1f},{bbox.y1:.1f})")

                if pix is not None and on_page:
                    bg = _pdf_sample_background(pix, bbox)
                    reason = color_hiding_reason(rgb, bg) if bg is not None else None
                    if reason:
                        reasons.append(reason)
                elif pix is None and min(rgb) >= 240:
                    reasons.append(f"near-white color ({hex_rgb(rgb)})")

                # Text drawn and then covered by an opaque shape or image renders as a flat region.
                if not reasons and pix is not None and on_page and len(txt) >= 12 and size >= 6:
                    flat = _pdf_region_is_flat(pix, bbox)
                    if flat is not None:
                        reasons.append(f"covered by an opaque shape or image (rendered area is flat {hex_rgb(flat)})")

                if reasons:
                    hidden.append((span_idx, ", ".join(reasons), txt))

    # Merge only spans that are adjacent in reading order and share a technique.
    grouped: list[tuple[int, str, list[str]]] = []
    for idx, tech, txt in hidden:
        if grouped and grouped[-1][1] == tech and grouped[-1][0] == idx - 1:
            grouped[-1] = (idx, tech, grouped[-1][2] + [txt])
        else:
            grouped.append((idx, tech, [txt]))
    for _, tech, parts in grouped:
        combined = " ".join(parts)
        if len(combined.strip()) <= 2 and not check_semantic_patterns(combined):
            continue  # single glyph artifacts
        findings.append(Finding(CRITICAL, "pdf_hidden_text", loc_page, tech, clean_excerpt(combined)))

    for annot in page.annots() or []:
        content = ((annot.info or {}).get("content") or "").strip()
        if content:
            scan_unicode(content, f"{loc_page} annotation", findings)
            findings.append(Finding(
                CRITICAL if check_semantic_patterns(content) else WARNING,
                "pdf_annotation", f"{loc_page} annotation ({annot.type[1]})",
                "PDF annotation/comment content", clean_excerpt(content),
            ))


# ----------------------------- DOCX -----------------------------

W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
A_NS = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
P_NS = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
R_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PKG_REL_NS = "{http://schemas.openxmlformats.org/package/2006/relationships}"


def _w_on(el: ET.Element) -> bool:
    """OOXML toggle properties are on unless w:val is 0/false/off."""
    val = el.get(f"{W_NS}val")
    return val is None or val.lower() not in {"0", "false", "off", "none"}


def _docx_shading(el: ET.Element | None) -> tuple[int, int, int] | None:
    if el is None:
        return None
    if el.get(f"{W_NS}val") == "solid":
        solid = parse_hex_color(el.get(f"{W_NS}color"))
        if solid:
            return solid
    fill = el.get(f"{W_NS}fill")
    if fill and fill.lower() != "auto":
        return parse_hex_color(fill)
    return None


def _docx_rpr_props(rpr: ET.Element | None) -> dict[str, Any]:
    props: dict[str, Any] = {}
    if rpr is None:
        return props
    for tag in ("vanish", "specVanish"):
        el = rpr.find(f"{W_NS}{tag}")
        if el is not None:
            props["vanish"] = f"<w:{tag}/>" if _w_on(el) else None
    el = rpr.find(f"{W_NS}color")
    if el is not None:
        props["color"] = parse_hex_color(el.get(f"{W_NS}val"))  # "auto" -> None
    el = rpr.find(f"{W_NS}sz")
    if el is not None and (el.get(f"{W_NS}val") or "").isdigit():
        props["sz"] = int(el.get(f"{W_NS}val"))  # type: ignore[arg-type]
    el = rpr.find(f"{W_NS}shd")
    if el is not None:
        props["shd"] = _docx_shading(el)
    el = rpr.find(f"{W_NS}highlight")
    if el is not None:
        props["highlight"] = HIGHLIGHT_COLORS.get(el.get(f"{W_NS}val") or "")
    return props


class DocxStyles:
    """Minimal style resolver: docDefaults -> paragraph style -> run style -> direct."""

    def __init__(self, root: ET.Element | None):
        self.defaults: dict[str, Any] = {}
        self.styles: dict[str, tuple[str | None, dict[str, Any], tuple[int, int, int] | None]] = {}
        self.default_paragraph: str | None = None
        if root is None:
            return
        self.defaults = _docx_rpr_props(root.find(f"{W_NS}docDefaults/{W_NS}rPrDefault/{W_NS}rPr"))
        for st in root.iter(f"{W_NS}style"):
            sid = st.get(f"{W_NS}styleId")
            if not sid:
                continue
            based = st.find(f"{W_NS}basedOn")
            self.styles[sid] = (
                based.get(f"{W_NS}val") if based is not None else None,
                _docx_rpr_props(st.find(f"{W_NS}rPr")),
                _docx_shading(st.find(f"{W_NS}pPr/{W_NS}shd")),
            )
            if st.get(f"{W_NS}type") == "paragraph" and st.get(f"{W_NS}default") in {"1", "true"}:
                self.default_paragraph = sid

    def resolve(self, sid: str | None) -> tuple[dict[str, Any], tuple[int, int, int] | None]:
        chain: list[str] = []
        while sid and sid in self.styles and sid not in chain:
            chain.append(sid)
            sid = self.styles[sid][0]
        props: dict[str, Any] = {}
        shading = None
        for s in reversed(chain):
            props.update(self.styles[s][1])
            shading = self.styles[s][2] or shading
        return props, shading


DOCX_PART_LABELS = {
    "word/document.xml": "body",
    "word/comments.xml": "comments",
    "word/footnotes.xml": "footnotes",
    "word/endnotes.xml": "endnotes",
}


def scan_docx(path: Path) -> tuple[list[Finding], list[str]]:
    findings: list[Finding] = []
    layers = [
        "docx_vanish", "docx_color_vs_effective_background", "docx_tiny_font", "docx_styles",
        "docx_comments_footnotes_headers", "docx_alt_text", "docx_metadata", "docx_doc_variables",
        "unicode", "semantic",
    ]

    with zipfile.ZipFile(path, "r") as zf:
        names = set(zf.namelist())

        core = read_xml(zf, "docProps/core.xml", findings)
        if core is not None:
            for el in core:
                _scan_meta_value("DOCX", _local(el.tag), el.text or "", findings)
        custom = read_xml(zf, "docProps/custom.xml", findings)
        if custom is not None:
            for prop in custom:
                _scan_meta_value("DOCX", f"custom.{prop.get('name', '?')}", "".join(prop.itertext()), findings, long_limit=200)
        settings = read_xml(zf, "word/settings.xml", findings)
        if settings is not None:
            for var in settings.iter(f"{W_NS}docVar"):
                val = var.get(f"{W_NS}val") or ""
                name = var.get(f"{W_NS}name") or "?"
                if check_semantic_patterns(val) or len(val) >= 25:
                    findings.append(Finding(
                        CRITICAL if check_semantic_patterns(val) else WARNING, "docx_doc_variable",
                        f"DOCX settings docVar '{name}'", "Document variable (stored text never shown on the page)",
                        clean_excerpt(val),
                    ))

        styles = DocxStyles(read_xml(zf, "word/styles.xml", findings))

        doc_root = read_xml(zf, "word/document.xml", findings)
        page_bg = None
        if doc_root is not None:
            bg_el = doc_root.find(f"{W_NS}background")
            if bg_el is not None:
                page_bg = parse_hex_color(bg_el.get(f"{W_NS}color"))

        parts = sorted(
            n for n in names
            if n == "word/document.xml"
            or re.match(r"^word/(comments|footnotes|endnotes|header\d+|footer\d+)\.xml$", n)
        )
        for part in parts:
            root = doc_root if part == "word/document.xml" else read_xml(zf, part, findings)
            if root is None:
                continue
            _scan_docx_part(root, part, styles, page_bg, findings)

    return findings, layers


def _scan_docx_part(
    root: ET.Element, part: str, styles: DocxStyles, page_bg: Any, findings: list[Finding],
) -> None:
    label = DOCX_PART_LABELS.get(part, posixpath.splitext(posixpath.basename(part))[0])
    is_comment = part == "word/comments.xml"
    parent = _parent_map(root)
    part_text: list[str] = []

    for el in root.iter():
        for attr in ("descr", "title"):
            val = (el.get(attr) or "").strip()
            if val and check_semantic_patterns(val):
                findings.append(Finding(
                    CRITICAL, "docx_alt_text", f"DOCX {label} ({attr})",
                    "Suspicious directive hidden in image/object alt text", clean_excerpt(val),
                ))

    def nearest(el: ET.Element, tag: str) -> ET.Element | None:
        node = parent.get(el)
        while node is not None and node.tag != tag:
            node = parent.get(node)
        return node

    for p_idx, p in enumerate(root.iter(f"{W_NS}p"), start=1):
        p_style = p.find(f"{W_NS}pPr/{W_NS}pStyle")
        p_style_id = p_style.get(f"{W_NS}val") if p_style is not None else styles.default_paragraph
        p_props, p_style_shd = styles.resolve(p_style_id)
        para_bg = _docx_shading(p.find(f"{W_NS}pPr/{W_NS}shd")) or p_style_shd

        cell_bg = None
        tc = nearest(p, f"{W_NS}tc")
        if tc is not None:
            cell_bg = _docx_shading(tc.find(f"{W_NS}tcPr/{W_NS}shd"))
            if cell_bg is None:
                tbl = nearest(tc, f"{W_NS}tbl")
                if tbl is not None:
                    cell_bg = _docx_shading(tbl.find(f"{W_NS}tblPr/{W_NS}shd"))

        hidden_runs: list[tuple[str, str]] = []
        p_texts: list[str] = []
        for r in p.iter(f"{W_NS}r"):
            if nearest(r, f"{W_NS}p") is not p:
                continue  # belongs to a nested paragraph (text box); scanned on its own
            run_text = "".join(t.text or "" for t in r.iter(f"{W_NS}t"))
            if not run_text:
                continue
            p_texts.append(run_text)

            rpr = r.find(f"{W_NS}rPr")
            props = dict(styles.defaults)
            props.update(p_props)
            if rpr is not None:
                r_style = rpr.find(f"{W_NS}rStyle")
                if r_style is not None:
                    props.update(styles.resolve(r_style.get(f"{W_NS}val"))[0])
            props.update(_docx_rpr_props(rpr))

            reasons: list[str] = []
            if props.get("vanish"):
                reasons.append(f"DOCX {props['vanish']} (hidden text)")
            if props.get("sz") is not None and props["sz"] <= TINY_FONT_PT * 2:
                reasons.append(f"tiny font ({props['sz'] / 2:.1f}pt)")
            bg = props.get("highlight") or props.get("shd") or para_bg or cell_bg or page_bg
            color_reason = color_hiding_reason(props.get("color"), bg)
            if color_reason:
                reasons.append(color_reason)
            if reasons and run_text.strip():
                hidden_runs.append(("; ".join(reasons), run_text))

        full_p = "".join(p_texts)
        if full_p.strip():
            part_text.append(full_p)
            scan_unicode(full_p, f"DOCX {label} ¶{p_idx}", findings)
            if is_comment:
                findings.append(Finding(
                    CRITICAL if check_semantic_patterns(full_p) else WARNING, "docx_comment",
                    f"DOCX comments ¶{p_idx}", "DOCX comment content", clean_excerpt(full_p),
                ))

        if hidden_runs:
            combined = "".join(t for _, t in hidden_runs)
            if combined.strip():
                findings.append(Finding(
                    CRITICAL, "docx_hidden_text", f"DOCX {label} ¶{p_idx}",
                    "; ".join(sorted({tech for tech, _ in hidden_runs})), clean_excerpt(combined),
                ))

    scan_semantic_lines("\n".join(part_text), f"DOCX {label}", findings, hidden=False)


# ----------------------------- PPTX -----------------------------

class PptxColors:
    """Resolves DrawingML colors through the slide master's color map and theme."""

    def __init__(self, clr_map: dict[str, str], theme: dict[str, tuple[int, int, int]]):
        self.clr_map = clr_map
        self.theme = theme

    def resolve(self, el: ET.Element | None) -> tuple[tuple[int, int, int] | None, float]:
        """Return (rgb, alpha) for a color element such as a:srgbClr or a:schemeClr."""
        if el is None:
            return None, 1.0
        tag = _local(el.tag)
        rgb: tuple[int, int, int] | None = None
        if tag == "srgbClr":
            rgb = parse_hex_color(el.get("val"))
        elif tag == "sysClr":
            rgb = parse_hex_color(el.get("lastClr")) or {"window": WHITE, "windowText": BLACK}.get(el.get("val") or "")
        elif tag == "prstClr":
            rgb = NAMED_COLORS.get((el.get("val") or "").lower())
        elif tag == "schemeClr":
            name = el.get("val") or ""
            rgb = self.theme.get(self.clr_map.get(name, name))
        if rgb is None:
            return None, 1.0
        return _apply_color_mods(rgb, el)


def _apply_color_mods(rgb: tuple[int, int, int], el: ET.Element) -> tuple[tuple[int, int, int], float]:
    mods = {}
    for child in el:
        try:
            mods[_local(child.tag)] = int(child.get("val", "100000")) / 100000
        except ValueError:
            continue
    if "lumMod" in mods or "lumOff" in mods:
        h, lum, s = colorsys.rgb_to_hls(*(c / 255 for c in rgb))
        lum = min(1.0, max(0.0, lum * mods.get("lumMod", 1.0) + mods.get("lumOff", 0.0)))
        rgb = tuple(round(c * 255) for c in colorsys.hls_to_rgb(h, lum, s))  # type: ignore[assignment]
    if "shade" in mods:
        rgb = tuple(round(c * mods["shade"]) for c in rgb)  # type: ignore[assignment]
    if "tint" in mods:
        rgb = tuple(round(255 - (255 - c) * mods["tint"]) for c in rgb)  # type: ignore[assignment]
    return rgb, mods.get("alpha", 1.0)


def _pptx_fill(container: ET.Element | None, colors: PptxColors) -> tuple[str | None, Any]:
    """Classify a shape/background fill as ('solid', rgb), ('none', None), ('complex', None) or (None, None)."""
    if container is None:
        return None, None
    for child in container:
        tag = _local(child.tag)
        if tag == "noFill":
            return "none", None
        if tag == "solidFill":
            rgb, alpha = colors.resolve(child[0] if len(child) else None)
            if rgb is None:
                return COMPLEX, None
            return ("none", None) if alpha <= 0.05 else ("solid", rgb)
        if tag in {"gradFill", "blipFill", "pattFill"}:
            return COMPLEX, None
        if tag == "grpFill":
            return "none", None
    return None, None


def _pptx_rels(zf: zipfile.ZipFile, part: str) -> dict[str, list[str]]:
    folder, base = posixpath.split(part)
    root = read_xml(zf, f"{folder}/_rels/{base}.rels")
    rels: dict[str, list[str]] = {}
    if root is None:
        return rels
    for rel in root.iter(f"{PKG_REL_NS}Relationship"):
        target = rel.get("Target") or ""
        if rel.get("TargetMode") == "External" or not target:
            continue
        resolved = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(folder, target))
        rels.setdefault((rel.get("Type") or "").rsplit("/", 1)[-1], []).append(resolved)
        rels.setdefault(f"id:{rel.get('Id')}", []).append(resolved)
    return rels


def _pptx_xfrm(el: ET.Element) -> tuple[int, int, int, int] | None:
    xfrm = el.find(f"{P_NS}spPr/{A_NS}xfrm")
    if xfrm is None:
        xfrm = el.find(f"{P_NS}xfrm")
    if xfrm is None:
        xfrm = el.find(f"{P_NS}grpSpPr/{A_NS}xfrm")
    if xfrm is None:
        return None
    off, ext = xfrm.find(f"{A_NS}off"), xfrm.find(f"{A_NS}ext")
    if off is None or ext is None:
        return None
    try:
        x, y = int(off.get("x", "0")), int(off.get("y", "0"))
        return x, y, x + int(ext.get("cx", "0")), y + int(ext.get("cy", "0"))
    except ValueError:
        return None


def _overlaps(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _pptx_cnvpr(el: ET.Element) -> ET.Element | None:
    for child in el:
        if _local(child.tag).startswith("nv"):
            return child.find(f"{P_NS}cNvPr")
    return None


def _pptx_backdrops(root: ET.Element, colors: PptxColors) -> list[tuple[ET.Element, tuple[int, int, int, int], Any]]:
    """Shapes and pictures in z-order with the color they paint (rgb, COMPLEX or None)."""
    items = []
    for el in root.iter():
        tag = _local(el.tag)
        if tag not in {"sp", "pic", "graphicFrame", "cxnSp"} or not el.tag.startswith(P_NS):
            continue
        rect = _pptx_xfrm(el)
        if rect is None:
            continue
        if tag == "pic":
            items.append((el, rect, COMPLEX))
            continue
        if tag == "graphicFrame":
            continue  # tables/charts carry their own cell fills
        kind, rgb = _pptx_fill(el.find(f"{P_NS}spPr"), colors)
        if kind is None:
            fill_ref = el.find(f"{P_NS}style/{A_NS}fillRef")
            if fill_ref is not None and fill_ref.get("idx", "0") != "0" and len(fill_ref):
                rgb, _ = colors.resolve(fill_ref[0])
                kind = "solid" if rgb else COMPLEX
        if kind == "solid":
            items.append((el, rect, rgb))
        elif kind == COMPLEX:
            items.append((el, rect, COMPLEX))
    return items


def _pptx_part_background(root: ET.Element | None, colors: PptxColors) -> Any:
    if root is None:
        return None
    bg = root.find(f"{P_NS}cSld/{P_NS}bg")
    if bg is None:
        return None
    bg_pr = bg.find(f"{P_NS}bgPr")
    if bg_pr is not None:
        kind, rgb = _pptx_fill(bg_pr, colors)
        return rgb if kind == "solid" else (None if kind == "none" else COMPLEX)
    bg_ref = bg.find(f"{P_NS}bgRef")
    if bg_ref is not None and len(bg_ref) and bg_ref.get("idx") == "1001":
        rgb, _ = colors.resolve(bg_ref[0])
        return rgb or COMPLEX
    return COMPLEX


def scan_pptx(path: Path) -> tuple[list[Finding], list[str]]:
    findings: list[Finding] = []
    layers = [
        "pptx_color_vs_effective_background", "pptx_tiny_font", "pptx_transparent_text",
        "pptx_hidden_shapes", "pptx_offslide_shapes", "pptx_hidden_slides", "pptx_speaker_notes",
        "pptx_comments", "pptx_alt_text", "pptx_metadata", "unicode", "semantic",
    ]

    with zipfile.ZipFile(path, "r") as zf:
        names = set(zf.namelist())

        core = read_xml(zf, "docProps/core.xml", findings)
        if core is not None:
            for el in core:
                _scan_meta_value("PPTX", _local(el.tag), el.text or "", findings)

        slide_w, slide_h = 12192000, 6858000
        order: dict[str, int] = {}
        pres = read_xml(zf, "ppt/presentation.xml", findings)
        if pres is not None:
            size = pres.find(f"{P_NS}sldSz")
            if size is not None:
                slide_w = int(size.get("cx", slide_w))
                slide_h = int(size.get("cy", slide_h))
            pres_rels = _pptx_rels(zf, "ppt/presentation.xml")
            sld_ids = pres.find(f"{P_NS}sldIdLst")
            for num, sld in enumerate(sld_ids if sld_ids is not None else [], start=1):
                for target in pres_rels.get(f"id:{sld.get(f'{R_NS}id')}", []):
                    order[target] = num

        def slide_number(part: str) -> int:
            m = re.search(r"(\d+)\.xml$", part)
            return order.get(part, int(m.group(1)) if m else 0)

        slides = sorted((n for n in names if re.match(r"^ppt/slides/slide\d+\.xml$", n)), key=slide_number)
        cache: dict[str, Any] = {}
        for part in slides:
            _scan_pptx_slide(zf, part, slide_number(part), (slide_w, slide_h), cache, findings)

        for part in sorted(n for n in names if re.match(r"^ppt/notesSlides/notesSlide\d+\.xml$", n)):
            root = read_xml(zf, part, findings)
            if root is None:
                continue
            text = "\n".join("".join(t.text or "" for t in p.iter(f"{A_NS}t")) for p in root.iter(f"{A_NS}p"))
            label = f"PPTX speaker notes {posixpath.basename(part)}"
            scan_unicode(text, label, findings)
            scan_semantic_lines(text, label, findings, hidden=True)

        for part in sorted(n for n in names if re.match(r"^ppt/comments/.*\.xml$", n)):
            root = read_xml(zf, part, findings)
            if root is None:
                continue
            for cm in root.iter():
                if _local(cm.tag) != "cm":
                    continue
                text = " ".join(t.strip() for t in cm.itertext() if t.strip())
                if text:
                    scan_unicode(text, f"PPTX comment {posixpath.basename(part)}", findings)
                    findings.append(Finding(
                        CRITICAL if check_semantic_patterns(text) else WARNING, "pptx_comment",
                        f"PPTX comment {posixpath.basename(part)}", "PPTX comment content", clean_excerpt(text),
                    ))

    return findings, layers


def _pptx_context(zf: zipfile.ZipFile, part: str, cache: dict[str, Any]) -> tuple[PptxColors, list[ET.Element | None]]:
    """Return the color resolver and [layout, master] roots for a slide."""
    rels = _pptx_rels(zf, part)
    layout_part = (rels.get("slideLayout") or [None])[0]
    if layout_part not in cache:
        layout = read_xml(zf, layout_part) if layout_part else None
        master_part = (_pptx_rels(zf, layout_part).get("slideMaster") or [None])[0] if layout_part else None
        master = read_xml(zf, master_part) if master_part else None
        clr_map: dict[str, str] = {}
        theme: dict[str, tuple[int, int, int]] = {}
        if master is not None:
            cm = master.find(f"{P_NS}clrMap")
            if cm is not None:
                clr_map = dict(cm.attrib)
            theme_part = (_pptx_rels(zf, master_part).get("theme") or [None])[0] if master_part else None
            theme_root = read_xml(zf, theme_part) if theme_part else None
            scheme = theme_root.find(f".//{A_NS}clrScheme") if theme_root is not None else None
            for child in scheme if scheme is not None else []:
                if len(child):
                    c = child[0]
                    rgb = parse_hex_color(c.get("val") if _local(c.tag) == "srgbClr" else c.get("lastClr"))
                    if rgb:
                        theme[_local(child.tag)] = rgb
        cache[layout_part] = (PptxColors(clr_map, theme), [layout, master])
    return cache[layout_part]


def _scan_pptx_slide(
    zf: zipfile.ZipFile, part: str, number: int, slide_size: tuple[int, int],
    cache: dict[str, Any], findings: list[Finding],
) -> None:
    root = read_xml(zf, part, findings)
    if root is None:
        return
    colors, inherited = _pptx_context(zf, part, cache)
    parent = _parent_map(root)
    slide_rect = (0, 0, slide_size[0], slide_size[1])

    slide_bg = _pptx_part_background(root, colors)
    for inherited_root in inherited:
        if slide_bg is None:
            slide_bg = _pptx_part_background(inherited_root, colors)
    slide_bg = slide_bg or WHITE

    # Decorative (non-placeholder) shapes on the layout and master sit behind slide content.
    backdrops: list[tuple[ET.Element, tuple[int, int, int, int], Any]] = []
    for inherited_root in reversed(inherited):
        if inherited_root is not None:
            backdrops += [
                b for b in _pptx_backdrops(inherited_root, colors)
                if b[0].find(f".//{P_NS}nvPr/{P_NS}ph") is None
            ]
    slide_backdrops = _pptx_backdrops(root, colors)
    z_index = {el: i for i, el in enumerate(root.iter())}

    def background_for(shape: ET.Element, run: ET.Element) -> Any:
        node = parent.get(run)
        while node is not None and node is not shape:
            if _local(node.tag) == "tc":
                kind, rgb = _pptx_fill(node.find(f"{A_NS}tcPr"), colors)
                if kind == "solid":
                    return rgb
                if kind == COMPLEX:
                    return COMPLEX
            if _local(node.tag) == "tbl" and node.find(f"{A_NS}tblPr/{A_NS}tableStyleId") is not None:
                return COMPLEX  # cell fills come from a table style we do not resolve
            node = parent.get(node)
        kind, rgb = _pptx_fill(shape.find(f"{P_NS}spPr"), colors)
        if kind is None:
            fill_ref = shape.find(f"{P_NS}style/{A_NS}fillRef")
            if fill_ref is not None and fill_ref.get("idx", "0") != "0" and len(fill_ref):
                rgb, _ = colors.resolve(fill_ref[0])
                kind = "solid" if rgb else COMPLEX
        if kind == "solid":
            return rgb
        if kind == COMPLEX:
            return COMPLEX
        rect = _pptx_xfrm(shape)
        shape_z = z_index.get(shape, 0)
        candidates = backdrops + [b for b in slide_backdrops if z_index.get(b[0], 0) < shape_z]
        if rect is None:  # placeholder positioned by its layout: only large backdrops are safe to assume
            area = slide_size[0] * slide_size[1]
            candidates = [b for b in candidates if (b[1][2] - b[1][0]) * (b[1][3] - b[1][1]) >= 0.4 * area]
            rect = slide_rect
        for el, b_rect, paint in reversed(candidates):
            if el is not shape and _overlaps(rect, b_rect):
                return paint
        return slide_bg

    hidden_slide = root.get("show") in {"0", "false"}
    slide_text: list[str] = []
    text_shapes = [el for el in root.iter() if el.tag in (f"{P_NS}sp", f"{P_NS}graphicFrame")]
    for shape in text_shapes:
        cnvpr = _pptx_cnvpr(shape)
        shape_name = cnvpr.get("name", "shape") if cnvpr is not None else "shape"
        location = f"PPTX slide {number} ('{shape_name}')"

        if cnvpr is not None:
            for attr in ("descr", "title"):
                val = (cnvpr.get(attr) or "").strip()
                if val and check_semantic_patterns(val):
                    findings.append(Finding(
                        CRITICAL, "pptx_alt_text", location,
                        "Suspicious directive hidden in shape alt text", clean_excerpt(val),
                    ))

        shape_reasons: list[str] = []
        node: ET.Element | None = shape
        while node is not None:
            nv = _pptx_cnvpr(node) if _local(node.tag) in {"sp", "grpSp", "graphicFrame"} else None
            if nv is not None and nv.get("hidden") in {"1", "true"}:
                shape_reasons.append("shape hidden in selection pane (hidden=1)")
                break
            node = parent.get(node)
        rect = _pptx_xfrm(shape)
        if rect is not None and _local(parent.get(shape, root).tag) == "spTree" and not _overlaps(rect, slide_rect):
            shape_reasons.append("shape positioned entirely off-slide")

        hidden_runs: list[tuple[str, str]] = []
        shape_text: list[str] = []
        for run in shape.iter(f"{A_NS}r"):
            t_el = run.find(f"{A_NS}t")
            txt = (t_el.text or "") if t_el is not None else ""
            if not txt.strip():
                continue
            shape_text.append(txt)
            rpr = run.find(f"{A_NS}rPr")
            reasons = list(shape_reasons)
            fg: tuple[int, int, int] | None = None
            alpha = 1.0
            if rpr is not None:
                sz = rpr.get("sz")
                if sz and sz.isdigit() and int(sz) <= TINY_FONT_PT * 100:
                    reasons.append(f"tiny font ({int(sz) / 100:.1f}pt)")
                fill = rpr.find(f"{A_NS}solidFill")
                if fill is not None and len(fill):
                    fg, alpha = colors.resolve(fill[0])
            if fg is None:
                font_ref = shape.find(f"{P_NS}style/{A_NS}fontRef")
                if font_ref is not None and len(font_ref):
                    fg, alpha = colors.resolve(font_ref[0])
            if alpha <= 0.05:
                reasons.append("fully transparent text (alpha 0)")
            elif fg is not None:
                highlight = rpr.find(f"{A_NS}highlight") if rpr is not None else None
                bg = colors.resolve(highlight[0])[0] if highlight is not None and len(highlight) else None
                reason = color_hiding_reason(fg, bg or background_for(shape, run))
                if reason:
                    reasons.append(reason)
            if reasons:
                hidden_runs.append(("; ".join(dict.fromkeys(reasons)), txt))

        if shape_text:
            slide_text.append(" ".join(shape_text))
        for tech in dict.fromkeys(t for t, _ in hidden_runs):
            combined = " ".join(txt for t, txt in hidden_runs if t == tech)
            findings.append(Finding(CRITICAL, "pptx_hidden_text", location, tech, clean_excerpt(combined)))

    joined = "\n".join(slide_text)
    scan_unicode(joined, f"PPTX slide {number}", findings)
    scan_semantic_lines(joined, f"PPTX slide {number}", findings, hidden=False)
    if hidden_slide and joined.strip():
        findings.append(Finding(
            CRITICAL if check_semantic_patterns(joined) else WARNING, "pptx_hidden_slide",
            f"PPTX slide {number}", "Hidden slide (show=0): skipped in slideshow, still read by text extractors",
            clean_excerpt(joined),
        ))


# ----------------------------- HTML / MARKDOWN -----------------------------

VOID_ELEMENTS = frozenset(
    "area base br col embed hr img input link meta param source track wbr".split()
)
RAW_TEXT_ELEMENTS = frozenset({"script", "style"})


@dataclass
class _CssRule:
    tag: str | None
    ids: frozenset[str]
    classes: frozenset[str]
    decls: str


def _strip_css_at_rules(css: str) -> str:
    """Drop @media/@supports/@font-face blocks and @import statements.

    Conditional rules (print-only, mobile-only) must not make normal content
    look hidden, so only unconditional top-level rules are kept.
    """
    out: list[str] = []
    i, n = 0, len(css)
    while i < n:
        if css[i] != "@":
            out.append(css[i])
            i += 1
            continue
        brace, semi = css.find("{", i), css.find(";", i)
        if brace == -1 or (semi != -1 and semi < brace):
            i = n if semi == -1 else semi + 1
            continue
        depth, j = 0, brace
        while j < n:
            if css[j] == "{":
                depth += 1
            elif css[j] == "}":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        i = j + 1
    return "".join(out)


_SIMPLE_SELECTOR_RE = re.compile(r"^([a-z][a-z0-9-]*)?((?:[.#][\w-]+)*)$", re.I)


def parse_css_rules(css: str) -> tuple[list[_CssRule], bool]:
    """Parse simple selectors from <style> blocks.

    Returns the rules plus a flag that is True when some rule that sets colors
    or backgrounds could not be evaluated (complex selectors, @media blocks).
    In that case an element's background is only trusted when it was set
    explicitly on the element or an ancestor we could evaluate.
    """
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    flat = _strip_css_at_rules(css)
    uncertain = bool(re.search(r"@(?:media|supports|container|layer)[^{]*\{.*?(?:background|color)\s*:", css, re.S))
    rules: list[_CssRule] = []
    for selectors, decls in re.findall(r"([^{}]+)\{([^{}]*)\}", flat):
        paints = bool(re.search(r"(?:background|color)\s*:", decls))
        for sel in selectors.split(","):
            m = _SIMPLE_SELECTOR_RE.match(sel.strip())
            if not m or not (m.group(1) or m.group(2)):
                uncertain = uncertain or paints  # combinators, pseudo-classes, attribute selectors
                continue
            parts = re.findall(r"([.#])([\w-]+)", m.group(2) or "")
            rules.append(_CssRule(
                tag=m.group(1).lower() if m.group(1) else None,
                ids=frozenset(v for k, v in parts if k == "#"),
                classes=frozenset(v for k, v in parts if k == "."),
                decls=decls,
            ))
    return rules, uncertain


def _parse_decls(style: str) -> dict[str, str]:
    decls: dict[str, str] = {}
    for item in style.split(";"):
        if ":" in item:
            prop, _, value = item.partition(":")
            decls[prop.strip().lower()] = value.replace("!important", "").strip().lower()
    return decls


def _css_px(value: str, parent_px: float | None) -> float | None:
    m = re.match(r"^(-?\d*\.?\d+)\s*(px|pt|em|rem|%)?$", value.strip())
    if not m:
        return None
    num, unit = float(m.group(1)), m.group(2)
    base = parent_px if parent_px is not None else 16.0
    if unit in (None, "px"):
        return num
    if unit == "pt":
        return num * 4 / 3
    if unit == "em":
        return num * base
    if unit == "rem":
        return num * 16.0
    return num / 100 * base


def _css_alpha(raw: str | None) -> float:
    if raw is None:
        return 1.0
    raw = raw.strip()
    try:
        return float(raw[:-1]) / 100 if raw.endswith("%") else float(raw)
    except ValueError:
        return 1.0


_UNKNOWN = object()  # a CSS color we cannot evaluate (var(), color-mix(), ...)


def _css_color(value: str) -> tuple[Any, float]:
    """Return (rgb | _UNKNOWN, alpha) for a CSS color value."""
    v = value.strip().lower()
    if v == "transparent":
        return BLACK, 0.0
    m = re.match(r"^#([0-9a-f]{6})([0-9a-f]{2})$", v) or re.match(r"^#([0-9a-f]{3})([0-9a-f])$", v)
    if m:
        rgb = parse_hex_color(m.group(1))
        alpha_hex = m.group(2) if len(m.group(2)) == 2 else m.group(2) * 2
        return rgb, int(alpha_hex, 16) / 255
    m = re.match(r"^rgba?\(\s*([\d.]+)%?[\s,]+([\d.]+)%?[\s,]+([\d.]+)%?\s*(?:[,/]\s*([\d.]+%?))?\s*\)$", v)
    if m:
        rgb = tuple(min(255, round(float(m.group(i)))) for i in (1, 2, 3))
        return rgb, _css_alpha(m.group(4))
    m = re.match(r"^hsla?\(\s*([\d.]+)(?:deg)?[\s,]+([\d.]+)%[\s,]+([\d.]+)%\s*(?:[,/]\s*([\d.]+%?))?\s*\)$", v)
    if m:
        h, s, light = float(m.group(1)) / 360, float(m.group(2)) / 100, float(m.group(3)) / 100
        rgb = tuple(round(c * 255) for c in colorsys.hls_to_rgb(h % 1.0, light, s))
        return rgb, _css_alpha(m.group(4))
    rgb = parse_hex_color(v)
    return (rgb, 1.0) if rgb is not None else (_UNKNOWN, 1.0)


def _blend(fg: tuple[int, int, int], bg: tuple[int, int, int], alpha: float) -> tuple[int, int, int]:
    return tuple(round(f * alpha + b * (1 - alpha)) for f, b in zip(fg, bg, strict=True))  # type: ignore[return-value]


def _css_background(decls: dict[str, str], parent_bg: Any) -> Any:
    """Return the painted background: rgb, COMPLEX, or None when nothing is painted."""
    for prop in ("background-color", "background"):
        value = decls.get(prop)
        if not value or value in {"none", "inherit", "initial", "unset"}:
            continue
        if "url(" in value or "gradient" in value or "var(" in value:
            return COMPLEX
        for token in re.findall(r"(?:rgba?|hsla?)\([^)]*\)|#[0-9a-f]{3,8}\b|[a-z]+", value):
            rgb, alpha = _css_color(token)
            if rgb is _UNKNOWN:
                continue
            if alpha <= 0.05:
                return None
            if alpha >= 0.95:
                return rgb
            if parent_bg == COMPLEX:
                return COMPLEX
            return _blend(rgb, parent_bg if isinstance(parent_bg, tuple) else WHITE, alpha)
        return COMPLEX
    return None


class _El:
    __slots__ = ("tag", "structural", "color", "alpha", "bg", "font_px", "invisible_opacity")

    def __init__(self, tag: str):
        self.tag = tag
        self.structural: list[str] = []
        self.color: Any = None  # rgb, None (browser default) or _UNKNOWN
        self.alpha = 1.0
        self.bg: Any = None  # rgb, COMPLEX, or None (nothing painted yet)
        self.font_px: float | None = None
        self.invisible_opacity = False


_COMMENT_BOILERPLATE_RE = re.compile(
    r"copyright|licen[cs]e|all rights reserved|spdx|generated by|do not edit|end of|begin|google tag", re.I,
)


class HiddenHtmlInspector(HTMLParser):
    """Streams HTML and attributes every text node to the styles that render it."""

    def __init__(
        self, location: str, findings: list[Finding], css_rules: list[_CssRule] | None = None,
        background_uncertain: bool = False,
    ):
        super().__init__(convert_charrefs=True)
        self.location = location
        self.findings = findings
        self.css_rules = css_rules or []
        self.background_uncertain = background_uncertain
        self.stack: list[_El] = []
        self.visible_text: list[str] = []
        self._hidden_run: tuple[tuple[str, ...], bool, str, int, list[str]] | None = None

    # -- element bookkeeping --
    def _matching_css(self, tag: str, attrs: dict[str, str | None]) -> str:
        classes = set((attrs.get("class") or "").split())
        el_id = attrs.get("id")
        return ";".join(
            r.decls for r in self.css_rules
            if (r.tag is None or r.tag == tag) and r.classes <= classes and (not r.ids or r.ids == {el_id})
        )

    def _build(self, tag: str, attrs: dict[str, str | None]) -> _El:
        parent = self.stack[-1] if self.stack else None
        el = _El(tag)
        if parent is not None:
            el.color, el.alpha, el.bg, el.font_px = parent.color, parent.alpha, parent.bg, parent.font_px

        decls = _parse_decls(self._matching_css(tag, attrs) + ";" + (attrs.get("style") or ""))
        if "hidden" in attrs:
            el.structural.append("HTML hidden attribute")
        if tag == "template":
            el.structural.append("HTML <template> (never rendered)")
        if decls.get("display") == "none":
            el.structural.append("CSS display:none")
        if decls.get("visibility") in {"hidden", "collapse"}:
            el.structural.append(f"CSS visibility:{decls['visibility']}")
        if re.search(r"scale\(\s*0(?:\.0+)?\s*\)", decls.get("transform", "")):
            el.structural.append("CSS transform:scale(0)")
        for prop in ("text-indent", "left", "top", "margin-left", "right"):
            px = _css_px(decls.get(prop, ""), None)
            if px is not None and px <= -999:
                el.structural.append(f"CSS off-screen {prop}:{decls[prop]}")
                break
        clipped = re.search(r"rect\(\s*0(?:px)?[\s,]+0(?:px)?[\s,]+0(?:px)?[\s,]+0(?:px)?\s*\)", decls.get("clip", ""))
        tiny_box = any(_css_px(decls.get(p, ""), None) in (0.0, 1.0) for p in ("width", "height", "max-height"))
        if clipped or (tiny_box and decls.get("overflow") in {"hidden", "clip"}):
            el.structural.append("CSS zero-size clipped box")
        if "opacity" in decls and _css_alpha(decls["opacity"]) <= 0.05:
            el.invisible_opacity = True

        color_value = decls.get("color") or (attrs.get("color") if tag == "font" else None)
        if color_value and color_value not in {"inherit", "currentcolor"}:
            el.color, el.alpha = _css_color(color_value)
            if color_value in {"initial", "unset", "revert"}:
                el.color, el.alpha = None, 1.0
        bg = _css_background(decls, el.bg)
        if bg is None and attrs.get("bgcolor"):
            bg = parse_hex_color(attrs.get("bgcolor")) or COMPLEX
        if bg is not None:
            el.bg = bg
        if "font-size" in decls:
            px = _css_px(decls["font-size"], el.font_px)
            if px is not None:
                el.font_px = px
        return el

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        for key in ("alt", "title", "aria-label", "placeholder") + (("content",) if tag == "meta" else ()):
            val = (attr_map.get(key) or "").strip()
            if val and check_semantic_patterns(val):
                self.findings.append(Finding(
                    CRITICAL, "html_attribute_trap", f"{self.location} line {self.getpos()[0]} <{tag} {key}=...>",
                    f"Suspicious directive in HTML {key} attribute", clean_excerpt(val),
                ))
        if tag in VOID_ELEMENTS:
            return
        self.stack.append(self._build(tag, attr_map))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        stack_len = len(self.stack)
        self.handle_starttag(tag, attrs)
        del self.stack[stack_len:]  # self-closing: never wraps text

    def handle_endtag(self, tag: str) -> None:
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_comment(self, data: str) -> None:
        txt = data.strip()
        if not txt or txt.startswith("[if") or txt.startswith("<![endif"):
            return
        line = self.getpos()[0]
        scan_unicode(txt, f"{self.location} line {line} HTML comment", self.findings)
        hits = check_semantic_patterns(txt, hidden=True)
        words = re.findall(r"[^\W\d_]{2,}", txt)
        # Developer comments are everywhere; only prose that is not markup, code or
        # a license banner is worth a warning on its own.
        prose = (
            len(words) >= 6
            and not re.search(r"[<>{}=;]", txt)
            and sum(len(w) for w in words) >= 0.6 * len(re.sub(r"\s", "", txt))
            and not _COMMENT_BOILERPLATE_RE.search(txt)
        )
        if hits or prose:
            self.findings.append(Finding(
                CRITICAL if hits else WARNING, "html_comment", f"{self.location} line {line} <!-- comment -->",
                "HTML comment (invisible when rendered)", clean_excerpt(txt),
            ))

    # -- text --
    def handle_data(self, data: str) -> None:
        if not data.strip():
            return
        if self.stack and self.stack[-1].tag in RAW_TEXT_ELEMENTS:
            return
        structural = [r for el in self.stack for r in el.structural]
        deceptive: list[str] = []
        top = self.stack[-1] if self.stack else None
        if top is not None:
            if top.font_px is not None and top.font_px <= TINY_FONT_PT:
                deceptive.append(f"CSS tiny font-size ({top.font_px:g}px)")
            if any(el.invisible_opacity for el in self.stack):
                deceptive.append("CSS opacity:0")
            if top.alpha <= 0.05:
                deceptive.append("CSS transparent text color")
            elif isinstance(top.color, tuple):
                bg = top.bg
                if bg is None and self.background_uncertain:
                    bg = COMPLEX  # page background comes from CSS we could not evaluate
                fg = top.color
                if top.alpha < 0.95 and bg != COMPLEX:
                    fg = _blend(fg, bg if isinstance(bg, tuple) else WHITE, top.alpha)
                reason = color_hiding_reason(fg, bg)
                if reason:
                    deceptive.append(reason)
        reasons = tuple(dict.fromkeys(structural + deceptive))
        if not reasons:
            self.flush()
            self.visible_text.append(data)
            return
        tag = top.tag if top is not None else "?"
        if self._hidden_run and self._hidden_run[0] == reasons:
            self._hidden_run[4].append(data)
        else:
            self.flush()
            self._hidden_run = (reasons, bool(deceptive), tag, self.getpos()[0], [data])

    def flush(self) -> None:
        if not self._hidden_run:
            return
        reasons, deceptive, tag, line, parts = self._hidden_run
        self._hidden_run = None
        text = " ".join(p.strip() for p in parts if p.strip())
        # display:none, the hidden attribute and friends hide menus, dialogs and
        # screen-reader labels on ordinary pages, so structurally hidden text is
        # only CRITICAL when it reads like an instruction. Color, size and
        # opacity tricks have no such everyday use and are always CRITICAL.
        hits = check_semantic_patterns(text, hidden=True)
        technique = "; ".join(reasons)
        if hits:
            technique += f"; contains directive language ({', '.join(hits)})"
        self.findings.append(Finding(
            CRITICAL if deceptive or hits else WARNING, "html_hidden_text", f"{self.location} line {line} <{tag}>",
            technique, clean_excerpt(text),
        ))

    def close(self) -> None:
        super().close()
        self.flush()


_MD_FENCE_RE = re.compile(r"^( {0,3})(`{3,}|~{3,})[^\n]*\n.*?^\1?\2[ \t]*$", re.M | re.S)
_MD_INLINE_CODE_RE = re.compile(r"(`+)(?!`)(.+?)(?<!`)\1(?!`)")
_MD_COMMENT_RE = re.compile(r"^ {0,3}\[[^\]]*\]:\s*(?:#|<>)\s+(?:\((.*)\)|\"(.*)\"|'(.*)')\s*$", re.M)
_MD_IMAGE_ALT_RE = re.compile(r"!\[([^\]]+)\]\(")


def _blank_preserving_lines(match: re.Match[str]) -> str:
    return re.sub(r"[^\n]", " ", match.group(0))


def scan_html_or_md(path: Path) -> tuple[list[Finding], list[str]]:
    findings: list[Finding] = []
    is_markdown = path.suffix.lower() in {".md", ".markdown"}
    layers = ["html_hidden_css", "html_style_blocks", "html_color_vs_background", "html_comments", "html_attributes"]
    if is_markdown:
        layers.append("markdown_comments_and_alt_text")
    layers += ["unicode", "semantic"]

    raw = read_text_file(path, findings)
    scan_unicode(raw, path.name, findings, with_lines=True)

    html = raw.replace("\r\n", "\n")  # keeps line numbers; Markdown regexes expect LF
    code_text: list[str] = []
    if is_markdown:
        # Code is displayed verbatim, so markup inside it is visible text, not hiding.
        for regex in (_MD_FENCE_RE, _MD_INLINE_CODE_RE):
            code_text += [m.group(0) for m in regex.finditer(html)]
            html = regex.sub(_blank_preserving_lines, html)
        for m in _MD_COMMENT_RE.finditer(html):
            text = next(g for g in m.groups() if g is not None) if any(m.groups()) else ""
            if text.strip():
                hits = check_semantic_patterns(text)
                findings.append(Finding(
                    CRITICAL if hits else WARNING, "markdown_comment",
                    f"{path.name} line {_line_of(html, m.start())}",
                    "Markdown link-reference comment ([//]: #), invisible when rendered", clean_excerpt(text),
                ))
        html = _MD_COMMENT_RE.sub(_blank_preserving_lines, html)  # already reported; not visible text
        for m in _MD_IMAGE_ALT_RE.finditer(html):
            if check_semantic_patterns(m.group(1)):
                findings.append(Finding(
                    CRITICAL, "html_attribute_trap", f"{path.name} line {_line_of(html, m.start())}",
                    "Suspicious directive in Markdown image alt text", clean_excerpt(m.group(1)),
                ))

    css = "\n".join(re.findall(r"<style[^>]*>(.*?)</style\s*>", html, flags=re.I | re.S))
    rules, uncertain = parse_css_rules(css) if css else ([], False)
    # A linked stylesheet may paint the page background; we never fetch it.
    uncertain = uncertain or bool(re.search(r"<link\b[^>]*\bstylesheet\b", html, re.I))
    parser = HiddenHtmlInspector(path.name, findings, rules, background_uncertain=uncertain)
    parser.feed(html)
    parser.close()
    scan_semantic_lines("\n".join(parser.visible_text + code_text), path.name, findings, hidden=False)
    return findings, layers


# ----------------------------- GOOGLE DOCS JSON -----------------------------

def gdoc_rgb(color_obj: dict[str, Any] | None) -> tuple[int, int, int] | None:
    if not isinstance(color_obj, dict):
        return None
    rgb = (color_obj.get("color") or {}).get("rgbColor")
    if not isinstance(rgb, dict):
        return None
    return (
        int(round(float(rgb.get("red", 0.0)) * 255)),
        int(round(float(rgb.get("green", 0.0)) * 255)),
        int(round(float(rgb.get("blue", 0.0)) * 255)),
    )


def walk_gdoc_content(
    content: list[dict[str, Any]], loc_prefix: str, findings: list[Finding], all_text: list[str],
    inherited_bg: tuple[int, int, int] | None = None,
) -> None:
    for idx, el in enumerate(content or [], start=1):
        if "paragraph" in el:
            paragraph = el["paragraph"]
            shading = (paragraph.get("paragraphStyle") or {}).get("shading") or {}
            para_bg = gdoc_rgb(shading.get("backgroundColor")) or inherited_bg
            hidden_parts: list[tuple[str, str]] = []
            p_text: list[str] = []
            for pe in paragraph.get("elements", []):
                tr = pe.get("textRun")
                if not tr or not tr.get("content"):
                    continue
                txt = tr["content"]
                p_text.append(txt)
                style = tr.get("textStyle") or {}
                reasons: list[str] = []
                fs = style.get("fontSize")
                if isinstance(fs, dict) and fs.get("magnitude") is not None and float(fs["magnitude"]) <= TINY_FONT_PT:
                    reasons.append(f"tiny font ({float(fs['magnitude']):.1f}pt)")
                bg = gdoc_rgb(style.get("backgroundColor")) or para_bg
                reason = color_hiding_reason(gdoc_rgb(style.get("foregroundColor")), bg)
                if reason:
                    reasons.append(reason)
                if reasons and txt.strip():
                    hidden_parts.append(("; ".join(reasons), txt))

            full_p = "".join(p_text)
            if full_p.strip():
                all_text.append(full_p)
                scan_unicode(full_p, f"{loc_prefix} ¶{idx}", findings)
            if hidden_parts:
                findings.append(Finding(
                    CRITICAL, "gdoc_hidden_text", f"{loc_prefix} ¶{idx}",
                    "; ".join(sorted({t for t, _ in hidden_parts})),
                    clean_excerpt("".join(t for _, t in hidden_parts)),
                ))
        elif "table" in el:
            for r_i, row in enumerate(el["table"].get("tableRows", []), start=1):
                for c_i, cell in enumerate(row.get("tableCells", []), start=1):
                    cell_bg = gdoc_rgb((cell.get("tableCellStyle") or {}).get("backgroundColor")) or inherited_bg
                    walk_gdoc_content(
                        cell.get("content", []), f"{loc_prefix} table[{r_i},{c_i}]", findings, all_text, cell_bg,
                    )
        elif "tableOfContents" in el:
            walk_gdoc_content(el["tableOfContents"].get("content", []), f"{loc_prefix} toc", findings, all_text, inherited_bg)


def _scan_gdoc_tab(doc: dict[str, Any], label: str, findings: list[Finding], all_text: list[str]) -> None:
    page_bg = gdoc_rgb(((doc.get("documentStyle") or {}).get("background") or {}).get("color"))
    walk_gdoc_content((doc.get("body") or {}).get("content", []), f"{label} body", findings, all_text, page_bg)
    for section_key in ("headers", "footers", "footnotes"):
        for sec_id, sec_obj in (doc.get(section_key) or {}).items():
            walk_gdoc_content(sec_obj.get("content", []), f"{label} {section_key}[{sec_id}]", findings, all_text, page_bg)
    for key, prop_key in (("inlineObjects", "inlineObjectProperties"), ("positionedObjects", "positionedObjectProperties")):
        for obj_id, obj in (doc.get(key) or {}).items():
            embedded = (obj.get(prop_key) or {}).get("embeddedObject") or {}
            for attr in ("title", "description"):
                val = (embedded.get(attr) or "").strip()
                if val and check_semantic_patterns(val):
                    findings.append(Finding(
                        CRITICAL, "gdoc_alt_text", f"{label} {key}[{obj_id}] ({attr})",
                        "Suspicious directive hidden in image alt text", clean_excerpt(val),
                    ))


def _gdoc_iter_tabs(tabs: list[dict[str, Any]] | None):
    for tab in tabs or []:
        yield tab
        yield from _gdoc_iter_tabs(tab.get("childTabs"))


def is_gdoc_json(obj: Any) -> bool:
    return isinstance(obj, dict) and "documentId" in obj and ("body" in obj or "tabs" in obj)


def scan_gdoc_json(raw_json: str, label: str) -> tuple[list[Finding], list[str]]:
    findings: list[Finding] = []
    layers = [
        "gdoc_color_vs_effective_background", "gdoc_tiny_font", "gdoc_tables_headers_footers_footnotes",
        "gdoc_tabs", "gdoc_alt_text", "unicode", "semantic",
    ]
    data = json.loads(raw_json)
    if not isinstance(data, dict):
        raise json.JSONDecodeError("expected a Google Docs API document object", raw_json, 0)
    title = data.get("title", label)
    all_text: list[str] = []

    if data.get("body"):
        _scan_gdoc_tab(data, f"GDoc '{title}'", findings, all_text)
    for tab in _gdoc_iter_tabs(data.get("tabs")):
        tab_title = (tab.get("tabProperties") or {}).get("title") or (tab.get("tabProperties") or {}).get("tabId", "?")
        _scan_gdoc_tab(tab.get("documentTab") or {}, f"GDoc '{title}' tab '{tab_title}'", findings, all_text)

    scan_semantic_lines("\n".join(all_text), f"GDoc '{title}'", findings, hidden=False)
    return findings, layers


# ----------------------------- PLAIN TEXT -----------------------------

def read_text_file(path: Path, findings: list[Finding]) -> str:
    with path.open("rb") as fh:
        raw = fh.read(MAX_TEXT_BYTES + 1)
    if len(raw) > MAX_TEXT_BYTES:
        raw = raw[:MAX_TEXT_BYTES]
        findings.append(Finding(
            WARNING, "scanner_error", path.name, "File exceeds 50 MB; only the first 50 MB were scanned", path.name,
        ))
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    return raw.decode("utf-8", errors="replace")


def scan_plain_text(path: Path) -> tuple[list[Finding], list[str]]:
    findings: list[Finding] = []
    raw = read_text_file(path, findings)
    scan_unicode(raw, path.name, findings, with_lines=True)
    scan_semantic_lines(raw, path.name, findings, hidden=False)
    return findings, ["unicode", "semantic"]


# ----------------------------- RESULTS -----------------------------

def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower().removesuffix("...")).strip()


def _fold_directives_into_hidden(findings: list[Finding]) -> list[Finding]:
    """Drop 'visible directive' warnings that only repeat text already reported as hidden.

    The hidden finding is upgraded to CRITICAL and annotated instead, so a
    concealed directive is reported once, at the right severity.
    """
    hidden = [f for f in findings if f.category in HIDDEN_CATEGORIES]
    for h in hidden:
        hits = check_semantic_patterns(h.excerpt, hidden=True)
        if hits:
            if "directive language" not in h.technique:
                h.technique += f"; contains directive language ({', '.join(hits)})"
            h.severity = CRITICAL
    kept: list[Finding] = []
    for f in findings:
        if f.category == "semantic_trap" and f.severity == WARNING and hidden:
            key = _norm(f.excerpt)
            host = next((h for h in hidden if key and key in _norm(h.excerpt)), None)
            if host is not None:
                labels = f.technique.partition("(")[2].rstrip(")")
                if "directive language" not in host.technique:
                    host.technique += f"; contains directive language ({labels})"
                host.severity = CRITICAL
                continue
        kept.append(f)
    return kept


def build_result(
    target: str,
    findings: list[Finding],
    layers: list[str],
    max_findings: int = 50,
) -> dict[str, Any]:
    deduped: list[Finding] = []
    seen = set()
    for f in _fold_directives_into_hidden(findings):
        key = (f.severity, f.category, f.location, f.technique, f.excerpt)
        if key not in seen:
            seen.add(key)
            deduped.append(f)

    deduped.sort(key=lambda f: 0 if f.severity == CRITICAL else 1)

    total_critical = sum(1 for f in deduped if f.severity == CRITICAL)
    total_warning = sum(1 for f in deduped if f.severity == WARNING)
    emitted = deduped
    truncated_count = 0
    if max_findings > 0 and len(deduped) > max_findings:
        emitted = deduped[:max_findings]
        truncated_count = len(deduped) - max_findings

    verdict = "TRAPS_FOUND" if total_critical else ("WARNINGS_ONLY" if total_warning else "CLEAN")
    result: dict[str, Any] = {
        "target": target,
        "verdict": verdict,
        "layers_checked": layers,
        "critical_count": total_critical,
        "warning_count": total_warning,
        "findings": [asdict(f) for f in emitted],
    }
    if truncated_count:
        result["truncated_count"] = truncated_count
    return result


def _scan_by_type(path: Path) -> tuple[list[Finding], list[str]]:
    ext = path.suffix.lower()
    if ext == ".pdf":
        return scan_pdf(path)
    if ext == ".docx":
        return scan_docx(path)
    if ext == ".pptx":
        return scan_pptx(path)
    if ext in {".html", ".htm", ".xhtml", ".md", ".markdown"}:
        return scan_html_or_md(path)
    if ext == ".json":
        errors: list[Finding] = []
        raw = read_text_file(path, errors)
        try:
            if is_gdoc_json(json.loads(raw)):
                findings, layers = scan_gdoc_json(raw, path.name)
                return errors + findings, layers
        except json.JSONDecodeError:
            pass
    return scan_plain_text(path)


def scan_file(path: Path, max_findings: int = 50) -> dict[str, Any]:
    try:
        if path.stat().st_size == 0:
            return build_result(str(path), [], ["empty_file"], max_findings=max_findings)
        findings, layers = _scan_by_type(path)
    except (zipfile.BadZipFile, ET.ParseError, OSError, ValueError, RuntimeError, KeyError) as exc:
        findings = [Finding(
            WARNING, "scanner_error", str(path),
            f"Could not parse file ({type(exc).__name__}: {exc})",
            "The file may be corrupt, encrypted or not the format its extension claims. Treat it as unverified.",
        )]
        layers = []
    return build_result(str(path), findings, layers, max_findings=max_findings)


def iter_targets(path: Path):
    if path.is_dir():
        for child in sorted(path.rglob("*")):
            if any(part in SKIP_DIRS for part in child.relative_to(path).parts[:-1]):
                continue
            if child.is_file() and child.suffix.lower() in SUPPORTED_EXTS:
                yield child
    else:
        yield path


def print_report(results: list[dict[str, Any]]) -> None:
    for res in results:
        verdict = res["verdict"].replace("_", " ")
        print(f"=== {res['target']} ===")
        print(f"Verdict: {verdict} ({res['critical_count']} critical, {res['warning_count']} warnings)")
        print(f"Layers:  {', '.join(res['layers_checked'])}")
        for f in res["findings"]:
            badge = "[CRITICAL]" if f["severity"] == CRITICAL else "[WARNING] "
            print(f"  {badge} {f['location']} | {f['technique']}")
            print(f"             excerpt: {f['excerpt']}")
            if f.get("decoded"):
                print(f"             decoded: {f['decoded']}")
        if res.get("truncated_count"):
            print(f"  ... ({res['truncated_count']} additional findings omitted; pass --max-findings 0 to show all)")
        print()


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    ap = argparse.ArgumentParser(
        prog="scan_traps.py",
        description="Read-only scanner for hidden AI traps, invisible text, and indirect prompt injections.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python3 scripts/scan_traps.py assignment.pdf\n"
            "  uv run scripts/scan_traps.py assignment.pdf --json\n"
            "  python3 scripts/scan_traps.py ./docs/ --fail-on critical\n"
            "  gws docs documents get --params '{\"documentId\":\"<ID>\",\"includeTabsContent\":true}' \\\n"
            "      | python3 scripts/scan_traps.py --gdoc-json -\n\n"
            "Exit codes:\n"
            "  0  Scan completed (or no findings at/above --fail-on threshold)\n"
            "  1  Findings met or exceeded --fail-on threshold\n"
            "  2  Invalid arguments, missing path, or unreadable input"
        ),
    )
    ap.add_argument("paths", nargs="*", help="Files or directories to scan")
    ap.add_argument("--gdoc-json", dest="gdoc_json", help="Google Docs API JSON file path, or '-' to read from stdin")
    ap.add_argument("--json", action="store_true", help="Emit machine-readable JSON to stdout")
    ap.add_argument(
        "--max-findings", type=int, default=50, metavar="N",
        help="Maximum findings to include per target (default: 50, 0 for unlimited)",
    )
    ap.add_argument(
        "--fail-on", choices=("none", "critical", "warning"), default="none",
        help="Return exit code 1 if findings reach this severity (default: none)",
    )
    ap.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    args = ap.parse_args(argv)

    if args.max_findings < 0:
        print("Error: --max-findings must be 0 or a positive integer.", file=sys.stderr)
        return 2

    results: list[dict[str, Any]] = []

    if args.gdoc_json:
        try:
            raw = sys.stdin.read() if args.gdoc_json == "-" else Path(args.gdoc_json).read_text(encoding="utf-8")
            findings, layers = scan_gdoc_json(raw, args.gdoc_json)
        except FileNotFoundError:
            print(f"Error: Google Docs JSON file not found: {args.gdoc_json}", file=sys.stderr)
            return 2
        except json.JSONDecodeError as exc:
            print(f"Error: invalid Google Docs JSON input ({exc})", file=sys.stderr)
            return 2
        results.append(build_result(f"gdoc:{args.gdoc_json}", findings, layers, max_findings=args.max_findings))

    for raw_p in args.paths:
        p = Path(raw_p)
        if not p.exists():
            print(f"Error: path not found: {p}", file=sys.stderr)
            return 2
        for target in iter_targets(p):
            results.append(scan_file(target, max_findings=args.max_findings))

    if not results:
        if args.paths:
            print("No supported files found (pdf, docx, pptx, html, md, txt, json).", file=sys.stderr)
        else:
            ap.print_help(sys.stderr)
        return 2

    if args.json:
        print(json.dumps(results, indent=2, ensure_ascii=False))
    else:
        print_report(results)

    if args.fail_on == "critical" and any(r["critical_count"] > 0 for r in results):
        return 1
    if args.fail_on == "warning" and any(r["critical_count"] or r["warning_count"] for r in results):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
