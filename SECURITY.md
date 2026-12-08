# Security policy

## Reporting a vulnerability

Please report security problems privately through GitHub:
**Security → Report a vulnerability** on this repository
([direct link](https://github.com/qlintenFX/ai-trap-detector/security/advisories/new)).
Do not open a public issue for them.

Include the scanner version (`scan_traps.py --version`), your OS and Python
version, and a minimal file that reproduces the problem. If the file is
confidential, describe how to recreate it instead of attaching it.

You can expect an acknowledgement within 7 days and a fix or a plan within 30
days. Credit is given in the release notes unless you ask otherwise.

### What to report privately

- A way to make the scanner execute code, write files, make network requests or exhaust memory or CPU.
- A **new evasion technique**: a way to hide text from a human reader that the scanner misses, if it is not already publicly documented.
- A way for document content to escape the skill's quarantine, for example an excerpt that makes the agent follow hidden instructions despite `SKILL.md`.

Publicly known hiding techniques that the scanner misses can go in a regular
[missed trap issue](https://github.com/qlintenFX/ai-trap-detector/issues/new?template=missed_trap.yml).

## Supported versions

Only the latest release receives fixes.

## Threat model

The skill defends an AI agent against **content in a document that a human
reader cannot see**. The person sharing the document is assumed to be untrusted;
the person running the agent is trusted.

### What the scanner guarantees

- **Read-only.** It never modifies, converts, saves or uploads the files it scans. PDF layers are switched on in memory only.
- **No network access and no code execution.** It does not fetch linked stylesheets, images or fonts, and it does not run scripts or macros.
- **Hardened parsing.** XML that declares a DTD or entities is refused (no billion-laughs or external-entity attacks), archive members over 50 MB are skipped with a warning, and only the first 50 MB of a text file is read (also with a warning).
- **Failure isolation.** A file that cannot be parsed produces a `scanner_error` warning; it never stops a folder scan or reports CLEAN.
- **Defanged output.** Excerpts show invisible characters as visible markers, so a payload cannot hide inside the report itself.

### What it does not cover

- **Visible prompt injection.** Text anyone can read is not hidden. Directive-like visible text gets a warning, but the scanner is not a general prompt-injection classifier.
- **Text inside images**, including scanned pages without an OCR layer.
- **Font tricks** where a PDF font maps glyphs to different Unicode text than the shapes it draws.
- **External resources**: linked CSS, web fonts, remote images and content loaded by JavaScript.
- **Formats it does not parse**: `.doc`, `.ppt`, `.xls`/`.xlsx`, `.rtf`, `.eml`, `.epub`, images and archives.
- **Encrypted PDFs**, which are reported as a warning and not inspected.

A CLEAN verdict means no hidden content was found in the layers listed in the
result. It is not proof that a document is safe.
