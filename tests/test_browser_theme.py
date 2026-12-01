"""The browser's colour scheme on every apex page (2026-12-01).

John, 2026-12-01 ("the tiny color-scheme: dark tweak"). The workspace design
doc (DESIGN_SYSTEM.md, 12-01) made `color-scheme: dark` the first line of the
§1 :root block, so native controls and scrollbars render dark, and added a §3
rule: every served page carries exactly one
<meta name="theme-color" content="#0b0f16"> directly after its viewport meta,
with the §1 --bg as its content. static/css/tokens.css took the block from the
workspace's sync-tokens.sh (never hand-edited), and the workspace's
token-drift-check.sh checks both across the fleet. This pins them in the
repo's own suite too, so the apex cannot lose either between workspace runs.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent.parent / "static"
TOKENS = (STATIC / "css" / "tokens.css").read_text(encoding="utf-8")
PAGES = sorted(p.relative_to(STATIC).as_posix() for p in STATIC.rglob("*.html"))
VIEWPORT = '<meta name="viewport" content="width=device-width, initial-scale=1.0">'


def _root_block() -> str:
    m = re.search(r"^:root \{\n(.*?)^\}", TOKENS, re.S | re.M)
    assert m, "no column-0 :root block in tokens.css"
    return m.group(1)


def test_the_token_block_opens_with_a_dark_colour_scheme():
    decls = re.findall(r"^\s+([\w-]+):\s+([^;]+);", _root_block(), re.M)
    assert decls[0] == ("color-scheme", "dark"), decls[:2]


@pytest.mark.parametrize("name", PAGES)
def test_every_page_has_one_theme_color_right_after_its_viewport(name):
    html = (STATIC / name).read_text(encoding="utf-8")
    bg = re.search(r"--bg:\s+(#[0-9a-f]{6});", _root_block()).group(1)
    assert html.count('name="theme-color"') == 1, name
    lines = html.splitlines()
    at = [n for n, line in enumerate(lines) if line.strip() == VIEWPORT]
    assert len(at) == 1, name
    assert lines[at[0] + 1].strip() == f'<meta name="theme-color" content="{bg}">', (
        name, lines[at[0] + 1])
    assert html.index('name="theme-color"') < html.index("</head>"), name
