# ai-trap-detector

An agent skill + deterministic Python scanner (`scripts/scan_traps.py`) that detects hidden AI
traps, prompt injections, invisible text, and canary instructions inside untrusted documents before
an AI agent accidentally obeys them.

## Install as a Skill

```bash
git clone https://github.com/qlintenFX/ai-trap-detector.git ~/.claude/skills/ai-trap-detector
```

Works with **Claude Code** (`~/.claude/skills`) and **Antigravity** (when `skills.json` includes
`~/.claude/skills`).

## Requirements

- **Python 3.10+** (DOCX, PPTX, HTML, Markdown, plain text, and Google Docs JSON use only Python stdlib)
- **`pymupdf`** (`pip install pymupdf`) for deep PDF inspection (white text, background-matched
  text, tiny fonts, off-page text, occluded text, invisible `3 Tr` render mode, annotations, metadata)

## Usage

```bash
# Scan a PDF, DOCX, PPTX, HTML, Markdown, or TXT file (or an entire folder)
python scripts/scan_traps.py ./assignment.pdf

# Machine-readable JSON output
python scripts/scan_traps.py ./assignment.docx --json

# Scan a Google Doc via gws (preserves font color & size!)
gws docs documents get --params '{"documentId":"<DOC_ID>"}' | python scripts/scan_traps.py --gdoc-json -
```
