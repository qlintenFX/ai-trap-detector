## What and why

<!-- What does this change and why? Link the issue it fixes. -->

## Checklist

- [ ] Tests added or updated (a fixture that must be flagged and, where relevant, a look-alike that must stay clean)
- [ ] `python -m unittest discover -s tests` passes
- [ ] `uvx ruff check .` passes
- [ ] `python scripts/validate_skill.py` passes
- [ ] `references/detection-layers.md` updated if thresholds or checks changed
- [ ] `CHANGELOG.md` updated under `Unreleased`
- [ ] No literal invisible characters added (use `chr()`)
