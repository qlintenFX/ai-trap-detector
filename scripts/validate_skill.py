#!/usr/bin/env python3
"""
Validate repository compliance with the Agent Skills specification (agentskills.io)
and skills.sh / Claude Code plugin conventions.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = ROOT / "skills"
NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def parse_frontmatter(raw: str) -> tuple[dict[str, object], str]:
    match = re.match(r"^\ufeff?---\r?\n([\s\S]*?)\r?\n---\r?\n?([\s\S]*)$", raw)
    if not match:
        raise ValueError("Missing YAML frontmatter delimited by ---")
    fm_text, body = match.group(1), match.group(2)

    data: dict[str, object] = {}
    lines = fm_text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip() or line.lstrip().startswith("#"):
            i += 1
            continue
        m = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", line)
        if not m:
            raise ValueError(f"Unexpected frontmatter line: {line!r}")
        key, val = m.group(1), m.group(2).strip()
        if val in {">", ">-", "|", "|-"}:
            block: list[str] = []
            i += 1
            while i < len(lines) and (lines[i].startswith("  ") or not lines[i].strip()):
                block.append(lines[i].strip())
                i += 1
            data[key] = " ".join(part for part in block if part).strip()
            continue
        if val == "":
            nested: dict[str, str] = {}
            i += 1
            while i < len(lines) and lines[i].startswith("  "):
                nm = re.match(r"^\s+([A-Za-z0-9_-]+)\s*:\s*(.*)$", lines[i])
                if not nm:
                    raise ValueError(f"Unexpected nested frontmatter line: {lines[i]!r}")
                nk, nv = nm.group(1), nm.group(2).strip().strip('"').strip("'")
                nested[nk] = nv
                i += 1
            data[key] = nested
            continue
        data[key] = val.strip('"').strip("'")
        i += 1
    return data, body


def validate() -> list[str]:
    errors: list[str] = []

    if not SKILLS_DIR.is_dir():
        return ["Missing skills/ directory at repository root"]

    skill_dirs = sorted(p for p in SKILLS_DIR.iterdir() if p.is_dir())
    if not skill_dirs:
        return ["No skill folders found under skills/"]

    discovered_skills: dict[str, dict[str, object]] = {}

    for sdir in skill_dirs:
        skill_md = sdir / "SKILL.md"
        if not skill_md.is_file():
            errors.append(f"{sdir.relative_to(ROOT)}: missing SKILL.md")
            continue

        raw = skill_md.read_text(encoding="utf-8")

        # Ensure no invisible Unicode smuggling accidentally exists in our own SKILL.md
        for ch in raw:
            cp = ord(ch)
            if 0xE0000 <= cp <= 0xE007F or cp in {0x200B, 0x200C, 0x200D, 0x202E, 0x2060}:
                errors.append(f"{skill_md.relative_to(ROOT)}: contains invisible/control Unicode U+{cp:04X}")
                break

        try:
            fm, body = parse_frontmatter(raw)
        except ValueError as exc:
            errors.append(f"{skill_md.relative_to(ROOT)}: {exc}")
            continue

        name = fm.get("name")
        desc = fm.get("description")
        compat = fm.get("compatibility")
        meta = fm.get("metadata")

        if not isinstance(name, str) or not name:
            errors.append(f"{skill_md.relative_to(ROOT)}: missing required string 'name'")
        else:
            if len(name) > 64:
                errors.append(f"{name}: name exceeds 64 chars ({len(name)})")
            if not NAME_RE.match(name):
                errors.append(f"{name}: name must be lowercase alphanumeric + single hyphens")
            if name != sdir.name:
                errors.append(f"{name}: frontmatter name does not match directory name {sdir.name!r}")

        if not isinstance(desc, str) or not desc:
            errors.append(f"{skill_md.relative_to(ROOT)}: missing required string 'description'")
        elif len(desc) > 1024:
            errors.append(f"{name}: description exceeds 1024 chars ({len(desc)})")

        if compat is not None and (not isinstance(compat, str) or len(compat) > 500):
            errors.append(f"{name}: compatibility must be a string <= 500 chars")

        body_lines = body.strip().splitlines()
        if len(body_lines) > 500:
            errors.append(f"{name}: SKILL.md body exceeds recommended 500 lines ({len(body_lines)})")

        # Verify all relative markdown links inside SKILL.md exist
        for link in re.findall(r"\[[^\]]+\]\(([^)]+)\)", body):
            if link.startswith(("http://", "https://", "#", "mailto:")):
                continue
            target = (sdir / link).resolve()
            if not target.exists():
                errors.append(f"{skill_md.relative_to(ROOT)}: broken relative link {link!r}")

        if isinstance(name, str):
            discovered_skills[name] = fm

        # Check metadata.json sync if present
        meta_json_path = sdir / "metadata.json"
        if meta_json_path.is_file():
            meta_json = json.loads(meta_json_path.read_text(encoding="utf-8"))
            if isinstance(meta, dict) and meta.get("version") and meta_json.get("version") != meta.get("version"):
                errors.append(
                    f"{name}: metadata.json version ({meta_json.get('version')}) != SKILL.md metadata.version ({meta.get('version')})"
                )

    # Validate skills.sh.json
    skills_sh_path = ROOT / "skills.sh.json"
    if not skills_sh_path.is_file():
        errors.append("Missing skills.sh.json at repository root")
    else:
        cfg = json.loads(skills_sh_path.read_text(encoding="utf-8"))
        if not isinstance(cfg.get("groupings"), list) or not cfg["groupings"]:
            errors.append("skills.sh.json: 'groupings' must be a non-empty array")
        else:
            for g in cfg["groupings"]:
                for slug in g.get("skills", []):
                    if slug not in discovered_skills:
                        errors.append(f"skills.sh.json: grouped skill {slug!r} not found under skills/")

    # Validate Claude Code plugin manifests
    plugin_path = ROOT / ".claude-plugin" / "plugin.json"
    marketplace_path = ROOT / ".claude-plugin" / "marketplace.json"
    for manifest_path in (plugin_path, marketplace_path):
        if not manifest_path.is_file():
            errors.append(f"Missing {manifest_path.relative_to(ROOT)}")

    if plugin_path.is_file():
        pj = json.loads(plugin_path.read_text(encoding="utf-8"))
        for sp in pj.get("skills", []):
            if not sp.startswith("./") or not (ROOT / sp / "SKILL.md").is_file():
                errors.append(f".claude-plugin/plugin.json: invalid skill path {sp!r}")
        if "ai-trap-detector" in discovered_skills:
            fm_meta = discovered_skills["ai-trap-detector"].get("metadata")
            if isinstance(fm_meta, dict) and pj.get("version") != fm_meta.get("version"):
                errors.append(
                    f".claude-plugin/plugin.json version ({pj.get('version')}) != SKILL.md version ({fm_meta.get('version')})"
                )

    if marketplace_path.is_file():
        mj = json.loads(marketplace_path.read_text(encoding="utf-8"))
        for plugin in mj.get("plugins", []):
            for sp in plugin.get("skills", []):
                if not sp.startswith("./") or not (ROOT / sp / "SKILL.md").is_file():
                    errors.append(f".claude-plugin/marketplace.json: invalid skill path {sp!r}")

    if not (ROOT / "LICENSE").is_file():
        errors.append("Missing LICENSE file at repository root")

    return errors


def main() -> int:
    errors = validate()
    if errors:
        print("Validation failed:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    print("All Agent Skills, skills.sh.json, and plugin manifest checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
