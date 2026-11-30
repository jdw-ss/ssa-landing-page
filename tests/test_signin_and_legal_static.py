"""Static-copy pins for two 2026-09-02 audit-tail items, fixed 2026-11-30.

- /signin without JavaScript was a dead end: the card's only visible state
  was "Checking your session…", forever, because the session check and the
  Google popup are both script. A <noscript> in <head> hides that line and
  one inside the card says sign-in needs JavaScript.
- /terms and /privacy described the Service as living on league SUBDOMAINS
  (nfl., ncaaf., …), the pre-2026-08-26 architecture. The league sites are
  apex paths now and those hosts are permanent 301s, so the scope sentences
  name the apex paths first; "league subdomains" stays as coverage
  (internal hosts, the legacy 301 hosts), so the scope neither narrows nor
  widens.
"""

from __future__ import annotations

import re
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "static"


def _read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def _noscripts(html: str) -> list[str]:
    return re.findall(r"<noscript>(.*?)</noscript>", html, flags=re.S | re.I)


def test_signin_hides_the_session_check_without_javascript():
    head = _read("signin.html").split("</head>", 1)[0]
    assert any(re.search(r"#state-loading\s*\{\s*display:\s*none", block)
               for block in _noscripts(head)), (
        "signin.html <head> lost the <noscript> rule hiding #state-loading: a "
        "no-JS visitor reads 'Checking your session…' forever")


def test_signin_says_why_without_javascript():
    card = _read("signin.html").split('id="signin-card"', 1)[1]
    text = " ".join(_noscripts(card))
    assert "needs JavaScript" in text, (
        "the sign-in card has no <noscript> explaining that sign-in needs JavaScript")
    # Somewhere to go that works without script, so it is not a dead end.
    assert 'href="/pricing"' in text and 'href="/help"' in text


def test_terms_scope_names_the_apex_league_paths():
    html = _read("terms/index.html")
    assert "nfl., ncaaf., cfl." not in html, "the pre-cutover subdomain list is back"
    assert "including its league sites (such as sportsbookscienceanalytics.com/nfl," in html
    assert "and its league subdomains, and all content" in html


def test_privacy_scope_names_the_apex_league_paths():
    html = _read("privacy/index.html")
    assert "including its league sites (such as sportsbookscienceanalytics.com/nfl," in html
    assert "works across our league subdomains" not in html
    assert "works across every league site and league subdomain" in html
