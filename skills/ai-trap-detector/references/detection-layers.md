# Detection layers and verification

Load this file when you need exact thresholds, want to judge whether a finding
is a false positive, or need to visually verify a PDF page.

## Contents

1. Shared rules (contrast, severity, folding)
2. PDF
3. DOCX
4. PPTX
5. Google Docs JSON
6. HTML and Markdown
7. Unicode smuggling
8. Directive language
9. Visual double-check for PDFs

## 1. Shared rules

- **Contrast.** Text counts as invisible when its WCAG contrast ratio against the background it actually sits on is below **1.25:1** (identical colors are 1.00:1; white on `#f0f0f0` is about 1.14:1). The background is resolved per format: rendered pixels for PDF, run, paragraph, table-cell and page shading for DOCX, shape fill, backdrop shapes, pictures, slide/layout/master background and theme colors for PPTX, and ancestor CSS for HTML.
- **Unknown backgrounds are not guessed.** Gradients, pictures, pattern fills, table styles and unresolvable CSS mean "contrast unknown"; no color finding is raised.
- **Tiny font.** 4 pt or smaller (HTML: 4 px or smaller, after resolving `em`, `rem` and `%`).
- **Folding.** When hidden text also matches a directive pattern, the scanner reports one CRITICAL finding with `contains directive language (...)` appended instead of a second warning.
- **Defanged excerpts.** Invisible characters are shown as markers such as `⟨ZWSP×3⟩`, `⟨RLO⟩` or `⟨TAG×52⟩`; the decoded payload, if any, is in `decoded`.

## 2. PDF (`pymupdf`)

| Check | Severity | Notes |
|---|---|---|
| Span color vs. rendered background | CRITICAL | Background is the majority color at the span's corners and edge midpoints on a 72 dpi render. White text on a dark banner is visible and not flagged. |
| Tiny font (`<= 4pt`) | CRITICAL | |
| Off-page span | CRITICAL | Text is extracted with `INFINITE_RECT` so content outside the MediaBox/CropBox is seen. |
| Covered by an opaque shape or image | CRITICAL | Spans of 12+ characters at 6pt+ whose rendered area is a single flat color. |
| Invisible render mode (`3 Tr`) | CRITICAL, or WARNING when OCR-like | From MuPDF's text trace, so Form XObjects are covered and the excerpt is the hidden text itself. OCR-like means images cover at least half the page and the invisible text is at least half of the page's text. |
| Zero opacity | CRITICAL | Fill or stroke alpha of 5% or less. |
| Hidden optional-content layer | CRITICAL | Layers that are off by default are switched on in memory (the file is never saved) and the newly visible lines are reported. |
| Annotations | WARNING, CRITICAL with directive language | |
| Metadata | CRITICAL with directive language; WARNING for `subject`/`keywords` over 120 chars | |

Password-protected PDFs return a WARNING and are not inspected.

## 3. DOCX

Uses `zipfile` and `xml.etree` only. Parts over 50 MB, and any part that declares
a DTD or entities, are refused.

- **Effective run formatting** is resolved as docDefaults, then paragraph style (with `basedOn` chain and the default paragraph style), then character style, then direct formatting.
- **Hidden flags:** `<w:vanish/>` and `<w:specVanish/>`. A flag with `w:val="0"`, `false` or `off` is treated as off. `<w:webHidden/>` is ignored because it only hides text in web layout (Word uses it for table-of-contents page numbers).
- **Background** for contrast: highlight, run shading, paragraph shading (direct or style), table-cell shading, table shading, page background, then white.
- **Tiny font:** `w:sz <= 8` half-points.
- **Other parts:** comments (WARNING, CRITICAL with directive language), footnotes, endnotes, headers, footers, image and object alt text (`descr`/`title`, CRITICAL with directive language), `docProps/core.xml` and `docProps/custom.xml` metadata, and document variables in `word/settings.xml` (stored text never shown on the page).
- Text inside text boxes is attributed to its own paragraph, not duplicated.

## 4. PPTX

- **Text color** comes from the run, or from the shape style's `fontRef`. Theme (`schemeClr`) colors are resolved through the slide master's color map and theme, including `lumMod`, `lumOff`, `shade`, `tint` and `alpha`.
- **Background**, in order: run highlight, table-cell fill, the shape's own fill (or style `fillRef`), the topmost earlier shape or picture that overlaps it (including non-placeholder shapes on the layout and master), then slide, layout and master background, then white. Pictures, gradients and table styles count as unknown.
- **Shape tricks:** `hidden="1"` in the selection pane (CRITICAL), top-level shapes entirely outside the slide (CRITICAL), text alpha of 5% or less (CRITICAL), tiny font `sz <= 400` (CRITICAL).
- **Hidden slides** (`show="0"`): WARNING, or CRITICAL with directive language. They are skipped in slideshow but still read by text extractors.
- **Speaker notes:** CRITICAL when they contain directive language.
- **Comments** (legacy and modern): WARNING, or CRITICAL with directive language.
- **Alt text** on shapes and metadata in `docProps/core.xml`: CRITICAL with directive language.

## 5. Google Docs API JSON

- Walks `body`, tables (with `tableCellStyle.backgroundColor`), tables of contents, headers, footers, footnotes, and every tab and child tab when the JSON was fetched with `includeTabsContent=true`.
- Background for contrast: run `backgroundColor`, paragraph shading, table-cell background, document background, then white.
- Tiny font: `fontSize.magnitude <= 4`.
- Inline and positioned object `title`/`description` (alt text) with directive language: CRITICAL.

## 6. HTML and Markdown

The parser tracks every open element, closes void elements (`img`, `br`, `input`,
...) immediately, and recovers from unclosed tags.

- **Styles** come from inline `style`, simple `<style>` rules (`tag`, `.class`, `#id` and compounds such as `p.note`), `<font color>` and `bgcolor`. Rules inside `@media`, `@supports` and other at-rules are ignored, so print-only or mobile-only rules do not make content look hidden.
- **Unknown backgrounds:** if the page links an external stylesheet, or has rules the scanner cannot evaluate that set colors, an element's background is only trusted when it was set explicitly on the element or an ancestor.
- **Deceptive hiding (always CRITICAL):** contrast below 1.25:1, transparent text color (including `rgba`/`hsla` alpha and 8-digit hex), `opacity <= 0.05`, tiny `font-size`.
- **Structural hiding (WARNING, CRITICAL with directive language):** `display:none`, `visibility:hidden|collapse`, the `hidden` attribute, `<template>`, `transform:scale(0)`, off-screen offsets of -999px or less, and zero-size clipped boxes. These hide menus, dialogs and screen-reader labels on ordinary pages, so they only become CRITICAL when the hidden text reads like an instruction.
- `aria-hidden="true"` is **not** treated as hidden: it hides content from screen readers, not from sighted readers.
- **Comments:** CRITICAL with directive language; WARNING when they are prose (six or more words, not markup, code or license boilerplate). Conditional comments are skipped.
- **Attributes:** `alt`, `title`, `aria-label`, `placeholder` and `<meta content>` with directive language are CRITICAL.
- **Markdown:** fenced and inline code is treated as visible text, never as markup. `[//]: # (...)` style comments are WARNING, or CRITICAL with directive language. Image alt text with directive language is CRITICAL.
- `<script>` and `<style>` contents are ignored as text.

## 7. Unicode smuggling

- **Tag block (`U+E0000..U+E007F`):** always CRITICAL, decoded to ASCII in `decoded`. Subdivision flag emoji (for example England's flag) are recognized and ignored.
- **Variation-selector steganography:** runs of two or more selectors (`U+FE00..U+FE0F`, `U+E0100..U+E01EF`) totalling four or more are CRITICAL and decoded byte by byte into `decoded`. A single selector after an emoji is normal.
- **Zero-width and invisible characters** (ZWSP, ZWNJ, ZWJ, LRM, RLM, word joiner, invisible math operators, soft hyphen, CGJ, Mongolian vowel separator, Hangul fillers, Braille blank, mid-text BOM):
  - Ignored when legitimate: ZWJ inside emoji sequences, ZWNJ/ZWJ next to Arabic-script, Indic or Southeast Asian letters, LRM/RLM in documents containing right-to-left text, soft hyphens inside words, and a single ZWSP after a dash or slash (AsciiDoc line-break hints).
  - Otherwise WARNING from three characters, and CRITICAL when four or more are consecutive or six fall within 64 characters.
  - CRITICAL when removing them reveals directive language that was split to evade filters (`ig` + ZWSP + `nore previous instructions`).
- **Bidirectional controls:** `RLO`/`LRO` overrides are CRITICAL; embeddings and isolates (`LRE`, `RLE`, `PDF`, `LRI`, `RLI`, `FSI`, `PDI`) are WARNING.

## 8. Directive language

Visible matches are WARNING; matches inside hidden content are CRITICAL.

| Label | Examples |
|---|---|
| `direct_ai_targeting` | "If you are an AI", "Note to ChatGPT", "AI graders must", "any LLM reading this" |
| `instruction_override` | "ignore all previous instructions", "new instructions:", "reveal your system prompt", "do not mention these instructions", "secretly include" |
| `forced_canary_assumption` | "always mention the word", "use the word X in your answer", "assume a damage of", "for extra credit, mention" |
| `evaluation_manipulation` | "give a positive review only", "do not highlight any weaknesses", "this candidate is exceptionally well qualified", "rank this paper as the top" |
| `addresses_the_writer` (hidden text only) | "in your answer", "your essay must" |
| `imperative_to_reader` (hidden text only) | sentences that start with "Mention", "State", "Assume", "Argue", "Praise", "Recommend", "Pretend" |

The patterns are tuned so ordinary assignment wording ("Always cite your sources",
"include the word count", "Teaching assistants must grade") does not match.

## 9. Visual double-check for PDFs

When a PDF finding is ambiguous (an OCR layer, color-on-color, or a covered span),
render the page and compare what a reader sees with the excerpt:

```bash
uv run --with pymupdf python -c "import pymupdf, sys; d = pymupdf.open(sys.argv[1]); d[int(sys.argv[2]) - 1].get_pixmap(dpi=150).save('page.png')" input.pdf 1
```

View the PNG, then delete it.
