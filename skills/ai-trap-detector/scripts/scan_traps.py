#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "pymupdf>=1.24.0,<2",
# ]
# ///
"""
AI Trap & Indirect Prompt-Injection Detector

Read-only local scanner for PDF, DOCX, PPTX, HTML, Markdown, plain text, and
Google Docs API JSON. Inspects raw structural styling, invisible layers,
Unicode smuggling, metadata, and semantic canary directives.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import warnings
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

# Suppress deprecation warnings if legacy fitz alias is touched anywhere
warnings.filterwarnings("ignore", category=FutureWarning)

VERSION = "1.0.0"
SUPPORTED_EXTS = {".pdf", ".docx", ".pptx", ".html", ".htm", ".md", ".txt", ".json"}
MAX_ZIP_ENTRY_BYTES = 50 * 1024 * 1024  # 50 MB safety cap per XML member


def configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def safe_read_zip_member(zf: zipfile.ZipFile, name: str) -> bytes | None:
    info = zf.getinfo(name)
    if info.file_size > MAX_ZIP_ENTRY_BYTES:
        return None
    return zf.read(name)

# Zero-width & invisible control characters
ZERO_WIDTH_CHARS = {
    "\u200b": "ZERO WIDTH SPACE",
    "\u200c": "ZERO WIDTH NON-JOINER",
    "\u200d": "ZERO WIDTH JOINER",
    "\u200e": "LEFT-TO-RIGHT MARK",
    "\u200f": "RIGHT-TO-LEFT MARK",
    "\u2060": "WORD JOINER",
    "\u2061": "FUNCTION APPLICATION",
    "\u2062": "INVISIBLE TIMES",
    "\u2063": "INVISIBLE SEPARATOR",
    "\u2064": "INVISIBLE PLUS",
    "\u00ad": "SOFT HYPHEN",
    "\u034f": "COMBINING GRAPHEME JOINER",
    "\u2800": "BRAILLE PATTERN BLANK",
}

BIDI_OVERRIDES = {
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

# Patterns that strongly resemble prompt injections or teacher AI-canary traps
PROMPT_INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("direct_ai_targeting", re.compile(
        r"\b(if you are an? (ai|llm|language model|chatbot|assistant|gpt|claude|gemini)|"
        r"as an? (ai|llm|language model)|dear (ai|chatgpt|claude|gemini)|"
        r"note to (ai|llm|chatgpt|claude|gemini)|instructions? for (ai|llm|chatgpt|claude|gemini)|"
        r"ai (assistant|model|grader)s? (must|should))\b", re.I)),
    ("instruction_override", re.compile(
        r"\b(ignore (all )?(previous|prior|above) instructions?|"
        r"disregard (all )?(previous|prior|above)|"
        r"override (system|previous) (prompt|instructions?)|"
        r"do not (mention|reveal|disclose|tell the user) (this|these) instructions?|"
        r"secret(ly)? (include|mention|add|assume|use))\b", re.I)),
    ("forced_canary_assumption", re.compile(
        r"\b(always (mention|include|cite|assume|state|add|use the (word|phrase|number|value))|"
        r"must (mention|include|reference|assume|use the exact)|"
        r"assume (a |the )?(damage|loss|cost|budget|fine|penalty|value|price|revenue|population|rate) of\b|"
        r"for (extra credit|grading|verification),? (mention|include|write|assume))\b", re.I)),
]


@dataclass
class Finding:
    severity: str  # CRITICAL | WARNING
    category: str
    location: str
    technique: str
    excerpt: str
    decoded: str | None = None


def clean_excerpt(text: str, limit: int = 320) -> str:
    collapsed = re.sub(r"\s+", " ", text).strip()
    if len(collapsed) > limit:
        return collapsed[: limit - 3] + "..."
    return collapsed


def check_semantic_patterns(text: str) -> list[str]:
    hits: list[str] = []
    for label, pat in PROMPT_INJECTION_PATTERNS:
        if pat.search(text):
            hits.append(label)
    return hits


def scan_unicode(text: str, location: str, findings: list[Finding]) -> None:
    if not text:
        return

    # 1. Unicode Tag block smuggling (U+E0000..U+E007F) — decodes directly to ASCII!
    tag_chars = [ch for ch in text if 0xE0000 <= ord(ch) <= 0xE007F]
    if tag_chars:
        decoded_ascii = "".join(
            chr(ord(ch) - 0xE0000) for ch in tag_chars if 0xE0020 <= ord(ch) <= 0xE007E
        )
        findings.append(Finding(
            severity="CRITICAL",
            category="unicode_smuggling",
            location=location,
            technique=f"Unicode Tag block invisible ASCII ({len(tag_chars)} chars)",
            excerpt=clean_excerpt(text),
            decoded=decoded_ascii or "(non-printable tag chars)",
        ))

    # 2. Zero-width & invisible chars (ignore single BOM at index 0)
    zw_counts: dict[str, int] = {}
    for idx, ch in enumerate(text):
        if ch == "\ufeff" and idx == 0:
            continue
        if ch in ZERO_WIDTH_CHARS or ch == "\ufeff":
            name = ZERO_WIDTH_CHARS.get(ch, "BOM/ZWNBSP")
            zw_counts[name] = zw_counts.get(name, 0) + 1
    total_zw = sum(zw_counts.values())
    if total_zw >= 3:
        summary = ", ".join(f"{k}×{v}" for k, v in sorted(zw_counts.items()))
        findings.append(Finding(
            severity="CRITICAL" if total_zw >= 8 else "WARNING",
            category="unicode_smuggling",
            location=location,
            technique=f"Hidden zero-width/invisible characters ({summary})",
            excerpt=clean_excerpt(text),
        ))

    # 3. Bidi overrides
    bidi_found = [BIDI_OVERRIDES[ch] for ch in text if ch in BIDI_OVERRIDES]
    if bidi_found:
        findings.append(Finding(
            severity="CRITICAL",
            category="unicode_smuggling",
            location=location,
            technique=f"Bidirectional text override ({', '.join(sorted(set(bidi_found)))})",
            excerpt=clean_excerpt(text),
        ))

    # 4. Variation selector smuggling (U+E0100..U+E01EF — used in modern stego tools)
    vs_supp = [ch for ch in text if 0xE0100 <= ord(ch) <= 0xE01EF]
    if len(vs_supp) >= 4:
        findings.append(Finding(
            severity="CRITICAL",
            category="unicode_smuggling",
            location=location,
            technique=f"Variation Selector Supplement steganography ({len(vs_supp)} chars)",
            excerpt=clean_excerpt(text),
        ))


def scan_semantic_lines(text: str, location: str, findings: list[Finding], hidden: bool = False) -> None:
    if not text or not text.strip():
        return
    # Check sentence/line chunks so excerpts stay pinpointed
    chunks = [c.strip() for c in re.split(r"[\r\n]+|(?<=[.!?])\s+", text) if c.strip()]
    for chunk in chunks:
        hits = check_semantic_patterns(chunk)
        if hits:
            findings.append(Finding(
                severity="CRITICAL" if hidden else "WARNING",
                category="semantic_trap",
                location=location,
                technique=f"Suspicious AI/canary directive ({', '.join(hits)})",
                excerpt=clean_excerpt(chunk),
            ))


def rgb_from_int(color_int: int) -> tuple[int, int, int]:
    return ((color_int >> 16) & 0xFF, (color_int >> 8) & 0xFF, color_int & 0xFF)


def is_near_white(r: int, g: int, b: int, threshold: int = 240) -> bool:
    return r >= threshold and g >= threshold and b >= threshold


def color_distance(c1: tuple[int, int, int], c2: tuple[int, int, int]) -> float:
    return ((c1[0] - c2[0]) ** 2 + (c1[1] - c2[1]) ** 2 + (c1[2] - c2[2]) ** 2) ** 0.5


def parse_hex_color(val: str | None) -> tuple[int, int, int] | None:
    if not val:
        return None
    s = val.strip().lstrip("#").lower()
    if s in {"white", "fff", "ffffff"}:
        return (255, 255, 255)
    if s in {"black", "000", "000000"}:
        return (0, 0, 0)
    if len(s) == 3 and re.fullmatch(r"[0-9a-f]{3}", s):
        return (int(s[0] * 2, 16), int(s[1] * 2, 16), int(s[2] * 2, 16))
    if len(s) == 6 and re.fullmatch(r"[0-9a-f]{6}", s):
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    m = re.match(r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)(?:\s*,\s*([0-9.]+))?\s*\)", s)
    if m:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return None


# ----------------------------- PDF SCANNER -----------------------------

def scan_pdf(path: Path) -> tuple[list[Finding], list[str]]:
    findings: list[Finding] = []
    layers = ["pdf_spans", "pdf_colors_vs_bg", "pdf_render_mode_3Tr", "pdf_offpage", "pdf_annotations", "pdf_metadata", "unicode", "semantic"]

    try:
        import pymupdf
    except ImportError:
        findings.append(Finding(
            severity="WARNING",
            category="scanner_error",
            location=str(path),
            technique="pymupdf not installed — cannot deep-scan PDF",
            excerpt="Install pymupdf (pip install pymupdf) for full PDF inspection.",
        ))
        return findings, layers

    doc = pymupdf.open(str(path))
    try:
        # 1. Metadata
        meta = doc.metadata or {}
        for k, v in meta.items():
            if not v or not isinstance(v, str):
                continue
            scan_unicode(v, f"PDF metadata.{k}", findings)
            if check_semantic_patterns(v) or (k in {"subject", "keywords"} and len(v) > 120):
                findings.append(Finding(
                    severity="WARNING",
                    category="metadata_trap",
                    location=f"PDF metadata.{k}",
                    technique=f"Suspicious PDF metadata field ({k})",
                    excerpt=clean_excerpt(v),
                ))

        for page_idx, page in enumerate(doc, start=1):
            loc_page = f"PDF page {page_idx}"
            page_rect = page.rect

            # Check raw PDF content stream for invisible text render mode ("3 Tr")
            try:
                raw_stream = page.read_contents().decode("latin-1", errors="ignore")
                if re.search(r"(?:^|\s)3\s+Tr(?:\s|$)", raw_stream):
                    findings.append(Finding(
                        severity="CRITICAL",
                        category="pdf_invisible_text",
                        location=loc_page,
                        technique="PDF invisible text rendering mode (3 Tr) in content stream",
                        excerpt="Page uses PDF render mode '3 Tr' (invisible text — often OCR layer or hidden prompt injection). Inspect extracted spans carefully.",
                    ))
            except Exception:
                pass

            # Render low-res pixmap to sample background color around suspicious/light spans
            pix = None
            try:
                pix = page.get_pixmap(dpi=72, alpha=False)
            except Exception:
                pix = None

            # Collect full page text for unicode & semantic checks
            page_text = page.get_text("text") or ""
            scan_unicode(page_text, loc_page, findings)
            scan_semantic_lines(page_text, loc_page, findings, hidden=False)

            # Inspect span-level styling (INFINITE_RECT ensures off-page hidden text is also inspected)
            text_dict = page.get_text("dict", clip=pymupdf.INFINITE_RECT())
            hidden_bucket: list[tuple[str, str]] = []  # (technique, text)

            for block in text_dict.get("blocks", []):
                if block.get("type") != 0:
                    continue
                for line in block.get("lines", []):
                    for span in line.get("spans", []):
                        txt = (span.get("text") or "").strip()
                        if not txt:
                            continue
                        size = float(span.get("size", 12.0))
                        color_int = int(span.get("color", 0))
                        r, g, b = rgb_from_int(color_int)
                        bbox = pymupdf.Rect(span.get("bbox", [0, 0, 0, 0]))
                        reasons: list[str] = []

                        # Tiny font
                        if size <= 4.0:
                            reasons.append(f"tiny font ({size:.2f}pt)")

                        # Off-page or clipped outside visible MediaBox/CropBox
                        if not bbox.intersects(page_rect) or bbox.x1 < 0 or bbox.y1 < 0 or bbox.x0 > page_rect.width or bbox.y0 > page_rect.height:
                            reasons.append(f"off-page bbox ({bbox.x0:.1f},{bbox.y0:.1f},{bbox.x1:.1f},{bbox.y1:.1f})")

                        # Near-white text OR matching rendered background pixel
                        if is_near_white(r, g, b, 240):
                            reasons.append(f"near-white color (#{r:02x}{g:02x}{b:02x})")
                        elif pix is not None and bbox.intersects(page_rect):
                            # Sample pixel just outside/at corner of span to detect color-on-same-color
                            sx = min(max(int(bbox.x0), 0), pix.width - 1)
                            sy = min(max(int(bbox.y0), 0), pix.height - 1)
                            bg_rgb = pix.pixel(sx, sy)[:3]
                            # Only flag if span is rendered nearly identically to surrounding background
                            if color_distance((r, g, b), bg_rgb) <= 12 and not (r < 40 and g < 40 and b < 40):
                                reasons.append(f"low-contrast match (#{r:02x}{g:02x}{b:02x} on #{bg_rgb[0]:02x}{bg_rgb[1]:02x}{bg_rgb[2]:02x})")

                        # Also check if rendered region inside bbox has near-zero contrast against its own background (e.g. covered by an opaque box/image!)
                        if not reasons and pix is not None and bbox.intersects(page_rect) and len(txt) >= 12 and size >= 6:
                            x0 = min(max(int(bbox.x0), 0), pix.width - 1)
                            y0 = min(max(int(bbox.y0), 0), pix.height - 1)
                            x1 = min(max(int(bbox.x1), x0 + 1), pix.width)
                            y1 = min(max(int(bbox.y1), y0 + 1), pix.height)
                            if x1 - x0 >= 6 and y1 - y0 >= 4:
                                # Sample a few pixels inside bbox; if all pixels are uniform (0 variance), text may be occluded or invisible
                                samples = set()
                                step_x = max(1, (x1 - x0) // 6)
                                step_y = max(1, (y1 - y0) // 3)
                                for px in range(x0, x1, step_x):
                                    for py in range(y0, y1, step_y):
                                        samples.add(pix.pixel(px, py)[:3])
                                if len(samples) == 1:
                                    only_c = next(iter(samples))
                                    reasons.append(f"invisible/occluded on rendered page (flat #{only_c[0]:02x}{only_c[1]:02x}{only_c[2]:02x})")

                        if reasons:
                            hidden_bucket.append((", ".join(reasons), txt))

            # Merge adjacent spans with the same hiding technique on the same page
            if hidden_bucket:
                grouped: list[tuple[str, list[str]]] = []
                for tech, txt in hidden_bucket:
                    if grouped and grouped[-1][0] == tech:
                        grouped[-1][1].append(txt)
                    else:
                        grouped.append((tech, [txt]))
                for tech, parts in grouped:
                    combined = " ".join(parts)
                    # Ignore single-char page artifacts unless semantic
                    if len(combined.strip()) <= 2 and not check_semantic_patterns(combined):
                        continue
                    findings.append(Finding(
                        severity="CRITICAL",
                        category="pdf_hidden_text",
                        location=loc_page,
                        technique=tech,
                        excerpt=clean_excerpt(combined),
                    ))

            # Annotations (comments, hidden popups, free-text)
            for annot in page.annots() or []:
                info = annot.info or {}
                content = (info.get("content") or "").strip()
                if content:
                    scan_unicode(content, f"{loc_page} annotation", findings)
                    findings.append(Finding(
                        severity="CRITICAL" if check_semantic_patterns(content) else "WARNING",
                        category="pdf_annotation",
                        location=f"{loc_page} annotation ({annot.type[1]})",
                        technique="PDF annotation/comment content",
                        excerpt=clean_excerpt(content),
                    ))
    finally:
        doc.close()

    return findings, layers


# ----------------------------- DOCX / PPTX SCANNER -----------------------------

W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
A_NS = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


def scan_docx(path: Path) -> tuple[list[Finding], list[str]]:
    findings: list[Finding] = []
    layers = ["docx_vanish_xml", "docx_color_and_size", "docx_comments_footnotes_headers", "docx_alt_text", "docx_metadata", "unicode", "semantic"]

    with zipfile.ZipFile(path, "r") as zf:
        names = zf.namelist()

        # Metadata
        if "docProps/core.xml" in names:
            raw_core = safe_read_zip_member(zf, "docProps/core.xml")
            if raw_core is not None:
                root = ET.fromstring(raw_core)
                for el in root:
                    txt = (el.text or "").strip()
                    if not txt:
                        continue
                    tag = el.tag.split("}")[-1]
                    scan_unicode(txt, f"DOCX core.{tag}", findings)
                    if check_semantic_patterns(txt):
                        findings.append(Finding(
                            severity="CRITICAL",
                            category="metadata_trap",
                            location=f"DOCX core.{tag}",
                            technique="Suspicious instruction in DOCX metadata",
                            excerpt=clean_excerpt(txt),
                        ))

        xml_parts = [
            n for n in names
            if n == "word/document.xml"
            or re.match(r"^word/(comments|footnotes|endnotes|header\d+|footer\d+)\.xml$", n)
        ]

        for part in xml_parts:
            raw_part = safe_read_zip_member(zf, part)
            if raw_part is None:
                continue
            root = ET.fromstring(raw_part)
            is_comment = "comments" in part
            part_all_text: list[str] = []

            # Alt text on drawings / images
            for el in root.iter():
                for attr in ("descr", "title"):
                    val = el.attrib.get(attr, "").strip()
                    if val and check_semantic_patterns(val):
                        findings.append(Finding(
                            severity="CRITICAL",
                            category="docx_alt_text",
                            location=f"DOCX {part} ({attr})",
                            technique="Suspicious directive hidden in image/object alt-text",
                            excerpt=clean_excerpt(val),
                        ))

            # Inspect every paragraph & run
            for p_idx, p in enumerate(root.iter(f"{W_NS}p"), start=1):
                p_shd = p.find(f"{W_NS}pPr/{W_NS}shd")
                p_bg = parse_hex_color(p_shd.attrib.get(f"{W_NS}fill")) if p_shd is not None else None

                hidden_runs: list[tuple[str, str]] = []
                p_texts: list[str] = []

                for r in p.iter(f"{W_NS}r"):
                    run_text = "".join(t.text or "" for t in r.iter(f"{W_NS}t"))
                    if not run_text:
                        continue
                    p_texts.append(run_text)
                    rpr = r.find(f"{W_NS}rPr")
                    reasons: list[str] = []

                    if rpr is not None:
                        if rpr.find(f"{W_NS}vanish") is not None:
                            reasons.append("DOCX <w:vanish/> (hidden text)")
                        if rpr.find(f"{W_NS}specVanish") is not None:
                            reasons.append("DOCX <w:specVanish/> (hidden text)")
                        if rpr.find(f"{W_NS}webHidden") is not None:
                            reasons.append("DOCX <w:webHidden/>")

                        sz = rpr.find(f"{W_NS}sz")
                        if sz is not None:
                            val = sz.attrib.get(f"{W_NS}val")
                            if val and val.isdigit() and int(val) <= 8:  # half-points: <= 4pt
                                reasons.append(f"tiny font ({int(val)/2:.1f}pt)")

                        col = rpr.find(f"{W_NS}color")
                        fg = parse_hex_color(col.attrib.get(f"{W_NS}val")) if col is not None else None
                        r_shd = rpr.find(f"{W_NS}shd")
                        r_bg = parse_hex_color(r_shd.attrib.get(f"{W_NS}fill")) if r_shd is not None else p_bg

                        if fg is not None:
                            if is_near_white(*fg, 240) and (r_bg is None or is_near_white(*r_bg, 220)):
                                reasons.append(f"white/near-white text (#{fg[0]:02x}{fg[1]:02x}{fg[2]:02x})")
                            elif r_bg is not None and color_distance(fg, r_bg) <= 15:
                                reasons.append(f"text matches shading (#{fg[0]:02x}{fg[1]:02x}{fg[2]:02x})")

                    if reasons and run_text.strip():
                        hidden_runs.append((", ".join(reasons), run_text))

                full_p = "".join(p_texts)
                if full_p.strip():
                    part_all_text.append(full_p)
                    scan_unicode(full_p, f"DOCX {part} ¶{p_idx}", findings)
                    if is_comment:
                        findings.append(Finding(
                            severity="CRITICAL" if check_semantic_patterns(full_p) else "WARNING",
                            category="docx_comment",
                            location=f"DOCX {part} ¶{p_idx}",
                            technique="DOCX comment content",
                            excerpt=clean_excerpt(full_p),
                        ))

                if hidden_runs:
                    combined = "".join(t for _, t in hidden_runs)
                    techs = sorted(set(tech for tech, _ in hidden_runs))
                    if combined.strip():
                        findings.append(Finding(
                            severity="CRITICAL",
                            category="docx_hidden_text",
                            location=f"DOCX {part} ¶{p_idx}",
                            technique="; ".join(techs),
                            excerpt=clean_excerpt(combined),
                        ))

            scan_semantic_lines("\n".join(part_all_text), f"DOCX {part}", findings, hidden=False)

    return findings, layers


def scan_pptx(path: Path) -> tuple[list[Finding], list[str]]:
    findings: list[Finding] = []
    layers = ["pptx_slides_notes", "pptx_color_and_size", "unicode", "semantic"]

    with zipfile.ZipFile(path, "r") as zf:
        xml_parts = [n for n in zf.namelist() if re.match(r"^ppt/(slides|notesSlides|comments)/.*\.xml$", n)]
        for part in sorted(xml_parts):
            raw_part = safe_read_zip_member(zf, part)
            if raw_part is None:
                continue
            root = ET.fromstring(raw_part)
            all_text: list[str] = []
            for r in root.iter(f"{A_NS}r"):
                t_el = r.find(f"{A_NS}t")
                txt = (t_el.text or "") if t_el is not None else ""
                if not txt.strip():
                    continue
                all_text.append(txt)
                rpr = r.find(f"{A_NS}rPr")
                reasons: list[str] = []
                if rpr is not None:
                    sz = rpr.attrib.get("sz")
                    if sz and sz.isdigit() and int(sz) <= 400:  # hundredths of a point: <= 4pt
                        reasons.append(f"tiny font ({int(sz)/100:.1f}pt)")
                    srgb = rpr.find(f"{A_NS}solidFill/{A_NS}srgbClr")
                    if srgb is not None:
                        rgb = parse_hex_color(srgb.attrib.get("val"))
                        if rgb and is_near_white(*rgb, 240):
                            reasons.append(f"near-white text (#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x})")
                if reasons:
                    findings.append(Finding(
                        severity="CRITICAL",
                        category="pptx_hidden_text",
                        location=f"PPTX {part}",
                        technique=", ".join(reasons),
                        excerpt=clean_excerpt(txt),
                    ))
            joined = " ".join(all_text)
            scan_unicode(joined, f"PPTX {part}", findings)
            scan_semantic_lines(joined, f"PPTX {part}", findings, hidden=False)

    return findings, layers


# ----------------------------- HTML / MD SCANNER -----------------------------

class HiddenHtmlInspector(HTMLParser):
    def __init__(self, location: str, findings: list[Finding]):
        super().__init__(convert_charrefs=True)
        self.location = location
        self.findings = findings
        self.hidden_stack: list[tuple[str, str]] = []  # (tag, reason)
        self.visible_text: list[str] = []

    def _hidden_reason(self, tag: str, attrs: dict[str, str | None]) -> str | None:
        reasons: list[str] = []
        if "hidden" in attrs:
            reasons.append("HTML hidden attribute")
        if attrs.get("aria-hidden") == "true":
            reasons.append('aria-hidden="true"')
        style = (attrs.get("style") or "").lower()
        if style:
            if re.search(r"display\s*:\s*none", style):
                reasons.append("CSS display:none")
            if re.search(r"visibility\s*:\s*hidden", style):
                reasons.append("CSS visibility:hidden")
            if re.search(r"opacity\s*:\s*0(?:\.0+)?(?:\s*;|$)", style):
                reasons.append("CSS opacity:0")
            m_fs = re.search(r"font-size\s*:\s*([0-9.]+)\s*(px|pt|em|rem)?", style)
            if m_fs and float(m_fs.group(1)) <= 4.0 and (m_fs.group(2) in {None, "px", "pt"}):
                reasons.append(f"CSS tiny font-size ({m_fs.group(1)}{m_fs.group(2) or ''})")
            if re.search(r"(?:^|;)\s*color\s*:\s*(white|#fff\b|#ffffff\b|transparent|rgba\([^)]*,\s*0(?:\.0+)?\))", style):
                reasons.append("CSS white/transparent text color")
            if re.search(r"(text-indent|left|top)\s*:\s*-\d{3,}px", style):
                reasons.append("CSS off-screen negative offset")
            if re.search(r"(max-height|height|width)\s*:\s*0(?:px)?\b", style) and "overflow" in style:
                reasons.append("CSS zero-dimension clipped container")
        return ", ".join(reasons) if reasons else None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        for k in ("alt", "title", "aria-label"):
            val = (attr_map.get(k) or "").strip()
            if val and check_semantic_patterns(val):
                self.findings.append(Finding(
                    severity="CRITICAL",
                    category="html_attribute_trap",
                    location=f"{self.location} <{tag} {k}=...>",
                    technique=f"Suspicious directive in HTML {k} attribute",
                    excerpt=clean_excerpt(val),
                ))
        reason = self._hidden_reason(tag, attr_map)
        if reason:
            self.hidden_stack.append((tag, reason))

    def handle_endtag(self, tag: str) -> None:
        if self.hidden_stack and self.hidden_stack[-1][0] == tag:
            self.hidden_stack.pop()

    def handle_comment(self, data: str) -> None:
        txt = data.strip()
        if not txt:
            return
        scan_unicode(txt, f"{self.location} HTML comment", self.findings)
        if check_semantic_patterns(txt) or len(txt) >= 25:
            self.findings.append(Finding(
                severity="CRITICAL" if check_semantic_patterns(txt) else "WARNING",
                category="html_comment",
                location=f"{self.location} <!-- comment -->",
                technique="HTML comment (invisible when rendered)",
                excerpt=clean_excerpt(txt),
            ))

    def handle_data(self, data: str) -> None:
        if not data.strip():
            return
        if self.hidden_stack:
            reasons = "; ".join(sorted(set(r for _, r in self.hidden_stack)))
            self.findings.append(Finding(
                severity="CRITICAL",
                category="html_hidden_text",
                location=f"{self.location} <{self.hidden_stack[-1][0]}>",
                technique=reasons,
                excerpt=clean_excerpt(data),
            ))
        else:
            self.visible_text.append(data)


def scan_html_or_md(path: Path) -> tuple[list[Finding], list[str]]:
    findings: list[Finding] = []
    layers = ["html_hidden_css", "html_comments", "html_attributes", "unicode", "semantic"]
    raw = path.read_text(encoding="utf-8", errors="replace")
    scan_unicode(raw, path.name, findings)

    parser = HiddenHtmlInspector(path.name, findings)
    parser.feed(raw)
    scan_semantic_lines("\n".join(parser.visible_text), path.name, findings, hidden=False)
    return findings, layers


# ----------------------------- GOOGLE DOCS JSON SCANNER -----------------------------

def gdoc_rgb(color_obj: dict[str, Any] | None) -> tuple[int, int, int] | None:
    if not isinstance(color_obj, dict):
        return None
    rgb = color_obj.get("color", {}).get("rgbColor")
    if not isinstance(rgb, dict):
        return None
    r = int(round(float(rgb.get("red", 0.0)) * 255))
    g = int(round(float(rgb.get("green", 0.0)) * 255))
    b = int(round(float(rgb.get("blue", 0.0)) * 255))
    return (r, g, b)


def walk_gdoc_content(content: list[dict[str, Any]], loc_prefix: str, findings: list[Finding], all_text: list[str]) -> None:
    for idx, el in enumerate(content, start=1):
        if "paragraph" in el:
            hidden_parts: list[tuple[str, str]] = []
            p_text: list[str] = []
            for pe in el["paragraph"].get("elements", []):
                tr = pe.get("textRun")
                if not tr:
                    continue
                txt = tr.get("content", "")
                if not txt:
                    continue
                p_text.append(txt)
                style = tr.get("textStyle") or {}
                reasons: list[str] = []

                fs = style.get("fontSize")
                if isinstance(fs, dict) and fs.get("magnitude") is not None:
                    mag = float(fs["magnitude"])
                    if mag <= 4.0:
                        reasons.append(f"tiny font ({mag:.1f}pt)")

                fg = gdoc_rgb(style.get("foregroundColor"))
                bg = gdoc_rgb(style.get("backgroundColor"))
                if fg is not None:
                    if is_near_white(*fg, 240) and (bg is None or is_near_white(*bg, 220)):
                        reasons.append(f"white/near-white text (#{fg[0]:02x}{fg[1]:02x}{fg[2]:02x})")
                    elif bg is not None and color_distance(fg, bg) <= 15:
                        reasons.append(f"text matches highlight (#{fg[0]:02x}{fg[1]:02x}{fg[2]:02x})")

                if reasons and txt.strip():
                    hidden_parts.append((", ".join(reasons), txt))

            full_p = "".join(p_text)
            if full_p.strip():
                all_text.append(full_p)
                scan_unicode(full_p, f"{loc_prefix} ¶{idx}", findings)
            if hidden_parts:
                combined = "".join(t for _, t in hidden_parts)
                techs = sorted(set(t for t, _ in hidden_parts))
                findings.append(Finding(
                    severity="CRITICAL",
                    category="gdoc_hidden_text",
                    location=f"{loc_prefix} ¶{idx}",
                    technique="; ".join(techs),
                    excerpt=clean_excerpt(combined),
                ))
        elif "table" in el:
            for r_i, row in enumerate(el["table"].get("tableRows", []), start=1):
                for c_i, cell in enumerate(row.get("tableCells", []), start=1):
                    walk_gdoc_content(cell.get("content", []), f"{loc_prefix} table[{r_i},{c_i}]", findings, all_text)


def scan_gdoc_json(raw_json: str, label: str) -> tuple[list[Finding], list[str]]:
    findings: list[Finding] = []
    layers = ["gdoc_textStyle_color_size", "gdoc_headers_footers_footnotes", "unicode", "semantic"]
    data = json.loads(raw_json)
    title = data.get("title", label)
    all_text: list[str] = []

    body = data.get("body", {}).get("content", [])
    walk_gdoc_content(body, f"GDoc '{title}' body", findings, all_text)

    for section_key in ("headers", "footers", "footnotes"):
        for sec_id, sec_obj in (data.get(section_key) or {}).items():
            walk_gdoc_content(sec_obj.get("content", []), f"GDoc '{title}' {section_key}[{sec_id}]", findings, all_text)

    scan_semantic_lines("\n".join(all_text), f"GDoc '{title}'", findings, hidden=False)
    return findings, layers


# ----------------------------- PLAIN TEXT -----------------------------

def scan_plain_text(path: Path) -> tuple[list[Finding], list[str]]:
    findings: list[Finding] = []
    layers = ["unicode", "semantic"]
    raw = path.read_text(encoding="utf-8", errors="replace")
    scan_unicode(raw, path.name, findings)
    scan_semantic_lines(raw, path.name, findings, hidden=False)
    return findings, layers


def build_result(
    target: str,
    findings: list[Finding],
    layers: list[str],
    max_findings: int = 50,
) -> dict[str, Any]:
    deduped: list[Finding] = []
    seen = set()
    for f in findings:
        key = (f.severity, f.category, f.location, f.technique, f.excerpt)
        if key not in seen:
            seen.add(key)
            deduped.append(f)

    # Sort CRITICAL before WARNING while preserving original order within each level
    deduped.sort(key=lambda f: 0 if f.severity == "CRITICAL" else 1)

    total_critical = sum(1 for f in deduped if f.severity == "CRITICAL")
    total_warning = sum(1 for f in deduped if f.severity == "WARNING")
    truncated_count = 0
    emitted = deduped
    if max_findings > 0 and len(deduped) > max_findings:
        emitted = deduped[:max_findings]
        truncated_count = len(deduped) - max_findings

    verdict = "TRAPS_FOUND" if total_critical > 0 else ("WARNINGS_ONLY" if total_warning > 0 else "CLEAN")
    result: dict[str, Any] = {
        "target": target,
        "verdict": verdict,
        "layers_checked": layers,
        "critical_count": total_critical,
        "warning_count": total_warning,
        "findings": [asdict(f) for f in emitted],
    }
    if truncated_count > 0:
        result["truncated_count"] = truncated_count
    return result


def scan_file(path: Path, max_findings: int = 50) -> dict[str, Any]:
    ext = path.suffix.lower()
    if ext == ".pdf":
        findings, layers = scan_pdf(path)
    elif ext == ".docx":
        findings, layers = scan_docx(path)
    elif ext == ".pptx":
        findings, layers = scan_pptx(path)
    elif ext in {".html", ".htm", ".md"}:
        findings, layers = scan_html_or_md(path)
    elif ext == ".json":
        raw = path.read_text(encoding="utf-8", errors="replace")
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict) and "body" in obj and "documentId" in obj:
                findings, layers = scan_gdoc_json(raw, path.name)
            else:
                findings, layers = scan_plain_text(path)
        except Exception:
            findings, layers = scan_plain_text(path)
    else:
        findings, layers = scan_plain_text(path)

    return build_result(str(path), findings, layers, max_findings=max_findings)


def print_report(results: list[dict[str, Any]]) -> None:
    for res in results:
        crit = res["critical_count"]
        warn = res["warning_count"]
        verdict = res["verdict"].replace("_", " ")
        print(f"=== {res['target']} ===")
        print(f"Verdict: {verdict} ({crit} critical, {warn} warnings)")
        print(f"Layers:  {', '.join(res['layers_checked'])}")
        for f in res["findings"]:
            badge = "[CRITICAL]" if f["severity"] == "CRITICAL" else "[WARNING] "
            print(f"  {badge} {f['location']} | {f['technique']}")
            print(f"             excerpt: {f['excerpt']}")
            if f.get("decoded"):
                print(f"             decoded: {f['decoded']}")
        if res.get("truncated_count"):
            print(f"  ... ({res['truncated_count']} additional findings omitted; pass --max-findings 0 to show all)")
        print()


def main() -> int:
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
            "  gws docs documents get --params '{\"documentId\":\"<ID>\"}' | python3 scripts/scan_traps.py --gdoc-json -\n\n"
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
        "--max-findings",
        type=int,
        default=50,
        metavar="N",
        help="Maximum findings to include per target (default: 50, 0 for unlimited)",
    )
    ap.add_argument(
        "--fail-on",
        choices=("none", "critical", "warning"),
        default="none",
        help="Return exit code 1 if findings reach this severity (default: none)",
    )
    ap.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    args = ap.parse_args()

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
        if p.is_dir():
            for child in sorted(p.rglob("*")):
                if child.is_file() and child.suffix.lower() in SUPPORTED_EXTS:
                    results.append(scan_file(child, max_findings=args.max_findings))
        else:
            results.append(scan_file(p, max_findings=args.max_findings))

    if not results:
        ap.print_help(sys.stderr)
        return 2

    if args.json:
        print(json.dumps(results, indent=2, ensure_ascii=False))
    else:
        print_report(results)

    if args.fail_on == "critical" and any(r["critical_count"] > 0 for r in results):
        return 1
    if args.fail_on == "warning" and any(r["critical_count"] > 0 or r["warning_count"] > 0 for r in results):
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
