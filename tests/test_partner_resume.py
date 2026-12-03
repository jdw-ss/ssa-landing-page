"""The inplayLABS launch's resume hop and the way back (2026-12-03, John:
ADR-0002 decision 10, "Yes, add the hop" + "Apex pages only").

The bug: the launch POST set the partner's parent-domain __session no matter
what the browser already held, so a paying member who launched a tool from
inplayLABS was silently signed out of their own SSA account for the 7-day
window (John's All-Access account, 2026-12-02 20:24Z). The POST cannot see
the member's cookie: it is cross-site, and SameSite=Lax cookies never ride a
cross-site POST. The launch now issues a one-time ticket in a __Host- cookie
and 303s to GET /partner/inplaylabs/resume, a top-level GET that carries
both cookies (Chromium, measured 2026-12-03). There the member's own session
is kept when its entitlements already include the sport or "all";
otherwise the partner session is set exactly as before.

Every branch is driven through the real routes and the real ticket code
(api/partner.py) with an in-memory Firestore (tests/fakes.py), a local
ES256 key standing in for inplayLABS, and Firebase faked at its edges.
tests/conftest.py fails any test that builds a real Firestore client; the
autouse tripwire below fails any real network call.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import shutil
import subprocess
import sys
import time
import uuid
from http.cookies import SimpleCookie
from pathlib import Path

import jwt as pyjwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from tests.fakes import FakeFirestore

REPO = Path(__file__).resolve().parent.parent
SIGNIN = REPO / "static" / "signin.html"
PRICING = REPO / "static" / "pricing.html"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node not installed")

ISSUER = "https://tracker.inplaylabs.io/"
TEST_ISSUER = "https://tracker.inplaylabs.io/test"
JWKS = "https://partner-jwks.example/jwks?lane=prod"
TEST_JWKS = "https://partner-jwks.example/jwks?lane=test"
NFL_DEST = "https://sportsbookscienceanalytics.com/nfl/elomodel/"
TOOL_MAP = {
    "ssa-nfl-model": {"slug": "nfl", "dest": NFL_DEST},
    "ssa-ncaaf-model": {"slug": "ncaaf",
                        "dest": "https://sportsbookscienceanalytics.com/ncaaf/"},
}
SUB = "opaque-member-7c1d"  # the partner's member key: never in logs or uids
RESUME = "/partner/inplaylabs/resume"
TICKET_COOKIE = "__Host-inplaylabs-resume"
PARENT = ".sportsbookscienceanalytics.com"
WEEK = 7 * 24 * 60 * 60

# __session values the fake verify_session_cookie accepts -> their claims.
# Entitlements live in the fake Firestore (seeded by the hub fixture).
MEMBERS = {
    "member-all": {"uid": "custAllAccess01", "email": "all@example.com"},
    "member-nfl": {"uid": "custNflOnly0002", "email": "nfl@example.com"},
    "member-nba": {"uid": "custNbaOnly0003", "email": "nba@example.com"},
    "member-nodoc": {"uid": "custNoPackages4", "email": "none@example.com"},
    # A partner session for ANOTHER inplayLABS member, covering NFL itself.
    "partner-other": {"uid": "ipl_" + "b" * 24},
}
ENTITLEMENTS = {
    "custAllAccess01": ["all"],
    "custNflOnly0002": ["nfl"],
    "custNbaOnly0003": ["nba"],
    "ipl_" + "b" * 24: ["nfl"],
}


@pytest.fixture(autouse=True)
def isolation_guards(monkeypatch):
    """Public on purpose (an `import *` would skip a private fixture): any real
    socket call or a requests call nothing stubbed raises and fails the test,
    even when the code under test swallows the raise."""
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
    monkeypatch.setattr(requests, "post", trip)
    yield
    assert not trips, f"network tripwire fired: {trips}"


@pytest.fixture(scope="module")
def es256_key():
    key = ec.generate_private_key(ec.SECP256R1())
    priv = key.private_bytes(serialization.Encoding.PEM,
                             serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())
    pub = key.public_key().public_bytes(serialization.Encoding.PEM,
                                        serialization.PublicFormat.SubjectPublicKeyInfo)
    return priv, pub


class Hub:
    """The app with its edges faked, plus what those fakes saw."""

    def __init__(self, client, app_mod, partner_mod, store, calls, priv):
        self.client = client
        self.app = app_mod
        self.partner = partner_mod
        self.store = store
        self.calls = calls
        self._priv = priv

    def assertion(self, *, tool="ssa-nfl-model", sub=SUB, issuer=ISSUER, **over):
        now = int(time.time())
        claims = {"iss": issuer, "aud": tool, "sub": sub, "tool_id": tool,
                  "entitlement": f"data_tool:{tool}", "iat": now - 10,
                  "exp": now + 90, "jti": str(uuid.uuid4())}
        claims.update(over)
        return pyjwt.encode(claims, self._priv, algorithm="ES256",
                            headers={"kid": "ipl-test-kid"})

    def launch(self, *, test_lane=False, **claims):
        path = "/partner/inplaylabs/launch-test" if test_lane else "/partner/inplaylabs/launch"
        issuer = TEST_ISSUER if test_lane else ISSUER
        self.client.cookies.clear()
        r = self.client.post(path, data={"assertion": self.assertion(issuer=issuer, **claims)})
        ticket = cookies_of(r).get(TICKET_COOKIE)
        return r, (ticket.value if ticket is not None else None)

    def resume(self, ticket=None, session=None, *, method="GET", host=None):
        jar = {}
        if ticket is not None:
            jar[TICKET_COOKIE] = ticket
        if session is not None:
            jar["__session"] = session
        headers = {}
        if jar:
            headers["cookie"] = "; ".join(f"{k}={v}" for k, v in jar.items())
        if host:
            headers["host"] = host
        self.client.cookies.clear()
        return self.client.request(method, RESUME, headers=headers)

    @property
    def tickets(self) -> dict:
        return self.store.docs("partner_resume")


def cookies_of(resp) -> dict:
    """Set-Cookie headers by cookie name (each parsed on its own)."""
    out = {}
    for header in resp.headers.get_list("set-cookie"):
        jar = SimpleCookie()
        jar.load(header)
        out.update(jar)
    return out


@pytest.fixture()
def hub(monkeypatch, es256_key):
    for name in [m for m in list(sys.modules) if m == "api" or m.startswith("api.")]:
        del sys.modules[name]
    monkeypatch.delenv("DISABLE_AUTH", raising=False)
    monkeypatch.setenv("IPL_JWKS_URL", JWKS)
    monkeypatch.setenv("IPL_ISSUER", ISSUER)
    monkeypatch.setenv("IPL_TEST_JWKS_URL", TEST_JWKS)
    monkeypatch.setenv("IPL_TEST_ISSUER", TEST_ISSUER)
    monkeypatch.setenv("IPL_TOOL_MAP", json.dumps(TOOL_MAP))
    monkeypatch.setenv("FIREBASE_API_KEY", "fake-web-key")

    import api.app as app_mod
    import api.partner as partner_mod

    priv, pub = es256_key

    class _Key:
        key = pub

    class _JWKS:
        def get_signing_key_from_jwt(self, token):
            return _Key()

    monkeypatch.setitem(partner_mod._jwks_clients, JWKS, _JWKS())
    monkeypatch.setitem(partner_mod._jwks_clients, TEST_JWKS, _JWKS())

    store = FakeFirestore()
    for uid, slugs in ENTITLEMENTS.items():
        store.collection("entitlements").document(uid).set({"slugs": slugs, "packages": []})
    monkeypatch.setattr(partner_mod.ent, "_firestore", lambda: store)
    monkeypatch.setattr(partner_mod.firestore, "transactional", lambda f: f)

    calls = {"init": 0, "custom_token": [], "identitytoolkit": 0,
             "session_cookie": [], "verify": []}
    monkeypatch.setattr(app_mod, "_init_firebase_admin",
                        lambda: calls.__setitem__("init", calls["init"] + 1))

    from firebase_admin import auth as fb_auth

    def create_custom_token(uid):
        if calls["init"] == 0:  # the real SDK's ordering dependency
            raise ValueError("The default Firebase app does not exist.")
        calls["custom_token"].append(uid)
        return f"custom-{uid}".encode()

    def create_session_cookie(id_token, expires_in):
        calls["session_cookie"].append((id_token, int(expires_in.total_seconds())))
        return "session-" + id_token.removeprefix("idtoken-")

    def verify_session_cookie(cookie, check_revoked=False):
        calls["verify"].append(cookie)
        if cookie not in MEMBERS:
            raise ValueError("invalid session cookie")
        return dict(MEMBERS[cookie])

    monkeypatch.setattr(fb_auth, "create_custom_token", create_custom_token)
    monkeypatch.setattr(fb_auth, "create_session_cookie", create_session_cookie)
    monkeypatch.setattr(fb_auth, "verify_session_cookie", verify_session_cookie)

    class _IdentityToolkit:
        status_code = 200
        text = ""

        def __init__(self, uid):
            self._uid = uid

        def json(self):
            return {"idToken": f"idtoken-{self._uid}"}

    def identitytoolkit(url, params=None, json=None, timeout=None):
        assert url.startswith("https://identitytoolkit.googleapis.com/"), url
        calls["identitytoolkit"] += 1
        return _IdentityToolkit(json["token"].removeprefix("custom-"))

    monkeypatch.setattr(partner_mod._requests, "post", identitytoolkit)

    from fastapi.testclient import TestClient
    client = TestClient(app_mod.app, follow_redirects=False)
    return Hub(client, app_mod, partner_mod, store, calls, priv)


def partner_uid_for(hub, sub=SUB, prefix="ipl_"):
    return hub.partner.uid_for_sub(sub, prefix=prefix)


def assert_nothing_minted(hub):
    assert hub.calls["custom_token"] == []
    assert hub.calls["identitytoolkit"] == 0
    assert hub.calls["session_cookie"] == []


def assert_ticket_cleared(resp):
    gone = cookies_of(resp)[TICKET_COOKIE]
    # A __Host- cookie is only replaced by a Set-Cookie that meets the prefix
    # rules: Secure, Path=/, no Domain.
    assert gone.value == "" and gone["max-age"] == "0"
    assert gone["secure"] and gone["path"] == "/" and not gone["domain"]


# ── The launch POST: verify, burn, grant, ticket; no session ────────────────

def test_launch_sets_only_a_host_only_ticket_and_redirects_to_resume(hub):
    r, ticket = hub.launch()
    assert r.status_code == 303, r.text
    assert r.headers["location"] == RESUME, "the ticket never rides the URL"
    assert r.headers["cache-control"] == "no-store"
    jar = cookies_of(r)
    assert set(jar) == {TICKET_COOKIE}, "no __session and no ssa_auth at launch"
    c = jar[TICKET_COOKIE]
    assert c["secure"] and c["httponly"] and c["samesite"].lower() == "lax"
    assert c["path"] == "/" and not c["domain"], "__Host-: this host only"
    assert c["max-age"] == "120"
    assert len(ticket) >= 43
    assert_nothing_minted(hub)

    # Burned and granted as before, then one ticket stored by its hash only.
    assert len(hub.store.docs("partner_jti")) == 1
    assert hub.store.docs("entitlements")[partner_uid_for(hub)]["slugs"] == ["nfl"]
    assert list(hub.tickets) == [hashlib.sha256(ticket.encode()).hexdigest()]
    doc = next(iter(hub.tickets.values()))
    assert ticket not in json.dumps(doc, default=str)
    assert doc["uid"] == partner_uid_for(hub) and doc["slug"] == "nfl"
    assert doc["dest"] == NFL_DEST and doc["window_days"] == 7


def test_each_launch_gets_its_own_ticket(hub):
    _, first = hub.launch()
    _, second = hub.launch()
    assert first and second and first != second
    assert len(hub.tickets) == 2


def test_refused_or_replayed_assertion_issues_no_ticket(hub):
    hub.client.cookies.clear()
    r = hub.client.post("/partner/inplaylabs/launch", data={"assertion": "not-a-jwt"})
    assert r.status_code == 403 and TICKET_COOKIE not in cookies_of(r)

    token = hub.assertion()
    assert hub.client.post("/partner/inplaylabs/launch",
                           data={"assertion": token}).status_code == 303
    replay = hub.client.post("/partner/inplaylabs/launch", data={"assertion": token})
    assert replay.status_code == 403, "the jti still burns exactly once"
    assert TICKET_COOKIE not in cookies_of(replay)
    assert len(hub.tickets) == 1


# ── The resume GET: keep the member's own session when it covers the sport ──

@pytest.mark.parametrize("session", ["member-all", "member-nfl"])
def test_member_session_covering_the_sport_is_kept(hub, session):
    """John's case: All-Access ("all") covers every tool; a member who holds
    the launched sport itself is kept too. Nothing partner-side is minted."""
    _, ticket = hub.launch()
    r = hub.resume(ticket, session=session)
    assert r.status_code == 303, r.text
    assert r.headers["location"] == NFL_DEST
    assert r.headers["cache-control"] == "no-store"
    jar = cookies_of(r)
    assert "__session" not in jar, "the member's own __session must stay"
    assert jar["ssa_auth"].value == "1"
    assert_ticket_cleared(r)
    assert_nothing_minted(hub)
    assert hub.tickets == {}, "redeemed, so gone"


@pytest.mark.parametrize("session,why", [
    (None, "no session at all"),
    ("member-nba", "a member whose plan lacks the launched sport"),
    ("member-nodoc", "a member with no packages"),
    ("partner-other", "another inplayLABS member's session, even one covering NFL"),
    ("forged-or-expired", "a cookie that does not verify"),
])
def test_otherwise_the_partner_session_is_set_as_before(hub, session, why):
    _, ticket = hub.launch()
    r = hub.resume(ticket, session=session)
    assert r.status_code == 303, (why, r.text)
    assert r.headers["location"] == NFL_DEST
    uid = partner_uid_for(hub)
    jar = cookies_of(r)
    s = jar["__session"]
    assert s.value == f"session-{uid}", why
    assert s["domain"] == PARENT and s["path"] == "/"
    assert s["secure"] and s["httponly"] and s["samesite"].lower() == "lax"
    assert s["max-age"] == str(WEEK)
    assert hub.calls["custom_token"] == [uid]
    assert hub.calls["session_cookie"] == [(f"idtoken-{uid}", WEEK)]
    a = jar["ssa_auth"]
    assert a.value == "1" and a["domain"] == PARENT and not a["httponly"]
    assert_ticket_cleared(r)


def test_coverage_is_judged_on_the_launched_sport(hub):
    _, ticket = hub.launch(tool="ssa-ncaaf-model")
    r = hub.resume(ticket, session="member-nfl")
    assert r.headers["location"] == TOOL_MAP["ssa-ncaaf-model"]["dest"]
    assert "__session" in cookies_of(r), "an NFL-only member doesn't cover NCAAF"


def test_entitlement_read_failure_sets_the_partner_session(hub, monkeypatch, caplog):
    """Can't confirm coverage -> the launch contract wins: the member arrives
    entitled to the tool they launched."""
    def down(uid):
        raise RuntimeError("firestore unavailable")

    monkeypatch.setattr(hub.app.ent, "get_entitlements", down)
    caplog.set_level(logging.WARNING)
    _, ticket = hub.launch()
    r = hub.resume(ticket, session="member-all")
    assert r.status_code == 303
    assert cookies_of(r)["__session"].value == f"session-{partner_uid_for(hub)}"
    assert "entitlement read failed for member custAllAccess01" in caplog.text


def test_test_lane_ticket_carries_its_own_uid_and_window(hub):
    _, ticket = hub.launch(test_lane=True)
    uid = partner_uid_for(hub, prefix="ipltest_")
    assert next(iter(hub.tickets.values()))["window_days"] == 1
    r = hub.resume(ticket)
    assert r.status_code == 303
    s = cookies_of(r)["__session"]
    assert s.value == f"session-{uid}" and s["max-age"] == str(24 * 60 * 60)
    assert hub.calls["custom_token"] == [uid]


# ── Refusals: missing, unknown, replayed, expired, forged ───────────────────

def _refused(hub, r, status=403):
    assert r.status_code == status, r.text
    assert r.headers["cache-control"] == "no-store"
    assert "__session" not in cookies_of(r)
    assert_ticket_cleared(r)
    assert_nothing_minted(hub)


def test_no_unknown_or_oversized_ticket_is_the_generic_403(hub):
    for ticket in (None, "never-issued", "x" * 500):
        r = hub.resume(ticket, session="member-all")
        _refused(hub, r)
        assert r.json() == {"detail": "Launch could not be verified"}


def test_a_ticket_redeems_once(hub):
    _, ticket = hub.launch()
    assert hub.resume(ticket).status_code == 303
    hub.calls["custom_token"].clear()
    hub.calls["session_cookie"].clear()
    hub.calls["identitytoolkit"] = 0
    _refused(hub, hub.resume(ticket))


def test_an_expired_ticket_is_refused_and_consumed(hub):
    _, ticket = hub.launch()
    doc = next(iter(hub.tickets.values()))
    doc["expire_at"] = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=1)
    _refused(hub, hub.resume(ticket))
    assert hub.tickets == {}


def test_a_ticket_naming_a_customer_uid_never_mints(hub):
    """Only issue_resume_ticket writes these docs and it refuses such a uid,
    so this is a defect or corruption: 500, and no session for the customer."""
    forged = "forged-ticket-value"
    hub.store.collection("partner_resume").document(
        hashlib.sha256(forged.encode()).hexdigest()).set({
            "uid": "custAllAccess01", "tool_id": "ssa-nfl-model", "slug": "nfl",
            "dest": NFL_DEST, "window_days": 7, "jti_hash": "0" * 16,
            "expire_at": dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=1)})
    r = hub.resume(forged)
    _refused(hub, r, status=500)
    assert r.json() == {"detail": "Launch verified but could not be completed"}
    with pytest.raises(ValueError):
        hub.partner.issue_resume_ticket(
            "custAllAccess01", tool_id="ssa-nfl-model", slug="nfl", dest=NFL_DEST,
            window_days=7, jti="j", db=hub.store)


def test_mint_failure_after_a_valid_ticket_is_500(hub, monkeypatch):
    def boom(uid):
        raise RuntimeError("identitytoolkit down")

    monkeypatch.setattr(hub.partner, "mint_id_token", boom)
    _, ticket = hub.launch()
    r = hub.resume(ticket)
    assert r.status_code == 500
    assert r.json() == {"detail": "Launch verified but could not be completed"}
    assert "__session" not in cookies_of(r)
    assert_ticket_cleared(r)


def test_firebase_init_precedes_redemption(hub, monkeypatch):
    """An init failure must not burn the ticket: init runs before the redeem,
    so a retry of the same GET can still complete."""
    _, ticket = hub.launch()

    def broken():
        raise RuntimeError("no default credentials")

    with monkeypatch.context() as m:
        m.setattr(hub.app, "_init_firebase_admin", broken)
        assert hub.resume(ticket).status_code == 500
    assert len(hub.tickets) == 1, "the ticket survived the failed init"
    assert hub.resume(ticket).status_code == 303


def test_head_never_redeems_a_ticket(hub):
    _, ticket = hub.launch()
    r = hub.resume(ticket, method="HEAD")
    assert r.status_code == 405
    assert len(hub.tickets) == 1
    assert hub.resume(ticket).status_code == 303


def test_resume_answers_on_www_instead_of_bouncing_to_the_apex(hub):
    """The ticket cookie is host-only: a www launch must resume on www (the
    www 301 used to catch every GET). Pages on www still 301."""
    _, ticket = hub.launch()
    r = hub.resume(ticket, host="www.sportsbookscienceanalytics.com")
    assert r.status_code == 303 and r.headers["location"] == NFL_DEST
    hub.client.cookies.clear()
    page = hub.client.get("/pricing", headers={"host": "www.sportsbookscienceanalytics.com"})
    assert page.status_code == 301


def test_sweep_prunes_only_lapsed_tickets(hub):
    now = dt.datetime.now(dt.timezone.utc)
    tickets = hub.store.collection("partner_resume")
    tickets.document("stale").set({"uid": "ipl_" + "c" * 24,
                                   "expire_at": now - dt.timedelta(minutes=5)})
    tickets.document("live").set({"uid": "ipl_" + "d" * 24,
                                  "expire_at": now + dt.timedelta(minutes=1)})
    result = hub.partner.sweep(db=hub.store)
    assert result["resume_pruned"] == 1
    assert set(hub.tickets) == {"live"}


def test_logs_carry_no_ticket_sub_token_or_cookie(hub, caplog):
    caplog.set_level(logging.DEBUG)
    token = hub.assertion()
    hub.client.cookies.clear()
    r = hub.client.post("/partner/inplaylabs/launch", data={"assertion": token})
    ticket = cookies_of(r)[TICKET_COOKIE].value
    session = cookies_of(hub.resume(ticket))["__session"].value
    _, kept = hub.launch()
    hub.resume(kept, session="member-all")
    text = caplog.text
    assert "ipl launch ok" in text and "ipl resume: partner session set" in text
    assert "ipl resume: kept member session uid=custAllAccess01" in text
    for secret in (ticket, kept, SUB, token, session, "member-all"):
        assert secret not in text, f"{secret[:12]}… reached the logs"


# ── The way back (Option B, apex pages only) ────────────────────────────────

def _signin_state(user, search=""):
    out = subprocess.run(
        [NODE, str(REPO / "tests" / "js" / "signin_state.js"), str(SIGNIN), search],
        input=json.dumps(user), capture_output=True, text=True, timeout=30, check=True)
    return json.loads(out.stdout)


@needs_node
def test_signin_explains_the_switch_to_a_partner_session_only():
    partner = _signin_state({"uid": "ipl_" + "a" * 24, "email": None})
    assert partner == {"shown": ["state-signedout"], "partner_note_visible": True,
                       "replaced": None}
    test_lane = _signin_state({"uid": "ipltest_" + "a" * 24, "email": None})
    assert test_lane["partner_note_visible"] is True

    for user in (None, {"uid": "custNoEmail00", "email": None}):
        got = _signin_state(user)
        assert got["shown"] == ["state-signedout"] and got["partner_note_visible"] is False
    member = _signin_state({"uid": "custAllAccess01", "email": "all@example.com"})
    assert member["shown"] == ["state-signedin"] and member["partner_note_visible"] is False


def _text(html_fragment: str) -> str:
    import re
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html_fragment)).strip()


def test_signin_note_says_what_the_google_button_does():
    import re
    html = SIGNIN.read_text()
    m = re.search(r'<div class="partner-switch hidden" id="partner-switch" role="note">'
                  r"(.*?)</div>", html, re.S)
    assert m, "the note must start hidden (class) and be a role=note"
    note = _text(m.group(1))
    assert "inplayLABS session" in note
    assert "switches this browser to your own SSA account" in note
    assert "ends the inplayLABS session" in note
    assert "launch your tool from inplayLABS again" in note
    # It sits in the signed-out state, above the Google button.
    signed_out = html.index('id="state-signedout"')
    assert signed_out < html.index('id="partner-switch"') < html.index('id="google-btn"')


def test_signin_partner_pattern_matches_the_partner_uid_module():
    import re

    from api import partner_uid

    assert "const PARTNER_UID = /^ipl(test)?_/;" in SIGNIN.read_text()
    for prefix in partner_uid.PARTNER_UID_PREFIXES:
        assert re.match(r"^ipl(test)?_", prefix + "x"), prefix


def test_pricing_partner_note_links_the_way_back_with_its_cost():
    import re
    m = re.search(r'<div class="partner-note" id="partner-note"[^>]*>(.*?)</div>',
                  PRICING.read_text(), re.S)
    assert m
    assert '<a href="/signin">Sign in with Google</a>' in m.group(1)
    note = _text(m.group(1))
    assert "Have your own SSA account?" in note
    assert "ends the inplayLABS session here until you launch from inplayLABS again" in note
