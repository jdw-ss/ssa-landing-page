"""HEAD on the apex page routes (2026-12-01).

John, 2026-12-01 ("Go ahead and do all of those"). FastAPI's @app.get
registers GET alone, so every page answered HEAD with 405: locally, and live
(HEAD /, /pricing and /signin on sportsbookscienceanalytics.com -> 405 while
GET -> 200, measured 2026-12-01). An uptime monitor or link checker that
sends HEAD saw the storefront as broken. api/app.py::_HeadAsGet now serves a
HEAD outside the API families as the GET with the body dropped.

Pinned here, for every GET route outside /api, /partner and /__ (plus the
middleware 301s, the 404 page and the /static mount): HEAD's status and
headers equal GET's, in order, and HEAD sends no body. The API families keep
their own methods: HEAD there is still 405 and runs no handler.

Requests go straight into the ASGI app (`_asgi`), because TestClient drops a
HEAD response's body itself (starlette/testclient.py), so through it an app
that sent the body would still pass.
"""
from __future__ import annotations

import asyncio
import sys
from urllib.parse import unquote

import pytest


@pytest.fixture(autouse=True)
def _network_tripwire(monkeypatch):
    """Fail closed for the whole module: any real socket call raises, and the
    test fails even if something swallows the raise. The Firebase proxy's
    upstream fetch is stubbed too, so a HEAD that reached it is recorded."""
    import socket

    import requests

    trips = []

    def trip(*args, **kwargs):
        trips.append(args[1:2] or args[:1])
        raise AssertionError("network tripwire")

    for name in ("create_connection", "getaddrinfo"):
        monkeypatch.setattr(socket, name, trip)
    for name in ("connect", "connect_ex"):
        monkeypatch.setattr(socket.socket, name, trip)
    monkeypatch.setattr(requests, "get", trip)
    yield
    assert not trips, f"network tripwire fired: {trips}"


@pytest.fixture()
def app(monkeypatch):
    monkeypatch.setenv("DISABLE_AUTH", "")
    for name in list(sys.modules):
        if name == "api" or name.startswith("api."):
            del sys.modules[name]
    from api.app import app as asgi_app

    return asgi_app


def _asgi(app, method: str, target: str, host: str = "testserver"):
    """Send one request into the ASGI app, unnormalised, the way uvicorn hands
    it over. Returns (status, headers as an ordered list, body bytes)."""
    path, _, query = target.partition("?")
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
             "method": method, "scheme": "http", "path": unquote(path),
             "raw_path": path.encode("ascii"), "query_string": query.encode("ascii"),
             "root_path": "", "headers": [(b"host", host.encode("ascii"))],
             "client": ("127.0.0.1", 50000), "server": ("testserver", 80)}
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], list(start["headers"]), body


# Every GET route outside the API families -> the requests that exercise it.
# test_every_page_route_is_listed fails when a route is added without an entry.
PAGE_ROUTES = {
    "/": ["/", "/?utm_source=newsletter"],
    "/help": ["/help"],
    "/pricing": ["/pricing", "/pricing?sport=nfl"],
    "/terms": ["/terms"],
    "/privacy": ["/privacy"],
    "/signin": ["/signin", "/signin?next=%2Fpricing"],
    "/account": ["/account"],
    "/help/": ["/help/"],
    "/pricing/": ["/pricing/"],
    "/terms/": ["/terms/"],
    "/privacy/": ["/privacy/"],
    "/signin/": ["/signin/"],
    "/account/": ["/account/"],
    "/og-default.png": ["/og-default.png"],
    "/favicon.ico": ["/favicon.ico"],
    "/robots.txt": ["/robots.txt"],
    "/sitemap.xml": ["/sitemap.xml"],
    "/sitemap-portfolio.xml": ["/sitemap-portfolio.xml"],
    # The catch-all: a file by path, the 404 page, a traversal attempt.
    "/{full_path:path}": ["/js/auth.js", "/css/tokens.css", "/no-such-page",
                          "/nfl", "/%2e%2e/api/app.py"],
}

# Answered before routing: the raw-filename 301s, 404.html by path, and the
# /static mount (StaticFiles already took HEAD; it must stay equal too).
MIDDLEWARE_AND_MOUNT = ["/pricing.html", "/help/index.html", "/static/signin.html",
                        "/signin.html?next=%2Fpricing", "/404.html",
                        "/static/css/tokens.css", "/static/js/account.js",
                        "/static/no-such.css"]

API_FAMILIES = ("/api", "/partner", "/__")


def _in_api_family(path: str) -> bool:
    return any(path == p or path.startswith(p + "/") for p in API_FAMILIES)


def _routes(app):
    return [r for r in app.routes if getattr(r, "methods", None)]


def test_every_page_route_is_listed(app):
    """A new GET page route needs its requests here, or it goes untested."""
    page_gets = {r.path for r in _routes(app)
                 if "GET" in r.methods and not _in_api_family(r.path)}
    assert page_gets == set(PAGE_ROUTES)


def test_the_app_keeps_the_same_api_families(app):
    import api.app as app_mod

    assert app_mod._OWN_METHOD_PREFIXES == API_FAMILIES


@pytest.mark.parametrize("target", [t for ts in PAGE_ROUTES.values() for t in ts]
                         + MIDDLEWARE_AND_MOUNT)
def test_head_matches_get_without_a_body(app, target):
    g_status, g_headers, g_body = _asgi(app, "GET", target)
    h_status, h_headers, h_body = _asgi(app, "HEAD", target)
    assert h_status == g_status, (target, h_status, g_status)
    assert h_status != 405
    assert h_headers == g_headers, target
    assert h_body == b"", (target, len(h_body))
    if g_status == 200:
        assert g_body, target  # the GET really carries one


@pytest.mark.parametrize("target", ["/", "/pricing", "/help/", "/api/health"])
def test_head_on_www_is_the_same_301(app, target):
    host = "www.sportsbookscienceanalytics.com"
    g = _asgi(app, "GET", target, host=host)
    h = _asgi(app, "HEAD", target, host=host)
    assert g[0] == h[0] == 301
    assert h[1] == g[1] and h[2] == b""


def test_api_families_keep_their_own_methods(app):
    """HEAD on every API, partner and Firebase-proxy route is still 405, with
    the Allow header of the first route at that path (/api/session: POST),
    as before. No handler runs: the proxy's upstream fetch is the tripwire's
    requests.get stub."""
    first = {}
    for r in _routes(app):
        if _in_api_family(r.path):
            first.setdefault(r.path, r.methods)
    assert {"/api/health", "/api/billing/webhook", "/partner/inplaylabs/sweep",
            "/__/auth/{path:path}"} <= set(first)
    for path, methods in first.items():
        target = path.replace("{path:path}", "handler")
        status, headers, _ = _asgi(app, "HEAD", target)
        assert status == 405, (target, status)
        allow = dict((k.decode(), v.decode()) for k, v in headers)["allow"]
        assert set(allow.split(", ")) == methods, (target, allow)
