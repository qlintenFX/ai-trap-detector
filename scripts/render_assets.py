#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "pymupdf>=1.24,<3",
#   "pillow>=10",
# ]
# ///
"""Render the plugin icon, README images, social preview and site images.

The sources are HTML/SVG files in assets/src/, screenshotted with headless
Chrome (or Edge/Chromium). The demo image uses a real rendering of
examples/trap-resume.pdf and real scanner output. Run from anywhere:

    uv run scripts/render_assets.py

Set CHROME=/path/to/chrome if no Chromium-based browser is found.
"""

from __future__ import annotations

import html
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pymupdf
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "assets" / "src"
SCANNER = ROOT / "skills" / "ai-trap-detector" / "scripts" / "scan_traps.py"
DEMO_PDF = ROOT / "examples" / "trap-resume.pdf"
DEMO_PAGE_WIDTH = 440  # CSS px, must match .page width in demo.html

CHROME_PATHS = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
)


def find_chrome() -> str:
    if os.environ.get("CHROME"):
        return os.environ["CHROME"]
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "msedge"):
        found = shutil.which(name)
        if found:
            return found
    for candidate in CHROME_PATHS:
        if Path(candidate).exists():
            return candidate
    raise SystemExit("No Chromium-based browser found. Set CHROME=/path/to/chrome.")


def shoot(chrome: str, url: str, out: Path, width: int, height: int, *, scale: float = 1, transparent: bool = False) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as profile:
        args = [
            chrome, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
            "--no-default-browser-check", f"--user-data-dir={profile}",
            f"--window-size={width},{height}", f"--force-device-scale-factor={scale}", f"--screenshot={out}",
        ]
        if transparent:
            args.append("--default-background-color=00000000")
        subprocess.run([*args, url], check=True, capture_output=True, timeout=120)
    image = Image.open(out)
    if not transparent:
        image = image.convert("RGB")
    image.save(out, optimize=True)
    print(f"{out.relative_to(ROOT).as_posix()}  {image.size[0]}x{image.size[1]}  {out.stat().st_size // 1024} KB")


def colorize(output: str) -> str:
    lines = []
    for line in output.rstrip().splitlines():
        text = html.escape(line)
        stripped = line.strip()
        if line.startswith("=== "):
            text = f'<span class="file">{text}</span>'
        elif line.startswith("Verdict: TRAPS FOUND"):
            text = f'<span class="verdict-trap">{text}</span>'
        elif line.startswith("Verdict: CLEAN"):
            text = f'<span class="verdict-clean">{text}</span>'
        elif line.startswith("Layers:"):
            text = f'<span class="dim">{text}</span>'
        elif "[CRITICAL]" in line:
            text = text.replace("[CRITICAL]", '<span class="crit">CRITICAL</span>', 1)
        elif "[WARNING]" in line:
            text = text.replace("[WARNING]", '<span class="warn">WARNING</span>', 1)
        elif stripped.startswith(("excerpt:", "decoded:")):
            label, _, value = text.partition(":")
            css = "ex" if stripped.startswith("excerpt:") else "dec"
            text = f'<span class="dim">{label}:</span><span class="{css}">{value}</span>'
        lines.append(text)
    return "\n".join(lines)


def hidden_marks(page: pymupdf.Page) -> list[tuple[pymupdf.Rect, str]]:
    """Locate the white and tiny spans in the demo PDF so the image can outline them."""
    marks: dict[str, pymupdf.Rect] = {}
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            for span in line["spans"]:
                if not span["text"].strip():
                    continue
                if span["color"] == 0xFFFFFF:
                    label = "white text"
                elif span["size"] <= 4:
                    label = f"{span['size']:g} pt text"
                else:
                    continue
                marks[label] = marks.get(label, pymupdf.Rect(span["bbox"])) | pymupdf.Rect(span["bbox"])
    return [(rect, label) for label, rect in marks.items()]


def build_demo(chrome: str, tmp: Path) -> None:
    doc = pymupdf.open(DEMO_PDF)
    page = doc[0]
    page.get_pixmap(dpi=200).save(tmp / "page.png")
    scale = DEMO_PAGE_WIDTH / page.rect.width
    overlays = []
    for rect, label in hidden_marks(page):
        pad = 6
        left, top = rect.x0 * scale - pad, rect.y0 * scale - pad
        width, height = rect.width * scale + 2 * pad, rect.height * scale + 2 * pad
        above = " above" if rect.y0 > page.rect.height / 2 else ""
        overlays.append(
            f'<div class="mark{above}" style="left:{left:.1f}px;top:{top:.1f}px;width:{width:.1f}px;height:{height:.1f}px">'
            f"<span>{html.escape(label)}</span></div>"
        )
    doc.close()

    result = subprocess.run(
        [sys.executable, str(SCANNER), DEMO_PDF.name], cwd=DEMO_PDF.parent,
        capture_output=True, text=True, encoding="utf-8", check=True,
    )
    template = (SRC / "demo.html").read_text(encoding="utf-8")
    page_html = (
        template.replace("{{PAGE_IMG}}", (tmp / "page.png").as_uri())
        .replace("{{OVERLAYS}}", "\n      ".join(overlays))
        .replace("{{COMMAND}}", f"uv run scan_traps.py {DEMO_PDF.name}")
        .replace("{{OUTPUT}}", colorize(result.stdout))
    )
    demo_html = tmp / "demo.html"
    demo_html.write_text(page_html, encoding="utf-8")
    shoot(chrome, demo_html.as_uri(), ROOT / "assets" / "demo.png", 1280, 760, scale=2)


def main() -> int:
    chrome = find_chrome()
    banner = (SRC / "banner.html").as_uri()
    icon_png = ROOT / ".claude-plugin" / "icon.png"

    shoot(chrome, (SRC / "icon.html").as_uri(), icon_png, 512, 512, transparent=True)
    shoot(chrome, f"{banner}#banner-dark", ROOT / "assets" / "banner-dark.png", 1280, 360, scale=2)
    shoot(chrome, f"{banner}#banner-light", ROOT / "assets" / "banner-light.png", 1280, 360, scale=2)
    shoot(chrome, f"{banner}#social", ROOT / "assets" / "social-preview.png", 1280, 640)
    with tempfile.TemporaryDirectory() as tmp:
        build_demo(chrome, Path(tmp))

    site = ROOT / "site"
    site.mkdir(exist_ok=True)
    shutil.copyfile(ROOT / "assets" / "social-preview.png", site / "og.png")
    shutil.copyfile(SRC / "icon.svg", site / "favicon.svg")
    Image.open(icon_png).resize((180, 180), Image.LANCZOS).save(site / "apple-touch-icon.png", optimize=True)
    print("site/og.png, site/favicon.svg, site/apple-touch-icon.png")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
