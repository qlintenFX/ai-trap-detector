#!/usr/bin/env python3
"""Package the skill folder as a release ZIP.

Writes, under dist/:
  ai-trap-detector-<version>.zip         the skill folder, ready for Claude.ai
                                         (Settings > Capabilities > Skills > Upload)
                                         or for unzipping into any agent's skills dir
  ai-trap-detector-<version>.zip.sha256  checksum in `sha256sum` format
  RELEASE_NOTES.md                       the CHANGELOG section for <version>

The archive is reproducible: entries are sorted, timestamps are fixed and
caches are excluded, so the same sources always produce the same checksum.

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


def build(out_dir: Path) -> Path:
    version = skill_version()
    out_dir.mkdir(parents=True, exist_ok=True)
    archive = out_dir / f"{SKILL}-{version}.zip"

    files = sorted(
        p for p in SKILL_DIR.rglob("*")
        if p.is_file() and not EXCLUDE_PARTS.intersection(p.parts) and p.suffix not in {".pyc", ".pyo"}
    )
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for path in files:
            arcname = f"{SKILL}/{path.relative_to(SKILL_DIR).as_posix()}"
            info = zipfile.ZipInfo(arcname, date_time=FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            mode = 0o755 if path.suffix == ".py" and path.parent.name == "scripts" else 0o644
            info.external_attr = (0o100000 | mode) << 16
            zf.writestr(info, path.read_bytes().replace(b"\r\n", b"\n"))

    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (out_dir / f"{archive.name}.sha256").write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
    (out_dir / "RELEASE_NOTES.md").write_text(release_notes(version), encoding="utf-8")

    print(f"{archive.relative_to(ROOT).as_posix()}  ({len(files)} files, sha256 {digest})")
    return archive


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Package the skill folder as a release ZIP.")
    parser.add_argument("--out", type=Path, default=ROOT / "dist", help="output directory (default: dist/)")
    args = parser.parse_args(argv)
    build(args.out.resolve())
    return 0


if __name__ == "__main__":
    sys.exit(main())
