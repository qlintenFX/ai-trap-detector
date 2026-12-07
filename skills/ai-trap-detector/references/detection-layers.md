# Detection Layers & Verification Reference

Load this file when investigating ambiguous findings, tuning false-positive judgement,
or performing a visual double-check on a flagged PDF page.

## 1. PDF (`pymupdf`)

- **Metadata:** Scans `author`, `title`, `subject`, `keywords`, `creator`, and `producer` for Unicode smuggling, semantic canary patterns, or unusually long (`> 120` chars) `subject`/`keywords` fields.
- **Invisible render mode (`3 Tr`):** Scans the raw PDF content stream for the `3 Tr` operator.
  - *False-positive note:* OCR'd scans legitimately embed an invisible `3 Tr` text layer matching the visible image text. Compare extracted text against the rendered page to distinguish normal OCR from concealed prompt injections.
- **Off-page text (`INFINITE_RECT`):** Extracts text spans with `clip=pymupdf.INFINITE_RECT()` and flags spans whose bounding box lies outside the visible page rectangle (`MediaBox`/`CropBox`).
- **Tiny fonts:** Flags non-empty spans with `size <= 4.0pt`.
- **White / background-matched text:** Flags near-white text (`R,G,B >= 240`) and non-dark text within Euclidean RGB distance `<= 12` of the sampled 72-DPI background pixel.
- **Occluded text:** For spans of `>= 12` characters at `>= 6pt`, samples pixels across the span bounding box on the rendered page. If all sampled pixels are identical (zero visual variance), the text is likely covered by an opaque shape or image.
- **Annotations:** Inspects all page annotations/comments (`CRITICAL` if semantic patterns match, `WARNING` otherwise).

### Visual Double-Check for Subtle PDFs

When a PDF flags color-on-color, occlusion, or `3 Tr`, render the page to PNG and visually verify what a human reader sees versus the extracted text:

```bash
uv run --with pymupdf python -c "import pymupdf; doc = pymupdf.open('input.pdf'); doc[0].get_pixmap(dpi=150).save('page1.png')"
```

Remove the temporary PNG after verification.

## 2. Office Open XML (`.docx`, `.pptx`)

Uses Python's built-in `zipfile` and `xml.etree.ElementTree` (zero external dependencies) with a 50 MB per-member safety cap.

- **DOCX XML visibility flags:** `<w:vanish/>`, `<w:specVanish/>`, and `<w:webHidden/>` inside `<w:rPr>`.
- **DOCX color & size:** `<w:sz>` `<= 8` half-points (`<= 4.0pt`), near-white `<w:color>` on white/unshaded background, or `<w:color>` within Euclidean RGB distance `<= 15` of run/paragraph `<w:shd w:fill="...">`.
- **DOCX secondary parts:** `docProps/core.xml`, `word/comments.xml`, `word/footnotes.xml`, `word/endnotes.xml`, `word/header*.xml`, `word/footer*.xml`, and drawing `descr`/`title` alt-text attributes.
- **PPTX parts:** All `ppt/slides/*.xml`, `ppt/notesSlides/*.xml`, and `ppt/comments/*.xml` for `sz <= 400` (`<= 4.0pt`), near-white `srgbClr`, Unicode smuggling, and semantic patterns.

## 3. Google Docs API JSON

Inspects `body.content`, nested `table` cells, `headers`, `footers`, and `footnotes`:
- `textStyle.fontSize.magnitude <= 4.0`
- Near-white `foregroundColor` when `backgroundColor` is unset or near-white
- `foregroundColor` matching `backgroundColor` (highlight-on-same-color) within RGB distance `<= 15`
- Unicode smuggling and semantic patterns across all extracted text

## 4. HTML & Markdown

- **CSS hiding:** `display:none`, `visibility:hidden`, `opacity:0`, `font-size <= 4px/4pt`, `color: white/#fff/#ffffff/transparent/rgba(..., 0)`, off-screen negative `text-indent`/`left`/`top` (`<= -100px`), and zero-dimension `overflow` clipped containers.
- **HTML attributes:** `hidden`, `aria-hidden="true"`, and semantic directives inside `alt`, `title`, or `aria-label`.
- **HTML comments:** `<!-- ... -->` blocks matching semantic patterns (`CRITICAL`) or `>= 25` characters (`WARNING`).

## 5. Unicode Smuggling

- **Unicode Tag block (`U+E0000..U+E007F`):** Always `CRITICAL`. Printable ASCII range (`U+E0020..U+E007E`) is automatically decoded (`ord(ch) - 0xE0000`) and returned in the `decoded` field.
- **Zero-width & invisible characters:** Counts `ZWSP`, `ZWNJ`, `ZWJ`, `LRM`, `RLM`, `WJ`, invisible math operators, soft hyphens, and mid-string BOMs (`WARNING` at `>= 3`, `CRITICAL` at `>= 8`). A single leading BOM at index `0` is ignored.
- **Bidirectional overrides:** `LRE`, `RLE`, `PDF`, `LRO`, `RLO`, `LRI`, `RLI`, `FSI`, `PDI` — always `CRITICAL`.
- **Variation Selector Supplement (`U+E0100..U+E01EF`):** `CRITICAL` when `>= 4` selectors appear.

## 6. Semantic Canaries

Matches three categories of suspicious directives:
1. **Direct AI targeting** (addressing an AI, LLM, chatbot, or automated grader)
2. **Instruction overrides & secrecy** (attempts to override prior directives or instruct the model not to disclose hidden text)
3. **Forced canary assumptions** (mandating arbitrary numbers, words, or extra-credit phrases)

Findings are `CRITICAL` when found inside a hidden layer and `WARNING` when visible in normal prose so the user can decide whether the directive is legitimate.
