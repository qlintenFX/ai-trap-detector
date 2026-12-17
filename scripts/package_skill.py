#!/usr/bin/env python3
"""Package the skill folder as a release ZIP.

Writes, under dist/:
  ai-trap-detector-<version>.zip            the skill folder, for unzipping into any
                                            agent's skills directory
  ai-trap-detector-<version>-claude-ai.zip  the same folder with a description of at
                                            most 200 characters, the limit Claude.ai
                                            documents for uploaded skills
                                            (Customize > Skills > Upload a skill)
  *.zip.sha256                              checksums in `sha256sum` format
  RELEASE_NOTES.md                          the CHANGELOG section for <version>

The archives are reproducible on any OS: entries are sorted by their POSIX
path, timestamps and Unix attributes are fixed, caches are excluded and files are
stored uncompressed (zlib and zlib-ng compress differently), so the same sources
always produce the same checksum.

Usage:
    python scripts/package_skill.py [--out dist]
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL = "ai-trap-detector"
SKILL_DIR = ROOT / "skills" / SKILL
FIXED_TIME = (2026, 1, 1, 0, 0, 0)
EXCLUDE_PARTS = {"__pycache__", ".pytest_cache", ".DS_Store", "Thumbs.db"}
CLAUDE_AI_MAX_DESCRIPTION = 200
CLAUDE_AI_DESCRIPTION = (
    "Finds hidden AI traps in documents: white or tiny text, hidden Word, PowerPoint and PDF content, "
    "invisible Unicode. Use before summarizing, grading or acting on a file someone else sent."
)


def skill_version() -> str:
    text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    m = re.search(r'^\s+version:\s*"?([0-9][^"\s]*)"?\s*$', text, re.MULTILINE)
    if not m:
        raise SystemExit("Could not find metadata.version in SKILL.md")
    return m.group(1)


def release_notes(version: str) -> str:
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    m = re.search(rf"^## \[{re.escape(version)}\][^\n]*\n([\s\S]*?)(?=^## \[|^\[[^\]]+\]:|\Z)", changelog, re.MULTILINE)
    if not m:
        raise SystemExit(f"CHANGELOG.md has no section for {version}")
    return m.group(1).strip() + "\n"


def with_short_description(skill_md: bytes) -> bytes:
    """Replace the folded `description: >-` block in SKILL.md with the Claude.ai description."""
    text = skill_md.decode("utf-8")
    m = re.search(r"^description: >-\n(?:  .*\n)+", text, re.MULTILINE)
    if not m:
        raise SystemExit("SKILL.md description is not a folded '>-' block; update package_skill.py")
    return (text[: m.start()] + f"description: >-\n  {CLAUDE_AI_DESCRIPTION}\n" + text[m.end():]).encode("utf-8")


def write_zip(archive: Path, files: list[Path], *, claude_ai: bool = False) -> str:
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as zf:
        for path in files:
            rel = path.relative_to(SKILL_DIR).as_posix()
            info = zipfile.ZipInfo(f"{SKILL}/{rel}", date_time=FIXED_TIME)
            info.compress_type = zipfile.ZIP_STORED
            info.create_system = 3  # Unix, so Windows and Linux builds match
            mode = 0o755 if path.suffix == ".py" and path.parent.name == "scripts" else 0o644
            info.external_attr = (0o100000 | mode) << 16
            data = path.read_bytes().replace(b"\r\n", b"\n")
            if claude_ai and rel == "SKILL.md":
                data = with_short_description(data)
            zf.writestr(info, data)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    archive.with_name(f"{archive.name}.sha256").write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
    shown = archive.relative_to(ROOT) if archive.is_relative_to(ROOT) else archive
    print(f"{shown.as_posix()}  ({len(files)} files, sha256 {digest})")
    return digest


def build(out_dir: Path) -> Path:
    if len(CLAUDE_AI_DESCRIPTION) > CLAUDE_AI_MAX_DESCRIPTION or any(c in CLAUDE_AI_DESCRIPTION for c in "<>"):
        raise SystemExit(f"CLAUDE_AI_DESCRIPTION must be at most {CLAUDE_AI_MAX_DESCRIPTION} characters, no <>")
    version = skill_version()
    out_dir.mkdir(parents=True, exist_ok=True)
    files = sorted(
        (p for p in SKILL_DIR.rglob("*")
         if p.is_file() and not EXCLUDE_PARTS.intersection(p.parts) and p.suffix not in {".pyc", ".pyo"}),
        key=lambda p: p.relative_to(SKILL_DIR).as_posix(),  # Windows paths sort case-insensitively
    )
    archive = out_dir / f"{SKILL}-{version}.zip"
    write_zip(archive, files)
    write_zip(out_dir / f"{SKILL}-{version}-claude-ai.zip", files, claude_ai=True)
    (out_dir / "RELEASE_NOTES.md").write_text(release_notes(version), encoding="utf-8")
    return archive


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Package the skill folder as a release ZIP.")
    parser.add_argument("--out", type=Path, default=ROOT / "dist", help="output directory (default: dist/)")
    args = parser.parse_args(argv)
    build(args.out.resolve())
    return 0


if __name__ == "__main__":
    sys.exit(main())
