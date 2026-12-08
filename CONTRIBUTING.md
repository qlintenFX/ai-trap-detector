# Contributing

Thanks for helping. The most useful contributions are:

1. **Missed traps**: a way to hide text from a reader that the scanner does not catch.
2. **False positives**: a normal document that gets flagged.
3. Support for another format or editor quirk.

Open an issue first for anything larger than a small fix, so we can agree on
the approach. For a new evasion technique that is not publicly known, use a
[private security report](SECURITY.md) instead of an issue.

## Setup

You need Python 3.10 or newer. [uv](https://docs.astral.sh/uv/) is optional but
makes the commands below one-liners.

```bash
git clone https://github.com/qlintenFX/ai-trap-detector
cd ai-trap-detector
python -m pip install pymupdf      # only needed for the PDF tests
python -m unittest discover -s tests
```

Before opening a pull request, run:

```bash
python -m unittest discover -s tests
uvx ruff check .
python scripts/validate_skill.py
```

CI runs the same checks on Linux, macOS and Windows with Python 3.10 and 3.14,
plus a job without pymupdf.

## Adding or changing a detection

1. **Write the failing test first** in `tests/test_scan_traps.py`. Build the fixture in code (see the `docx_bytes`, `text_shape` and `write_pptx` helpers). Create invisible characters with `chr()`, never by pasting them: the validator rejects literal invisible characters anywhere outside `examples/`.
2. **Add a look-alike that must stay clean** if the check could fire on ordinary documents.
3. Implement the check in `skills/ai-trap-detector/scripts/scan_traps.py`. Keep it read-only, offline and standard-library-only (PDF code may use pymupdf).
4. **Check false positives on real files.** Run the scanner over a folder of ordinary documents you have (reports, slide decks, exported web pages) and look at every new finding.
5. Document the threshold in `skills/ai-trap-detector/references/detection-layers.md` and add a line under `Unreleased` in `CHANGELOG.md`.

### Severity guidelines

- **CRITICAL**: text deliberately concealed from a human (contrast, size, vanish flags, render mode, opacity, layers, off-page, smuggled Unicode) or hidden text that contains directive language.
- **WARNING**: a signal with common innocent uses (comments, OCR layers, `display:none` UI, scattered zero-width characters) or visible text that addresses an AI.

## Examples and evals

`examples/` is generated. Change `scripts/build_examples.py`, then run
`uv run scripts/build_examples.py` and commit the regenerated files together
with `examples/expected.json`. Payloads must stay harmless (canary words, fake
ratings), since people will open these files with their own agents.

`evals/` holds trigger queries and task evals for the skill; see
[evals/README.md](evals/README.md).

The README images, plugin icon and site images are rendered from `assets/src/`
with `uv run scripts/render_assets.py` (needs Chrome, Edge or Chromium). The
demo image uses real scanner output, so re-render it when the output changes.

## Releases

1. Bump the version in `SKILL.md` (`metadata.version`), `skills/ai-trap-detector/metadata.json`, `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json` (both places) and `VERSION` in `scan_traps.py`.
2. Move the `Unreleased` notes in `CHANGELOG.md` under the new version and date, and update the compare links.
3. Merge, then push a `vX.Y.Z` tag. The release workflow checks that every version matches the tag, runs the tests and publishes the ZIP with its SHA-256.

## Commit messages

Use [Conventional Commits](https://www.conventionalcommits.org/) (`feat:`,
`fix:`, `docs:`, `test:`, `ci:`, `chore:`).

## Code of conduct

This project follows the [Contributor Covenant](CODE_OF_CONDUCT.md).
