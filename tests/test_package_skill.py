#!/usr/bin/env python3
"""Tests for scripts/package_skill.py.

The release workflow builds the ZIPs on Linux; contributors build them on any OS.
These checks run on every OS in CI and pin down each input that used to differ
between platforms, so the same sources give the same checksum everywhere.
"""

from __future__ import annotations

import importlib.util
import io
import re
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("package_skill", ROOT / "scripts" / "package_skill.py")
pkg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pkg)


def build(out_dir: Path) -> list[Path]:
    with redirect_stdout(io.StringIO()):
        pkg.build(out_dir)
    return sorted(out_dir.glob("*.zip"))


def frontmatter_description(skill_md: str) -> str:
    m = re.search(r"^description: >-\n((?:  .*\n)+)", skill_md, re.MULTILINE)
    assert m, "no folded description block"
    return " ".join(line.strip() for line in m.group(1).splitlines())


class PackageSkillTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.out = Path(cls._tmp.name)
        cls.zips = build(cls.out / "a")
        cls.version = pkg.skill_version()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def test_builds_both_zips_with_checksums(self) -> None:
        names = [z.name for z in self.zips]
        self.assertEqual(
            names, [f"ai-trap-detector-{self.version}-claude-ai.zip", f"ai-trap-detector-{self.version}.zip"]
        )
        for archive in self.zips:
            sha = archive.with_name(f"{archive.name}.sha256").read_text(encoding="utf-8")
            self.assertRegex(sha, rf"^[0-9a-f]{{64}}  {re.escape(archive.name)}\n$")

    def test_rebuild_is_byte_identical(self) -> None:
        again = build(self.out / "b")
        for first, second in zip(self.zips, again, strict=True):
            self.assertEqual(first.read_bytes(), second.read_bytes(), first.name)

    def test_entries_are_platform_independent(self) -> None:
        for archive in self.zips:
            with zipfile.ZipFile(archive) as zf:
                infos = zf.infolist()
                names = [i.filename for i in infos]
                # Byte order of POSIX paths, not the case-insensitive order Windows paths sort in.
                self.assertEqual(names, sorted(names), archive.name)
                self.assertIn("ai-trap-detector/SKILL.md", names)
                for info in infos:
                    with self.subTest(archive=archive.name, entry=info.filename):
                        self.assertTrue(info.filename.startswith("ai-trap-detector/"))
                        self.assertNotIn("__pycache__", info.filename)
                        self.assertEqual(info.create_system, 3)
                        self.assertEqual(info.compress_type, zipfile.ZIP_STORED)
                        self.assertEqual(info.date_time, pkg.FIXED_TIME)
                        executable = info.filename.endswith(".py") and "/scripts/" in info.filename
                        self.assertEqual(info.external_attr >> 16, 0o100755 if executable else 0o100644)
                        self.assertNotIn(b"\r\n", zf.read(info))

    def test_main_zip_matches_the_skill_folder(self) -> None:
        with zipfile.ZipFile(self.out / "a" / f"ai-trap-detector-{self.version}.zip") as zf:
            for info in zf.infolist():
                source = pkg.SKILL_DIR / info.filename.removeprefix("ai-trap-detector/")
                self.assertEqual(zf.read(info), source.read_bytes().replace(b"\r\n", b"\n"), info.filename)

    def test_claude_ai_zip_only_shortens_the_description(self) -> None:
        main = zipfile.ZipFile(self.out / "a" / f"ai-trap-detector-{self.version}.zip")
        short = zipfile.ZipFile(self.out / "a" / f"ai-trap-detector-{self.version}-claude-ai.zip")
        with main, short:
            self.assertEqual(main.namelist(), short.namelist())
            for name in main.namelist():
                if name != "ai-trap-detector/SKILL.md":
                    self.assertEqual(main.read(name), short.read(name), name)
            full_md = main.read("ai-trap-detector/SKILL.md").decode("utf-8")
            short_md = short.read("ai-trap-detector/SKILL.md").decode("utf-8")
        description = frontmatter_description(short_md)
        self.assertEqual(description, pkg.CLAUDE_AI_DESCRIPTION)
        self.assertLessEqual(len(description), pkg.CLAUDE_AI_MAX_DESCRIPTION)
        self.assertNotEqual(frontmatter_description(full_md), description)
        # Everything outside the description block is unchanged.
        strip = re.compile(r"^description: >-\n(?:  .*\n)+", re.MULTILINE)
        self.assertEqual(strip.sub("", full_md), strip.sub("", short_md))


if __name__ == "__main__":
    unittest.main()
