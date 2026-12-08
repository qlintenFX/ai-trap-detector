#!/usr/bin/env python3
"""Validate the repository before a commit or release.

Checks the skill against the Agent Skills specification (agentskills.io), the
Claude Code plugin and skills.sh manifests, version consistency across every
file that carries a version, relative links in Markdown and HTML, the eval
files, and the absence of invisible Unicode outside the intentional examples.

Usage:
    python scripts/validate_skill.py
    python scripts/validate_skill.py --expect-version 1.2.0   # release tags

Standard library only. Exit code 0 when everything passes, 1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = ROOT / "skills"
NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")
BOM = chr(0xFEFF)
SPEC_FIELDS = {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}
MAX_BODY_LINES = 500
MAX_BODY_TOKENS = 5000  # rough estimate: characters / 4

# Files under these paths contain hidden-text traps on purpose.
INTENTIONAL_TRAPS = ("examples/",)
TEXT_SUFFIXES = {
    ".md", ".py", ".json", ".yml", ".yaml", ".toml", ".txt", ".html", ".css", ".js",
    ".svg", ".cfg", ".ini", ".gitignore", ".gitattributes",
}
TEXT_NAMES = {"LICENSE", "CODEOWNERS", ".gitignore", ".gitattributes"}


class Report:
    def __init__(self) -> None:
        self.errors: list[str] = []

    def error(self, where: str | Path, message: str) -> None:
        if isinstance(where, Path):
            where = where.relative_to(ROOT).as_posix()
        self.errors.append(f"{where}: {message}")


# --------------------------------------------------------------------------- #
# Frontmatter
# --------------------------------------------------------------------------- #


def parse_frontmatter(raw: str) -> tuple[dict[str, object], str]:
    """Parse the small YAML subset used by SKILL.md (scalars, folded blocks, one nested map)."""
    raw = raw.removeprefix(BOM)
    match = re.match(r"^---\r?\n([\s\S]*?)\r?\n---\r?\n?([\s\S]*)$", raw)
    if not match:
        raise ValueError("missing YAML frontmatter delimited by ---")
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
            raise ValueError(f"unexpected frontmatter line: {line!r}")
        key, val = m.group(1), m.group(2).strip()
        if key in data:
            raise ValueError(f"duplicate frontmatter key {key!r}")
        if val in {">", ">-", "|", "|-"}:
            block: list[str] = []
            i += 1
            while i < len(lines) and (lines[i].startswith("  ") or not lines[i].strip()):
                block.append(lines[i].strip())
                i += 1
            joiner = "\n" if val.startswith("|") else " "
            data[key] = joiner.join(part for part in block if part).strip()
            continue
        if val == "":
            nested: dict[str, str] = {}
            i += 1
            while i < len(lines) and lines[i].startswith("  "):
                nm = re.match(r"^\s+([A-Za-z0-9_-]+)\s*:\s*(.*)$", lines[i])
                if not nm:
                    raise ValueError(f"unexpected nested frontmatter line: {lines[i]!r}")
                nested[nm.group(1)] = _unquote(nm.group(2).strip())
                i += 1
            data[key] = nested
            continue
        data[key] = _unquote(val)
        i += 1
    return data, body


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


# --------------------------------------------------------------------------- #
# Skill checks
# --------------------------------------------------------------------------- #


def check_skill(sdir: Path, report: Report) -> dict[str, object] | None:
    skill_md = sdir / "SKILL.md"
    if not skill_md.is_file():
        report.error(sdir, "missing SKILL.md")
        return None
    raw = skill_md.read_text(encoding="utf-8")
    try:
        fm, body = parse_frontmatter(raw)
    except ValueError as exc:
        report.error(skill_md, str(exc))
        return None

    unknown = sorted(set(fm) - SPEC_FIELDS)
    if unknown:
        report.error(skill_md, f"frontmatter keys not in the Agent Skills spec: {', '.join(unknown)}")

    name = fm.get("name")
    if not isinstance(name, str) or not name:
        report.error(skill_md, "missing required 'name'")
    else:
        if len(name) > 64:
            report.error(skill_md, f"name exceeds 64 characters ({len(name)})")
        if not NAME_RE.match(name):
            report.error(skill_md, "name must be lowercase letters, digits and single hyphens")
        if name != sdir.name:
            report.error(skill_md, f"name {name!r} does not match its directory {sdir.name!r}")

    desc = fm.get("description")
    if not isinstance(desc, str) or not desc:
        report.error(skill_md, "missing required 'description'")
    elif len(desc) > 1024:
        report.error(skill_md, f"description exceeds 1024 characters ({len(desc)})")
    elif "<" in desc or ">" in desc:
        report.error(skill_md, "description must not contain angle brackets")

    compat = fm.get("compatibility")
    if compat is not None and (not isinstance(compat, str) or not 1 <= len(compat) <= 500):
        report.error(skill_md, "compatibility must be a string of 1-500 characters")

    meta = fm.get("metadata")
    if meta is not None and not isinstance(meta, dict):
        report.error(skill_md, "metadata must be a map of string keys to string values")

    body_text = body.strip()
    if len(body_text.splitlines()) > MAX_BODY_LINES:
        report.error(skill_md, f"body exceeds {MAX_BODY_LINES} lines")
    if len(body_text) / 4 > MAX_BODY_TOKENS:
        report.error(skill_md, f"body is roughly {len(body_text) // 4} tokens; keep it under {MAX_BODY_TOKENS}")

    for ref in sorted((sdir / "references").glob("*.md")):
        if ref.name not in body:
            report.error(ref, "reference file is never linked from SKILL.md")

    return fm


# --------------------------------------------------------------------------- #
# Manifests and versions
# --------------------------------------------------------------------------- #


def load_json(path: Path, report: Report) -> dict | None:
    if not path.is_file():
        report.error(path, "missing file")
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        report.error(path, f"invalid JSON: {exc}")
        return None


def check_skill_paths(where: Path, paths: object, report: Report) -> None:
    if not isinstance(paths, list):
        return
    for sp in paths:
        if not isinstance(sp, str) or not sp.startswith("./") or not (ROOT / sp / "SKILL.md").is_file():
            report.error(where, f"invalid skill path {sp!r}")


def check_manifests(skills: dict[str, dict[str, object]], report: Report) -> dict[str, str]:
    versions: dict[str, str] = {}

    for name, fm in skills.items():
        meta = fm.get("metadata")
        if isinstance(meta, dict) and meta.get("version"):
            versions[f"skills/{name}/SKILL.md metadata.version"] = str(meta["version"])
        meta_json = SKILLS_DIR / name / "metadata.json"
        if meta_json.is_file():
            data = load_json(meta_json, report)
            if data and data.get("version"):
                versions[f"skills/{name}/metadata.json version"] = str(data["version"])
        script = SKILLS_DIR / name / "scripts" / "scan_traps.py"
        if script.is_file():
            m = re.search(r'^VERSION\s*=\s*"([^"]+)"', script.read_text(encoding="utf-8"), re.MULTILINE)
            if m:
                versions[f"skills/{name}/scripts/scan_traps.py VERSION"] = m.group(1)
            else:
                report.error(script, "no VERSION constant found")

    skills_sh = load_json(ROOT / "skills.sh.json", report)
    if skills_sh is not None:
        groupings = skills_sh.get("groupings")
        if not isinstance(groupings, list) or not groupings:
            report.error("skills.sh.json", "'groupings' must be a non-empty array")
        else:
            for group in groupings:
                for slug in group.get("skills", []):
                    if slug not in skills:
                        report.error("skills.sh.json", f"grouped skill {slug!r} not found under skills/")

    plugin_path = ROOT / ".claude-plugin" / "plugin.json"
    plugin = load_json(plugin_path, report)
    if plugin is not None:
        for key in ("name", "description", "version"):
            if not plugin.get(key):
                report.error(plugin_path, f"missing {key!r}")
        if plugin.get("version"):
            versions[".claude-plugin/plugin.json version"] = str(plugin["version"])
        check_skill_paths(plugin_path, plugin.get("skills"), report)

    market_path = ROOT / ".claude-plugin" / "marketplace.json"
    market = load_json(market_path, report)
    if market is not None:
        mname = market.get("name", "")
        if not isinstance(mname, str) or not NAME_RE.match(mname):
            report.error(market_path, "marketplace 'name' must be kebab-case")
        if not isinstance(market.get("owner"), dict) or not market["owner"].get("name"):
            report.error(market_path, "missing owner.name")
        if isinstance(market.get("metadata"), dict) and market["metadata"].get("version"):
            versions[".claude-plugin/marketplace.json metadata.version"] = str(market["metadata"]["version"])
        plugins = market.get("plugins")
        if not isinstance(plugins, list) or not plugins:
            report.error(market_path, "'plugins' must be a non-empty array")
        else:
            for entry in plugins:
                if plugin is not None and entry.get("name") == plugin.get("name") and entry.get("version"):
                    versions[f".claude-plugin/marketplace.json plugins[{entry['name']}].version"] = str(entry["version"])
                check_skill_paths(market_path, entry.get("skills"), report)

    changelog = ROOT / "CHANGELOG.md"
    if changelog.is_file():
        m = re.search(r"^## \[(\d+\.\d+\.\d+[^\]]*)\]", changelog.read_text(encoding="utf-8"), re.MULTILINE)
        if m:
            versions["CHANGELOG.md latest release"] = m.group(1)
        else:
            report.error(changelog, "no '## [X.Y.Z]' release heading found")
    else:
        report.error("CHANGELOG.md", "missing file")

    for where, value in versions.items():
        if not SEMVER_RE.match(value):
            report.error(where.split(" ")[0], f"{where} is not a semantic version: {value!r}")
    return versions


def check_version_sync(versions: dict[str, str], expected: str | None, report: Report) -> None:
    distinct = sorted(set(versions.values()))
    if len(distinct) > 1:
        detail = "; ".join(f"{k} = {v}" for k, v in versions.items())
        report.error("versions", f"out of sync: {detail}")
    if expected is not None:
        expected = expected.removeprefix("v")
        for where, value in versions.items():
            if value != expected:
                report.error("versions", f"{where} is {value}, expected {expected}")


# --------------------------------------------------------------------------- #
# Repository-wide checks
# --------------------------------------------------------------------------- #


def repo_files() -> list[Path]:
    try:
        out = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            cwd=ROOT, capture_output=True, check=True,
        ).stdout.decode("utf-8")
        files = [ROOT / p for p in out.split("\0") if p]
    except (OSError, subprocess.CalledProcessError):
        skip = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist"}
        files = [p for p in ROOT.rglob("*") if p.is_file() and not skip.intersection(p.relative_to(ROOT).parts)]
    return sorted(p for p in files if p.is_file())


def is_text(path: Path) -> bool:
    return path.suffix.lower() in TEXT_SUFFIXES or path.name in TEXT_NAMES


def invisible_reason(ch: str) -> str | None:
    cp = ord(ch)
    if 0xFE00 <= cp <= 0xFE0F or 0xE0100 <= cp <= 0xE01EF:
        return "variation selector"
    category = unicodedata.category(ch)
    if category == "Cf":
        return "format character"
    if category == "Co":
        return "private-use character"
    if category == "Cn":
        return "unassigned code point"
    if category == "Cc" and ch not in "\t\n\r":
        return "control character"
    return None


def check_repo_text(files: list[Path], report: Report) -> None:
    for path in files:
        rel = path.relative_to(ROOT).as_posix()
        if not is_text(path) or rel.startswith(INTENTIONAL_TRAPS):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            report.error(path, "not valid UTF-8")
            continue
        if text.startswith(BOM):
            report.error(path, "starts with a byte-order mark; save as UTF-8 without BOM")
            text = text[1:]
        for lineno, line in enumerate(text.splitlines(), 1):
            for ch in line:
                reason = invisible_reason(ch)
                if reason:
                    report.error(path, f"line {lineno}: invisible {reason} U+{ord(ch):04X}")
                    break


LINK_RE = re.compile(r"\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
HTML_REF_RE = re.compile(r"""\b(?:src|href|srcset)\s*=\s*["']([^"']+)["']""", re.IGNORECASE)


def check_links(files: list[Path], report: Report) -> None:
    for path in files:
        rel = path.relative_to(ROOT).as_posix()
        if path.suffix.lower() not in {".md", ".html"} or rel.startswith(INTENTIONAL_TRAPS):
            continue
        text = path.read_text(encoding="utf-8")
        # Ignore fenced code blocks: they hold commands and templates, not links.
        text = re.sub(r"^(```|~~~)[\s\S]*?^\1", "", text, flags=re.MULTILINE)
        targets = LINK_RE.findall(text)
        for ref in HTML_REF_RE.findall(text):
            targets.extend(part.strip().split(" ")[0] for part in ref.split(","))
        for target in targets:
            if not target or target.startswith(("http://", "https://", "#", "mailto:", "data:", "//")):
                continue
            target = target.split("#", 1)[0].split("?", 1)[0]
            if not target or "<" in target or "{" in target:
                continue
            if not (path.parent / target).resolve().exists():
                report.error(path, f"broken relative link {target!r}")


def check_evals(skills: dict[str, dict[str, object]], report: Report) -> None:
    evals_dir = ROOT / "evals"
    if not evals_dir.is_dir():
        return
    task_path = evals_dir / "evals.json"
    data = load_json(task_path, report)
    if data is not None:
        if data.get("skill_name") not in skills:
            report.error(task_path, f"skill_name {data.get('skill_name')!r} is not a skill in skills/")
        cases = data.get("evals")
        if not isinstance(cases, list) or not cases:
            report.error(task_path, "'evals' must be a non-empty array")
        else:
            seen: set[object] = set()
            for case in cases:
                cid = case.get("id")
                if cid in seen:
                    report.error(task_path, f"duplicate eval id {cid!r}")
                seen.add(cid)
                for key in ("prompt", "expected_output"):
                    if not isinstance(case.get(key), str) or not case[key].strip():
                        report.error(task_path, f"eval {cid!r}: missing {key!r}")
                for rel in case.get("files", []):
                    # Paths are relative to the repository root (evals live outside the skill folder).
                    if not (ROOT / rel).resolve().exists():
                        report.error(task_path, f"eval {cid!r}: file {rel!r} not found")
                assertions = case.get("assertions", [])
                if not isinstance(assertions, list) or not all(isinstance(a, str) and a for a in assertions):
                    report.error(task_path, f"eval {cid!r}: 'assertions' must be a list of strings")

    trigger_path = evals_dir / "eval_queries.json"
    if trigger_path.is_file():
        queries = load_json(trigger_path, report)
        if not isinstance(queries, list) or not queries:
            report.error(trigger_path, "must be a non-empty array")
        else:
            for item in queries:
                if not isinstance(item, dict) or not isinstance(item.get("query"), str) \
                        or not isinstance(item.get("should_trigger"), bool):
                    report.error(trigger_path, f"each entry needs 'query' (string) and 'should_trigger' (bool): {item!r}")
            positives = sum(1 for q in queries if isinstance(q, dict) and q.get("should_trigger") is True)
            if positives == 0 or positives == len(queries):
                report.error(trigger_path, "include both should-trigger and should-not-trigger queries")


def validate(expected_version: str | None = None) -> list[str]:
    report = Report()
    if not SKILLS_DIR.is_dir():
        return ["skills/: missing directory"]
    skill_dirs = sorted(p for p in SKILLS_DIR.iterdir() if p.is_dir())
    if not skill_dirs:
        return ["skills/: no skill folders found"]

    skills: dict[str, dict[str, object]] = {}
    for sdir in skill_dirs:
        fm = check_skill(sdir, report)
        if fm is not None and isinstance(fm.get("name"), str):
            skills[str(fm["name"])] = fm

    versions = check_manifests(skills, report)
    check_version_sync(versions, expected_version, report)

    files = repo_files()
    check_repo_text(files, report)
    check_links(files, report)
    check_evals(skills, report)

    for required in ("LICENSE", "README.md", "SECURITY.md"):
        if not (ROOT / required).is_file():
            report.error(required, "missing file")
    return report.errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--expect-version", metavar="X.Y.Z", help="fail unless every version equals this one")
    args = parser.parse_args(argv)

    errors = validate(args.expect_version)
    if errors:
        print(f"Validation failed ({len(errors)} problem{'s' if len(errors) != 1 else ''}):", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    print("All checks passed: skill spec, manifests, versions, links, evals and invisible Unicode.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
