"""The apex header without JavaScript, and its row height (2026-11-30).

John, 2026-11-30 (workspace ideas.md item 14, "Yes, do them": the phone-width
fixes and the nav follow-ups).

1. NO-JS SIGN-IN. Every apex page's Account control is a <button> whose menu
   is display:none until static/js/account.js opens it (or replaces the
   control), so with JavaScript off the header offered no way to sign in.
   Each page now carries nhl-dashboard's <noscript> block in its .nav-right
   group: it hides the inert control and shows a Sign in link to /signin
   with next= the page's own route, as the widget's own link returns to the
   page. The 404 has no route to return to, so its next= is /account
   (/signin's own default). /signin only hides the control: a Sign in link
   there would link to itself.
2. ROW HEIGHT. The league block in static/css/tokens.css takes its line
   metrics from the page body. League bodies are 14px / line-height 1.5
   (DESIGN_SYSTEM.md §2) and apex bodies 16px / normal, so the row measured
   37px here and 39.5px on a league page (headless Chromium, signed out). An
   apex-only .site-nav rule gives the row the league context and floors its
   content at the league row's tallest item, the 15px .active league link at
   line-height 1.5. The measurement is in the session log; this pins the
   rule.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent.parent / "static"
TOKENS = (STATIC / "css" / "tokens.css").read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def _network_tripwire(monkeypatch):
    """Fail closed for the whole module (2026-12-01): any real socket call
    raises, and the test fails even if something swallows the raise."""
    import socket

    trips = []

    def trip(*args, **kwargs):
        trips.append(args[1:2])
        raise AssertionError("network tripwire")

    for name in ("create_connection", "getaddrinfo"):
        monkeypatch.setattr(socket, name, trip)
    for name in ("connect", "connect_ex"):
        monkeypatch.setattr(socket.socket, name, trip)
    yield
    assert not trips, f"network tripwire fired: {trips}"

# Every apex page that carries the header -> the next= of its no-JS Sign in
# link (None: no Sign in link, the page IS the sign-in page).
HEADER_PAGES = {
    "index.html": "%2F",
    "pricing.html": "%2Fpricing",
    "help/index.html": "%2Fhelp",
    "terms/index.html": "%2Fterms",
    "privacy/index.html": "%2Fprivacy",
    "account.html": "%2Faccount",
    "404.html": "%2Faccount",
    "signin.html": None,
}


def _read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def _nav_right(html: str) -> str:
    """The L1 row's right-hand group, comments removed (they name <noscript>)."""
    m = re.search(r'<nav class="site-nav">(.*?)</nav>', html, re.S)
    assert m, "no L1 .site-nav row"
    nav = re.sub(r"<!--.*?-->", "", m.group(1), flags=re.S)
    return nav[nav.index('<div class="nav-right">'):]


def test_every_page_with_the_header_is_listed():
    """A new apex page with the header must say where its Sign in returns."""
    found = {p.relative_to(STATIC).as_posix() for p in STATIC.rglob("*.html")
             if 'class="site-nav"' in p.read_text(encoding="utf-8")}
    assert found == set(HEADER_PAGES)


@pytest.mark.parametrize("name", sorted(HEADER_PAGES))
def test_without_javascript_the_header_offers_a_sign_in(name):
    right = _nav_right(_read(name))
    blocks = re.findall(r"<noscript>(.*?)</noscript>", right, re.S)
    assert len(blocks) == 1, f"{name}: no <noscript> in the header's .nav-right group"
    assert right.index('<div class="account-stub"') < right.index("<noscript>")
    block = blocks[0]
    # The inert Account button goes ...
    assert re.search(r"<style>\s*\.account-stub\s*\{\s*display:\s*none;?\s*\}\s*</style>", block), name
    # ... and a plain link takes its place, back to this page.
    links = re.findall(r"<a\s[^>]*>[^<]*</a>", block)
    want = HEADER_PAGES[name]
    if want is None:
        assert "/signin" not in block, "the sign-in page must not link to itself"
        assert not links, links
    else:
        assert links == [f'<a class="nav-right-link" href="/signin?next={want}">Sign in</a>'], links


def _declarations(css: str, selector: str) -> dict[str, str]:
    """Merged declarations of the top-level rules (outside @media) whose
    selector is exactly ``selector``, later rules winning, as in the cascade."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    css = re.sub(r"@media[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", "", css)
    out: dict[str, str] = {}
    for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        if sel.strip() == selector:
            out.update(re.findall(r"([\w-]+)\s*:\s*([^;]+?)\s*;", body))
    return out


def test_the_apex_row_takes_the_league_line_metrics():
    nav = _declarations(TOKENS, ".site-nav")
    assert nav.get("font-size") == "14px", nav
    assert nav.get("line-height") == "1.5", nav
    # The floor is the content height of a league row: its tallest item, the
    # .active league link, at the row's line-height.
    active = _declarations(TOKENS, ".site-nav-link.active")
    assert nav.get("box-sizing") == "content-box", nav
    assert nav.get("min-height") == f"calc({active['font-size']} * {nav['line-height']})", nav


def test_every_header_page_loads_the_same_tokens_css():
    """A bump that misses one page serves that page a stale header."""
    versions = {name: re.findall(r'"/static/css/tokens\.css\?v=(\d+)"', _read(name))
                for name in HEADER_PAGES}
    assert all(len(v) == 1 for v in versions.values()), versions
    assert len({v[0] for v in versions.values()}) == 1, versions
