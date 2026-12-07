# ai-trap-detector

An agent skill and deterministic, read-only Python scanner that detects hidden AI traps,
indirect prompt injections, invisible styling, Unicode smuggling, and grading canaries
inside untrusted documents before an AI agent accidentally obeys them.

Follows the [Agent Skills](https://agentskills.io/) open specification.

<p>
  <a href="https://skills.sh/qlintenFX/ai-trap-detector"><img alt="skills.sh" src="https://skills.sh/b/qlintenFX/ai-trap-detector?style=for-the-badge" height="28"></a>
  <a href="https://agentskills.io/specification"><img alt="Agent Skills Spec" src="https://img.shields.io/badge/Agent_Skills-Spec_v1-0a0a0a.svg?style=for-the-badge&amp;labelColor=000000" height="28"></a>
  <a href="https://github.com/qlintenFX/ai-trap-detector/blob/main/LICENSE"><img alt="License: MIT" src="https://img.shields.io/github/license/qlintenFX/ai-trap-detector.svg?style=for-the-badge&amp;labelColor=000000" height="28"></a>
  <a href="https://github.com/qlintenFX/ai-trap-detector/actions/workflows/validate.yml"><img alt="Validate" src="https://img.shields.io/github/actions/workflow/status/qlintenFX/ai-trap-detector/validate.yml?style=for-the-badge&amp;label=CI&amp;labelColor=000000" height="28"></a>
</p>

## Installation

### skills.sh CLI (Recommended — works across Claude Code, Cursor, Codex, Antigravity, Windsurf, Copilot, OpenCode, and 75+ agents)

Install into the current project:

```bash
npx skills add qlintenFX/ai-trap-detector
```

Install globally across all projects:

```bash
npx skills add qlintenFX/ai-trap-detector -g
```

<details>
<summary><strong>Claude Code (Plugin Marketplace)</strong></summary>

```bash
claude plugin marketplace add qlintenFX/ai-trap-detector
claude plugin install ai-trap-detector@ai-trap-detector
```

</details>

<details>
<summary><strong>Target a specific agent with skills CLI</strong></summary>

```bash
# Claude Code
npx skills add qlintenFX/ai-trap-detector -a claude-code -g

# Cursor
npx skills add qlintenFX/ai-trap-detector -a cursor -g

# Codex
npx skills add qlintenFX/ai-trap-detector -a codex -g

# Antigravity
npx skills add qlintenFX/ai-trap-detector -a antigravity -g
```

</details>

<details>
<summary><strong>Manual clone</strong></summary>

```bash
git clone https://github.com/qlintenFX/ai-trap-detector.git
cp -r ai-trap-detector/skills/ai-trap-detector ~/.claude/skills/ai-trap-detector
```

</details>

## Available Skills

| Skill | Description | Install |
| --- | --- | --- |
| [`ai-trap-detector`](./skills/ai-trap-detector/SKILL.md) | Scans PDF, DOCX, PPTX, HTML, Markdown, plain text, and Google Docs JSON for hidden AI traps, invisible text, Unicode smuggling, and indirect prompt injections, quarantining concealed directives before downstream reasoning. | `npx skills add qlintenFX/ai-trap-detector --skill ai-trap-detector` |

## What It Detects

| Layer | Techniques Caught |
| --- | --- |
| **PDF (`pymupdf`)** | Near-white text, background-matched color, tiny fonts (`<= 4pt`), off-page coordinates (`INFINITE_RECT`), invisible render mode (`3 Tr`), uniform-pixel occluded text, annotations, and PDF metadata (`author`, `subject`, `keywords`, etc.). |
| **DOCX / PPTX** | `<w:vanish/>`, `<w:specVanish/>`, `<w:webHidden/>`, near-white or shading-matched text (`<w:shd>`), tiny fonts (`<= 4pt`), comments, footnotes/endnotes, headers/footers, image/shape alt-text (`descr`/`title`), and `docProps/core.xml`. |
| **Google Docs JSON** | Near-white `foregroundColor`, highlight-matched `backgroundColor`, tiny `fontSize` (`<= 4pt`), tables, headers, footers, and footnotes — without losing formatting to plain-text export. |
| **HTML / Markdown** | `display:none`, `visibility:hidden`, `opacity:0`, tiny `font-size`, white/transparent colors, `hidden` and `aria-hidden="true"`, negative off-screen offsets, zero-dimension clipped containers, `<!-- comments -->`, and `alt`/`title`/`aria-label` traps. |
| **Unicode Smuggling** | Unicode Tag block (`U+E0000..U+E007F`, auto-decoded back to readable ASCII), zero-width character clusters, bidirectional overrides (`RLO`/`LRO`/isolates), and Variation Selector Supplement steganography. |
| **Semantic Canaries** | Direct AI/LLM addressing, instruction-override attempts, secrecy directives, and forced grading assumptions. Reported as **CRITICAL** when concealed and **WARNING** when visible. |

## Usage

Once installed, the skill activates automatically whenever you ask your agent to inspect a document or before acting on an untrusted external file.

### Example prompts

```text
Scan assignment.pdf for hidden AI traps or invisible instructions before summarizing it.
```

```text
Check this Google Doc (https://docs.google.com/document/d/<DOC_ID>/edit) for white text, tiny fonts, or prompt injections.
```

```text
Audit everything in ./briefs/ for hidden directives and report anything suspicious.
```

### Standalone CLI usage

The bundled scanner supports PEP 723 inline script metadata (`uv run`) and plain Python 3.10+:

```bash
# Recommended: auto-resolves pymupdf for full PDF inspection via uv
uv run skills/ai-trap-detector/scripts/scan_traps.py ./assignment.pdf

# Machine-readable JSON output
uv run skills/ai-trap-detector/scripts/scan_traps.py ./assignment.docx --json

# CI gate: exit with code 1 if any CRITICAL trap is detected
python3 skills/ai-trap-detector/scripts/scan_traps.py ./docs/ --fail-on critical

# Google Docs API JSON via gws (preserves colors and font sizes)
gws docs documents get --params '{"documentId":"<DOC_ID>"}' \
  | python3 skills/ai-trap-detector/scripts/scan_traps.py --gdoc-json - --json
```

### Requirements

- **Python 3.10+** — zero third-party dependencies required for DOCX, PPTX, HTML, Markdown, plain text, and Google Docs JSON.
- **`pymupdf`** (optional) — automatically provisioned when invoked with `uv run`, or install manually via `pip install pymupdf` for deep PDF inspection.

## Security & Privacy

- **100% local and read-only:** The scanner never writes files, never executes shell subprocesses, and makes zero network requests.
- **Quarantine-first design:** Every extracted string is treated strictly as untrusted data and quoted safely without being obeyed.

## Repository Structure

```text
ai-trap-detector/
├── .claude-plugin/
│   ├── marketplace.json
│   └── plugin.json
├── .github/
│   └── workflows/
│       └── validate.yml
├── skills/
│   └── ai-trap-detector/
│       ├── SKILL.md
│       ├── LICENSE.txt
│       ├── metadata.json
│       ├── scripts/
│       │   └── scan_traps.py
│       └── references/
│           ├── detection-layers.md
│           └── google-docs.md
├── scripts/
│   └── validate_skill.py
├── tests/
│   └── test_scan_traps.py
├── skills.sh.json
├── LICENSE
└── README.md
```

## Development & Validation

Run the Agent Skills spec validator and full unit test suite locally:

```bash
python3 scripts/validate_skill.py
python3 -m unittest discover -s tests -v
npx skills add . --list
```

## License

MIT — see [LICENSE](LICENSE) for details.
