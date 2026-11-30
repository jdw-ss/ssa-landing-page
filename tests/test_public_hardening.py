"""Public hardening matrix for the apex hub (2026-08-07).

Unlike the league services there is no internal/public host split here — the
whole apex is a single public audience, which is exactly why the surface has to
hold on its own. The contract under test (api/app.py::serve_rest + the session
routes):

  - The catch-all joins caller-supplied path segments onto STATIC_DIR. uvicorn
    percent-decodes the ASGI path, so a crafted `%2e%2e` survives every upstream
    proxy. Without containment an anonymous visitor reads this app's source —
    billing, entitlements, the Stripe-key-bearing app module.
  - Unmatched `/api/...` is a hard 404, never the 200-HTML league directory.
  - The OpenAPI schema enumerates the billing + session routes; it must be off.
  - `GET /api/session/exchange` returns a Firebase custom token — a credential.
    This is the CUSTOMER exchange path, so a shared cache storing it would sign
    one customer in as another.

Conventions follow the league suites (tests/test_public_paywall.py in
cfl-elo-dashboard): env via monkeypatch, purge api.* so module-level state
rebinds.
"""

from __future__ import annotations

import sys

import pytest
from fastapi.testclient import TestClient

# Substrings that appear in this repo's Python source and never in the HTML
# pages the catch-all is allowed to serve.
SOURCE_MARKERS = ("import ", "app = FastAPI", "STRIPE_SECRET", "def ")


def _purge_api_modules() -> None:
    for name in list(sys.modules):
        if name == "api" or name.startswith("api."):
            del sys.modules[name]


@pytest.fixture()
def client(monkeypatch):
    """Real-auth-shaped client: DISABLE_AUTH off (set to an empty value rather
    than deleted — api/app.py calls load_dotenv() at import, and a stray .env
    would otherwise reinstate it) so the session routes take their production
    code path."""
    monkeypatch.setenv("DISABLE_AUTH", "")
    _purge_api_modules()
    from api.app import app

    return TestClient(app)


def _stub_firebase(monkeypatch):
    """Let the exchange reach its success path without a real Firebase app.
    api/app.py binds these names at import, so patch them on the app module."""
    import api.app as app_mod
    from firebase_admin import auth as fb_auth

    monkeypatch.setattr(app_mod, "_is_auth_disabled", lambda: False)
    monkeypatch.setattr(app_mod, "_init_firebase_admin", lambda: None)
    monkeypatch.setattr(fb_auth, "verify_session_cookie",
                        lambda session, check_revoked=False: {"uid": "u-1"})
    monkeypatch.setattr(fb_auth, "create_custom_token", lambda uid: b"tok-1")


# ── Catch-all containment ────────────────────────────────────────────────────

@pytest.mark.parametrize("path", [
    "/%2e%2e/api/app.py",
    "/..%2fapi%2fapp.py",
    "/%2e%2e/api/billing.py",
    "/%2e%2e/api/entitlements.py",
    "/../api/auth.py",
    "/%2e%2e/.env",
    "/%2e%2e/%2e%2e/%2e%2e/etc/passwd",
])
def test_catch_all_refuses_path_traversal(client, path):
    """Traversal attempts must never return file content — they fall through to
    the league directory (200 HTML) or 404, never source or secrets."""
    r = client.get(path)
    body = r.text
    for marker in SOURCE_MARKERS:
        assert marker not in body, f"{path} leaked source (found {marker!r})"
    assert "root:x:0:0" not in body
    assert "sk_live" not in body and "sk_test" not in body


def test_real_static_files_still_pass_through(client):
    """The containment check must not break normal asset serving."""
    assert client.get("/js/auth.js").status_code == 200


# ── API namespace never soft-404s ────────────────────────────────────────────

@pytest.mark.parametrize("path", ["/api/no-such-route", "/api/billing/nope", "/api"])
def test_unmatched_api_path_404s(client, path):
    """A 200-with-HTML soft-404 makes a deleted route look alive, breaks client
    `res.json()`, and lets crawlers index junk API URLs."""
    r = client.get(path)
    assert r.status_code == 404
    assert "application/json" in r.headers.get("content-type", "")
    assert "text/html" not in r.headers.get("content-type", "")


# ── Schema disclosure ────────────────────────────────────────────────────────

def test_openapi_schema_not_exposed(client):
    """The schema enumerates the billing + session routes. Must be off."""
    r = client.get("/openapi.json")
    assert '"openapi"' not in r.text
    assert '"/api/billing/webhook"' not in r.text


# ── Session exchange is a credential ─────────────────────────────────────────

def test_session_exchange_is_not_cacheable(client, monkeypatch):
    """The minted custom token must never be stored by a shared cache."""
    _stub_firebase(monkeypatch)
    client.cookies.set("__session", "cookie-value")
    r = client.get("/api/session/exchange")
    assert r.status_code == 200
    assert r.json()["customToken"] == "tok-1"
    assert "no-store" in r.headers["cache-control"]
    assert "Cookie" in r.headers.get("vary", "")


def test_session_exchange_anonymous_401(client, monkeypatch):
    _stub_firebase(monkeypatch)
    client.cookies.clear()
    assert client.get("/api/session/exchange").status_code == 401


# ── Indexability: the launch gate opened 2026-08-16 ──────────────────────────
#
# Until 2026-08-16 the apex served `robots.txt: Disallow: /` plus a `noindex`
# meta on every page — the deliberate pre-launch gate. Every LEAGUE subdomain
# had been `Allow: /` with a sitemap since the SEO pass, so the apex was the one
# host search engines could not see: the homepage, /pricing and the legal pages,
# i.e. the whole commercial front door, with Stripe live since 2026-08-08.
#
# Both directions now matter and both are one careless edit away:
#   - de-indexing the storefront again silently costs every organic signup;
#   - indexing /signin or /account puts a login page and a private customer
#     area into search results.
# So this pins the exact indexable set rather than "robots.txt is not Disallow".

# The apex URLs the sitemap declares -> the local file that must be indexable.
INDEXABLE_PAGES = {
    "/": "index.html",
    "/pricing": "pricing.html",
    "/help": "help/index.html",
    "/terms": "terms/index.html",
    "/privacy": "privacy/index.html",
}

# Private surfaces. `404.html` is here for the ordinary SEO reason (an indexed
# error page is a junk result), the other two because they are a credential
# entry point and a customer's own account view.
NEVER_INDEXABLE = ("signin.html", "account.html", "404.html")


def _static(name: str) -> str:
    from api.app import STATIC_DIR
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def test_robots_allows_crawling_and_points_at_the_sitemap(client):
    body = client.get("/robots.txt").text
    assert "Allow: /" in body, "the apex is back to Disallow — the storefront is de-indexed"
    assert "Disallow: /\n" not in body, "a blanket Disallow: / is back"
    assert "Sitemap: https://sportsbookscienceanalytics.com/sitemap.xml" in body


def test_robots_disallows_the_private_surfaces(client):
    """A `noindex` meta alone is NOT enough for these two, and the pair is not
    redundant: a Disallow'd URL can still be indexed title-only from an inbound
    link, precisely because the crawler never fetches it and so never sees the
    meta. Belt AND braces is the correct configuration here."""
    body = client.get("/robots.txt").text
    for path in ("/signin", "/account"):
        assert f"Disallow: {path}" in body, f"{path} is crawlable"


@pytest.mark.parametrize("path,filename", sorted(INDEXABLE_PAGES.items()))
def test_every_sitemap_url_is_actually_indexable(client, path, filename):
    """A page in the sitemap that carries `noindex` is worse than one that is
    absent from both: it actively tells the crawler to drop a URL we submitted."""
    html = _static(filename)
    assert "noindex" not in html.lower(), (
        f"{filename} is in the sitemap but carries a noindex meta")
    assert 'content="index, follow"' in html, (
        f"{filename} does not declare index, follow")


@pytest.mark.parametrize("filename", NEVER_INDEXABLE)
def test_the_private_pages_keep_their_noindex(client, filename):
    assert "noindex" in _static(filename).lower(), (
        f"{filename} lost its noindex meta")


def test_the_sitemap_and_the_indexable_set_agree(client):
    """The two drift independently — a new apex page can land in _PORTFOLIO_URLS
    without a meta, or get a meta without ever being submitted. Either half
    alone is a silent SEO bug, so they are asserted against each other."""
    from api.app import _PORTFOLIO_URLS, _LEAGUE_PATH_PREFIXES
    apex = {u.replace("https://sportsbookscienceanalytics.com", "") or "/"
            for u in _PORTFOLIO_URLS
            if u.startswith("https://sportsbookscienceanalytics.com")}
    # Since the 2026-08-26 apex-path cutover the league surfaces share this
    # host but serve their own shells (and index metas) from their own repos
    # — the hub-side meta guard applies only to hub pages.
    apex = {path for path in apex
            if path.lstrip("/").split("/")[0] not in _LEAGUE_PATH_PREFIXES}
    assert apex == set(INDEXABLE_PAGES), (
        f"the apex sitemap URLs and the indexable set disagree: "
        f"sitemap-only={apex - set(INDEXABLE_PAGES)}, "
        f"meta-only={set(INDEXABLE_PAGES) - apex}")


# ── Security response headers ────────────────────────────────────────────────

def test_security_headers_on_a_real_page(client):
    """The QA sweep 2026-08-26 found none of these anywhere on the platform.
    HSTS is the load-bearing one: the `__session` cookie is minted on the
    PARENT domain, so a downgrade on any host in the family exposes it — which
    is why includeSubDomains is pinned here, not just max-age."""
    r = client.get("/")
    assert r.status_code == 200
    assert r.headers["strict-transport-security"] == (
        "max-age=31536000; includeSubDomains")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["referrer-policy"] == "strict-origin-when-cross-origin"


def test_og_default_card_exists_and_is_a_png(client):
    """Every shell in all ten repos hardcodes this absolute URL for og:image,
    twitter:image and the schema.org Organization logo. It 404'd from the SEO
    pass until 2026-08-26, so every social share preview was broken — a
    failure invisible from inside the app. Pin the asset, not just the route."""
    r = client.get("/og-default.png")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"
    assert r.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(r.content) > 10_000


def test_firebase_handshake_paths_keep_sameorigin():
    """The SPA frames the self-proxied `/__/auth/iframe` first-party to carry
    popup sign-in events. DENY blocks SAME-ORIGIN framing too, so a blanket
    DENY here breaks sign-in with the exact signature of the 2026-07-31 mint
    incident: popup completes, page stays signed out. Pin both branches."""
    import api.app as app_mod
    assert app_mod._SPA_FRAMED_PREFIX == "/__/"

    def policy(path, root=""):
        p = path[len(root):] if root and path.startswith(root) else path
        return "SAMEORIGIN" if p.startswith(app_mod._SPA_FRAMED_PREFIX) else "DENY"

    assert policy("/__/auth/iframe") == "SAMEORIGIN"
    assert policy("/__/firebase/init.json") == "SAMEORIGIN"
    assert policy("/") == "DENY"
    assert policy("/api/health") == "DENY"


# ── Asset paths must survive the apex prefix (2026-08-27) ───────────────────

def test_no_root_absolute_asset_paths_in_js():
    """`<base href="/<league>/">` rewrites RELATIVE urls only — a root-absolute
    "/static/..." ignores it entirely and resolves against the apex origin,
    where it hits the front door's DEFAULT backend (this service) and 404s.

    A root-absolute path is only acceptable when explicitly joined to
    `window.__ROOT__`; a BARE one is the bug.

    That is exactly how every ncaaf team logo broke on the apex surface while
    the internal host stayed fine: logos.js is a GENERATED data file, so it was
    missed by the shell/public.js relativisation pass and by the greps that
    only looked at shells. Guard the whole js tree, not one file.

    This repo is the apex hub itself and is always served at the root, so the
    breakage does not show up HERE — which is precisely why it needs a guard:
    `static/js/account.js` is vendored byte-identically into all nine surfaces,
    so a bare root-absolute path written against this repo's unprefixed reality
    ships to eight prefixed ones and loads the hub's copy of the asset instead
    of the league's own."""
    import re
    from pathlib import Path
    js_dir = Path(__file__).resolve().parent.parent / "static" / "js"
    offenders = []
    for f in js_dir.rglob("*.js"):
        for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("//") or stripped.startswith("*"):
                continue  # prose, including this rule's own explanation
            if "__ROOT__" in line:
                continue  # explicitly prefix-joined — the correct form
            if re.search(r"""["']/static/""", line):
                offenders.append(f"{f.name}:{i}: {stripped[:90]}")
    assert not offenders, (
        "root-absolute /static/ paths break under the apex prefix:\n  "
        + "\n  ".join(offenders))


# ── Page shells answer only at their routes (2026-11-30) ─────────────────────
# The catch-all and the /static mount serve files by path, so every shell also
# answered 200 at its raw filename: /pricing.html, /help/index.html,
# /static/signin.html ... duplicates of the canonical routes, and the
# /signin + /account copies skipped their no-store policy (the /static form
# took the 5-minute public asset cache instead). Raw forms now 301 to the
# route; 404.html, which has no route, is a real 404 by path.

from pathlib import Path  # noqa: E402

_STATIC = Path(__file__).resolve().parent.parent / "static"
_HTML_FILES = sorted(p.relative_to(_STATIC).as_posix() for p in _STATIC.rglob("*.html"))


def test_every_html_file_has_a_route_or_is_declared_routeless(client):
    """A new apex page needs its route AND an entry in _RAW_HTML_CANONICAL, or
    its raw filename is one more 200 duplicate of the page. A file that must
    be served by path (a Search Console verification file, say) needs an
    explicit exception here and in the middleware."""
    from api.app import _RAW_HTML_CANONICAL, _RAW_HTML_NO_ROUTE
    assert set(_HTML_FILES) == set(_RAW_HTML_CANONICAL) | _RAW_HTML_NO_ROUTE


@pytest.mark.parametrize("prefix", ["/", "/static/"])
@pytest.mark.parametrize("rel", _HTML_FILES)
def test_no_page_shell_answers_200_at_its_filename(client, rel, prefix):
    from api.app import _RAW_HTML_CANONICAL
    r = client.get(prefix + rel, follow_redirects=False)
    if rel in _RAW_HTML_CANONICAL:
        assert r.status_code == 301, (prefix + rel, r.status_code)
        assert r.headers["location"] == _RAW_HTML_CANONICAL[rel]
    else:
        assert r.status_code == 404, (prefix + rel, r.status_code)
        assert r.headers.get("cache-control") == "no-cache"
    r = client.head(prefix + rel, follow_redirects=False)
    assert r.status_code in (301, 404), ("HEAD " + prefix + rel, r.status_code)


def test_every_redirect_target_serves_that_shell(client):
    """The map can't point a raw form at the wrong page: each route serves
    exactly the file it is keyed by."""
    from api.app import _RAW_HTML_CANONICAL
    for rel, route in _RAW_HTML_CANONICAL.items():
        r = client.get(route, follow_redirects=False)
        assert r.status_code == 200, route
        assert r.text == (_STATIC / rel).read_text(encoding="utf-8"), (rel, route)


def _asgi_get(app, target: str) -> tuple[int, dict]:
    """GET `target` straight into the ASGI app, unnormalised, the way uvicorn
    hands a request over (scope `path` is the percent-decoded target, nothing
    else is done to it). httpx, under TestClient, removes `./` and `../`
    segments before it sends, so those spellings cannot reach the middleware
    through it. Returns (status, lower-cased response headers)."""
    import asyncio
    from urllib.parse import unquote

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
             "method": "GET", "scheme": "http", "path": unquote(target),
             "raw_path": target.encode("ascii"), "query_string": b"", "root_path": "",
             "headers": [(b"host", b"testserver")], "client": ("127.0.0.1", 50000),
             "server": ("testserver", 80)}
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    return start["status"], {k.decode("latin-1"): v.decode("latin-1") for k, v in start["headers"]}


@pytest.mark.parametrize("path, raw", [
    ("/static//signin.html", False),
    ("/static/./signin.html", True),
    ("/static/signin.html/", False),
    ("/static/js/../signin.html", True),
    ("/static/css/..%2fsignin.html", False),
    ("/js/..%2fsignin.html", False),
    ("/signin.html/", False),
])
def test_raw_shell_guard_holds_under_every_spelling(client, path, raw):
    """StaticFiles normpaths its child path and the catch-all resolves it, so
    `//`, `./`, `../`, a decoded `%2f` and a trailing slash all reach the
    file; a guard keyed on the exact spelling lets each through
    (nba-dashboard's static-shell guard, review 3). httpx (under TestClient)
    removes `./` and `../` segments before it sends, so through it those two
    arrive as /static/signin.html and pass with no normpath at all (measured
    2026-11-30); they go to the ASGI app raw instead (`_asgi_get`), and then
    each of the seven fails without the guard's posixpath.normpath."""
    if raw:
        status, headers = _asgi_get(client.app, path)
    else:
        r = client.get(path, follow_redirects=False)
        status, headers = r.status_code, r.headers
    assert status == 301, (path, status)
    assert headers["location"] == "/signin"


def test_raw_shell_redirect_keeps_the_query(client):
    r = client.get("/signin.html?next=%2Fpricing", follow_redirects=False)
    assert r.status_code == 301
    assert r.headers["location"] == "/signin?next=%2Fpricing"
    r = client.get("/static/account.html?checkout=success&sku=sport_cfl",
                   follow_redirects=False)
    assert r.status_code == 301
    assert r.headers["location"] == "/account?checkout=success&sku=sport_cfl"


@pytest.mark.parametrize("path", [
    "/static/css/tokens.css", "/static/js/account.js", "/static//js/auth.js",
    "/js/auth.js", "/robots.txt", "/og-default.png", "/favicon.ico",
])
def test_assets_still_serve_by_path(client, path):
    assert client.get(path, follow_redirects=False).status_code == 200, path
