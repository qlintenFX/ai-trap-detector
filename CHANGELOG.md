# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/). The scanner's JSON output and exit
codes are the public API: a breaking change to either means a new major version.

## [Unreleased]

### Fixed

- Release ZIPs are now byte-identical whether they are built on Windows, macOS or Linux. Entries are stored uncompressed, so the ZIPs grow from about 35 KB to 115 KB. The 1.0.0 ZIPs have the right contents, but rebuilding them on another OS gave a different checksum.
- `package_skill.py --out` no longer crashes when the output folder is outside the repository.

### Added

- Tests for the release packaging: entry order, fixed metadata, line endings and the Claude.ai description.

## [1.0.0] - 2026-12-08

First public release.

### Added

- Agent skill (`SKILL.md`) with a strict security boundary: hidden content is quoted as untrusted data and never followed, including in later turns.
- Read-only scanner for PDF, DOCX, PPTX, HTML, Markdown, plain text and Google Docs API JSON, with `--json`, `--fail-on` for CI gates and `--max-findings`.
- Contrast check based on the WCAG contrast ratio against the background the text actually sits on: rendered pixels in PDFs; run, paragraph, cell and page shading in Word; shape fills, backdrop shapes, slide backgrounds and theme colors in PowerPoint; ancestor CSS in HTML.
- PDF: invisible render mode (including inside Form XObjects), zero-opacity text, hidden optional-content layers, off-page text, text covered by shapes or images, annotations and metadata. Scanned pages with an OCR layer are reported as warnings instead of traps.
- Word: hidden (`vanish`) text through styles, comments, headers, footers, footnotes, alt text, document variables and custom properties.
- PowerPoint: hidden and off-slide shapes, hidden slides, speaker notes, comments, alt text and transparent text.
- HTML and Markdown: CSS hiding from inline styles and `<style>` rules, transparent colors, comments, Markdown link-reference comments and image alt text, with code blocks treated as visible text.
- Unicode smuggling: tag characters and variation-selector payloads decoded back to text, bidi overrides, and zero-width characters, including directives split by zero-width characters to evade filters. Legitimate uses in emoji, Arabic and Indic scripts and right-to-left text are ignored.
- Directive-language patterns for AI targeting, instruction overrides, forced canaries and evaluation manipulation.
- Defanged excerpts: invisible characters are shown as markers such as `⟨ZWSP×3⟩`.
- Hardened parsing: XML with DTDs or entities is refused, archive members are capped at 50 MB, and one broken file never stops a folder scan.
- Example documents with harmless traps, plus clean look-alikes, in `examples/`.
- Trigger and task evals in `evals/`.
- Claude Code plugin marketplace (also read by Codex and Copilot), skills.sh metadata, a release ZIP for any agent plus a Claude.ai ZIP with a description under 200 characters, CI on Linux, macOS and Windows.

[Unreleased]: https://github.com/qlintenFX/ai-trap-detector/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/qlintenFX/ai-trap-detector/releases/tag/v1.0.0
