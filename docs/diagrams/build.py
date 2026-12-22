"""Make the pages of /architecture from the diagrams in this folder.

Usage: python docs/diagrams/build.py <folder of archify>   (https://github.com/tt-a1i/archify)
"""

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PAGES = REPO / "backend/src/wikiwoowoo/templates/architecture"
BACK_LINK = (
    '<a href="/architecture" style="flex:none;color:inherit;font-size:0.875rem;'
    'padding:0.5rem 0;white-space:nowrap">← All diagrams</a>'
)
# The viewer of archify, the same in every page. By how each part starts, after its tag.
VIEWER_PARTS = {
    "fonts.css": '<style id="archify-fonts">',
    "viewer.css": "<style>",
    "messages.json": '<script id="archify-i18n-data" type="application/json">',
    "notices.json": '<script type="application/json" id="archify-software-notices">',
    "viewer.js": "<script>",
}
MIN_VIEWER_PART = 10_000  # shorter blocks belong to the page


def render(archify: Path, source: Path) -> str:
    kind = json.loads(source.read_text(encoding="utf-8"))["diagram_type"]
    with tempfile.TemporaryDirectory() as folder:
        page = Path(folder) / f"{source.stem}.html"
        command = ["node", archify / "bin/archify.mjs", "render", kind, source, page]
        subprocess.run([*command, "--repo-root", REPO], check=True)
        return page.read_text(encoding="utf-8")


def adapt(html: str) -> str:
    """Links follow main, rows are not numbered like steps, the header links to the index."""
    html = re.sub(r"/(blob|tree)/[0-9a-f]{40}", r"/\1/main", html)
    html = re.sub(r">0[1-9] / ", ">", html)
    return html.replace('<div class="pulse-dot"></div>', BACK_LINK)


def take_out_viewer(html: str) -> tuple[str, dict[str, str]]:
    parts: dict[str, str] = {}
    for name, tag in VIEWER_PARTS.items():
        end = "</style>" if tag.startswith("<style") else "</script>"
        blocks = re.findall(re.escape(tag) + "(.*?)" + re.escape(end), html, re.S)
        (parts[name],) = [block for block in blocks if len(block) > MIN_VIEWER_PART]
        html = html.replace(parts[name], f"[[{name}]]")
    return html, parts


def main(archify: Path) -> None:
    viewer: dict[str, str] = {}
    for source in sorted(Path(__file__).parent.glob("*.json")):
        html, parts = take_out_viewer(adapt(render(archify, source)))
        if viewer and parts != viewer:
            raise SystemExit(f"{source.name}: its viewer differs from the other pages")
        viewer = parts
        (PAGES / f"{source.stem}.html").write_text(html, encoding="utf-8", newline="\n")
    for name, text in viewer.items():
        (PAGES / "viewer" / name).write_text(text, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
