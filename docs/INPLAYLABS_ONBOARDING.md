# inplayLABS onboarding — SSA's answers

Fill-in for their "What the partner supplies" checklist, plus what we need
back from them. Send the two sections below; the commercial terms are John's
to negotiate and marked TBD. Architecture on our side: ADR-0002.

## What SSA supplies (their checklist, answered)

- **Display name**: Sportsbook Science Analytics — <Sport> Model
- **Description / icon**: per sport; copy + icon TBD (John).
- **Support contact**: jdwilson@sportsbookscienceanalytics.com (or support@ alias, TBD).
- **Production HTTPS URL**: https://sportsbookscienceanalytics.com
- **Tool IDs** (lowercase, one per sport, launch order TBD by John):
  - `ssa-nfl-model` — NFL ELO model (public surface `sportsbookscienceanalytics.com/nfl/elomodel/`)
  - `ssa-ncaaf-model` — NCAAF ELO model (`sportsbookscienceanalytics.com/ncaaf`)
  - `ssa-cfl-model` — CFL ELO model (`sportsbookscienceanalytics.com/cfl`)
  - `ssa-nba-model` — NBA ELO model (`sportsbookscienceanalytics.com/nba/`).
    **LIVE in `IPL_TOOL_MAP` since 2026-12-01** (`ssa-landing-00047-d6v`),
    after inplayLABS registered it on their test lane; see "NBA
    registration addendum" at the end.

  (Apex-path form since the cutover; the legacy `<league>.SSA` subdomains
  301 to these paths since 2026-08-26. The live `IPL_TOOL_MAP` dests have
  been apex-path form since at least `ssa-landing-00042-xzv` (2026-09-03);
  re-checked read-only on `00045-pnh`, 2026-11-27.)
- **Launch URL** (all tools, one endpoint):
  `POST https://sportsbookscienceanalytics.com/partner/inplaylabs/launch`
  (form field `assertion` carrying the signed JWT)
- **Test launch endpoint**:
  `POST https://sportsbookscienceanalytics.com/partner/inplaylabs/launch-test`
  — separate issuer + JWKS, 1-day access window, isolated test identities.
  Returns 404 until we've configured your test keys.
- **Origins to allowlist**: `https://sportsbookscienceanalytics.com` only
  (production and test lanes share it; the test lane is path-separated).
- **Member data needed**: **stable opaque member ID only** (`sub`). We do
  not want email or display name — omit them per your own contract note.
- **Price / interval / trial / cancellation / revenue split**: TBD — John.
  For reference, SSA direct pricing is $99.99/mo per sport ($299.99 for six
  months prepaid).
- **Test account**: we will provision nothing on our side — your test-lane
  assertions create isolated `ipltest_*` identities automatically.
- **Signing-key contact / incident & revocation contact**: John Wilson,
  jdwilsongame@gmail.com.

## What SSA needs from inplayLABS

1. **JWKS URL** (production and test) and the **exact `iss` value** for
   each. We verify RS256/RS384/RS512/ES256/ES384 only; publish `kid`s and
   rotate freely — we re-fetch on unknown kid.
2. Confirmation of the assertion shape in your contract (aud = tool_id,
   `entitlement` = `data_tool:<tool_id>`, `jti` single-use, exp ≤ 120s).
   We additionally reject any assertion whose iat→exp span exceeds 300s.
3. The **browser POST format**: we accept
   `application/x-www-form-urlencoded` with field `assertion`.
4. Your **revocation story**: we time-box access to 7 days per launch
   (1 day on the test lane) and re-gate at every launch. If you can send a
   signed cancellation webhook we will honor it immediately — otherwise the
   window is the bound, per your "should never outlive paid access
   indefinitely" clause.
5. Stripe metadata on your side (`labs_tool_id`) is invisible to us and
   needs no coordination; billing state stays entirely yours.

## Go-live checklist mapping (their list → our verification)

| Their item | Our status |
|---|---|
| Paid member launches, sees only purchased tool | per-tool slug grant; each tool_id maps to exactly one sport |
| Unpaid/expired/wrong-tool denied | your side pre-launch + our aud/tool_id/entitlement triple-check |
| Token ≤2min, no replay | 300s hard cap + Firestore jti burn (tested) |
| Tampered iss/aud/sub/tool/exp denied | 12-case rejection suite in `tests/test_partner_launch.py` |
| Cancellation behavior | 7-day window + daily sweep; webhook slot open |
| Logout / account switch no reuse | fresh assertion per launch; jti single-use; our cookie scoped per member uid. Since 2026-12-03 (ADR-0002 decision 10, live in `ssa-landing-00049-gsf`) a launch always replaces another member's partner session on that browser, and keeps the browser's own SSA session only when that session already covers the tool |
| No tokens/PII in URLs or logs | form POST body; logs carry hashed jti + hashed uid only (a kept member session also logs that member's opaque Firebase uid, never an email). The resume hop's one-time ticket rides a `__Host-` cookie, never a URL, and Firestore stores only its SHA-256 |
| Test vs prod separation | separate issuer/JWKS/uid-prefix/window; path-separated endpoints |
| Support + outage ownership | John; incident contact above |


---

## Received from inplayLABS (2026-08-26) — configuration of record

- **Prod**: iss `https://tracker.inplaylabs.io/` (trailing slash is part of
  the exact string) · JWKS
  `https://elejteklxhknthfzovhv.supabase.co/functions/v1/partner-jwks?lane=prod`
  · kid `ipl-partner-prod-2026-08` · ES256
- **Test**: iss `https://tracker.inplaylabs.io/test` · JWKS `...?lane=test`
  · kid `ipl-partner-test-2026-08` · ES256
- Assertion: iat = now−10s, exp = now+90s; sub is opaque and per-lane
  (test subjects prefixed, no prod collision). POST form field `assertion`.
- Revocation: entitlement re-checked at every launch on their side; our
  7-day (1-day test) window is the outer bound. Signed cancellation webhook
  offered later, not required for v1.

**Preflight 2026-08-26**: both JWKS lanes fetched via PyJWKClient, kids
resolved, EC P-256 keys parsed, and a forged ES256 token carrying their kid
was rejected with InvalidSignatureError on both lanes — fetch, kid
selection, key parse, and signature enforcement all proven against their
live endpoints before activation.

## Registration block sent back (their "what we need from you")

- Tool IDs (register all three; per-tool go-live at John's pace):
  `ssa-nfl-model`, `ssa-ncaaf-model`, `ssa-cfl-model`
- Production launch URL (all tools):
  `POST https://sportsbookscienceanalytics.com/partner/inplaylabs/launch`
- Non-production launch URL:
  `POST https://sportsbookscienceanalytics.com/partner/inplaylabs/launch-test`
- Test account: none needed on our side — test-lane assertions
  auto-provision isolated `ipltest_*` identities with a 1-day window. Any
  member of your QA team launching from your test lane exercises the full
  path, including a real session on the league site.

---

## NBA registration addendum (2026-11-27) — SENT; switched on 2026-12-01; first test-lane launch 2026-12-02

**Their reply (2026-12-01)**: `ssa-nba-model` registered on their test lane
(aud `ssa-nba-model`, test issuer and key unchanged, posting to
`/launch-test`); the production row is staged, not listed. They asked
whether the test lane compares `tool_id` and `entitlement` or only `aud`,
because their test tile sent `tool_id = ssa-nba-model-dev` and
`entitlement = data_tool:ssa-nba-model-dev`.

**Our answer**: both lanes compare all three, exactly, through the one
`verify_assertion` (`api/partner.py:221-232`); the lane only picks the
JWKS/issuer, the uid prefix and the window. Send production values on the
test lane too: aud = tool_id = `ssa-nba-model`, entitlement =
`data_tool:ssa-nba-model`. Proven 2026-12-01 by driving the real routes
with local keys (no network, no Firestore): their `-dev` tile is a 403
("tool_id/audience mismatch"), a `-dev` entitlement alone is a 403, the
production values 303 to `/nba/` with a 1-day `ipltest_` grant (7-day
`ipl_` on `/launch`), and before the switch-on even the production values
were a 403 (InvalidAudienceError). Refusals happen before the jti burn; the
caller only ever sees the generic "Launch could not be verified".

**Switched on 2026-12-01 19:52:52Z** (John: "Flip it") with the command
below: `ssa-landing-00047-d6v` at 100%, same image as `00046-f6b`, env
names and secret refs unchanged, only `IPL_TOOL_MAP` changed (the three
existing entries identical), both lanes still 422 on an empty POST. The map
is shared by both lanes, so the production lane accepts `ssa-nba-model` from
the same moment; inplayLABS's unlisted production row is the gate there.
Rollback: re-run the command below with the three-tool value, an env-only
revision on top of the live one. (Until 2026-12-02 this said to move traffic
back to `ssa-landing-00046-f6b`. That stopped being a safe rollback at
2026-12-01 23:03Z, when `ssa-landing-00048-v4g` moved the sweep to OIDC, and
every earlier revision back to `00028-qbb` binds the `ipl-sweep-token` secret
deleted 2026-12-02; see the hub `CLAUDE.md` → Deploy.)

**First launch, 2026-12-02 05:25Z, test lane**: `/launch-test` answered 303
on `ssa-landing-00048-v4g`, and the hub logged `ipl grant:
uid=ipltest_… slug=nba tool=ssa-nba-model window=1d` (05:25:55Z) then `ipl
launch ok: tool=ssa-nba-model` (05:25:56Z). It passed the exact claim checks,
so it carried the production values our answer asked for.

**Listed in production** (John, 2026-12-02, reported ~21:43Z; their exact
listing time is not known to us). No production-lane NBA launch yet at
21:43Z (the only production launch that day was NCAAF, 20:24Z). Next
signal: the first `ipl launch ok: tool=ssa-nba-model` with an `ipl_` uid
on `/launch` (7-day window); a 403 there names the failing check in the
hub logs.

John's decisions (2026-11-27): NBA only (NHL later, after its own partner
readiness check); same commercial terms as the NFL/NCAAF tools; flip our
`IPL_TOOL_MAP` only AFTER inplayLABS confirms `ssa-nba-model` is registered on
their test lane. The flip is what makes partner sessions' /pricing NBA card
read "Available through inplayLABS", so it should not precede their listing.

Our side was verified ready (read-only, 2026-11-27): `/nba/` serves 200 on the
apex (bare `/nba` 301s to it), `nba-dashboard-00054-5p4` gates on slug `nba`
with the 60s hit / 5s miss cache, the served `account.js` carries the
"inplayLABS Member" chip (md5-identical to the ncaaf and nfl/elomodel copies),
`internal.nba` refuses email-less partner sessions, and the hub needs no code
change: `partner.py` has no sport list and `_partner_skus` picks up
`sport_nba` from the map.

**Block to send** (through the same channel as the 2026-08-26 registration;
that thread is not in the connected Gmail):

> Sportsbook Science Analytics is adding an NBA tool alongside
> `ssa-nfl-model`, `ssa-ncaaf-model` and `ssa-cfl-model`. Please register it
> on your test lane first and let us know when it's there; we switch it on
> our side the same day.
>
> - Tool ID: `ssa-nba-model`
> - Display name: Sportsbook Science Analytics — NBA Model
> - Description: _TBD (John)_
> - Icon: attached (`docs/inplaylabs/ssa-nba-model-icon-512.png`)
> - Price / interval / trial / cancellation / revenue split: same as our
>   NFL and NCAAF tools
> - Assertion contract, unchanged: aud = tool_id = `ssa-nba-model`,
>   entitlement = `data_tool:ssa-nba-model`, single-use jti, exp ≤ 120s
>   (we reject any iat→exp span over 300s)
> - Launch URLs, unchanged for every tool:
>   `POST https://sportsbookscienceanalytics.com/partner/inplaylabs/launch`
>   and `.../launch-test` (form field `assertion`)
> - Members land on `https://sportsbookscienceanalytics.com/nba/`; the
>   destination is our configuration, never the request.
> - Unchanged: issuers and JWKS on both lanes, origin allowlist, opaque
>   `sub` only, support and incident contacts. No test account needed:
>   test-lane assertions auto-provision isolated `ipltest_*` identities with
>   a 1-day window.
> - Until we switch it on, a `ssa-nba-model` assertion gets a 403 (audience
>   not configured). That is expected, not a signer problem.

**Icon files** (exported 2026-11-27, in `docs/inplaylabs/`): the `/nba/`
favicon (`nba-dashboard/static/public.html:50`, "NBA" in `--accent` #58a6ff on
`--bg` #0b0f16, rx 12 on 64) rendered by headless Chrome with Inter 800 from
Google Fonts. `ssa-nba-model-icon-512.png` and `-1024.png` keep the rounded
corners on a transparent background; `-512-square.png` is full-bleed for a
listing that applies its own corner mask. Colours checked pixel-exact.

**Our switch-on** (after their test-lane confirmation, with John's OK): an
env-only revision, `--update-env-vars` with the `^|^` delimiter (the JSON
contains commas; never `--set-env-vars`, which wipes the service's other env
vars). The value replaces the whole map, so it restates the three live tools
exactly. Re-describe the service first and rebuild from the live value if it
has drifted:

```bash
gcloud run services update ssa-landing --region=us-east1 --project=golf-data-projects --update-env-vars='^|^IPL_TOOL_MAP={"ssa-nfl-model":{"slug":"nfl","dest":"https://sportsbookscienceanalytics.com/nfl/elomodel/"},"ssa-ncaaf-model":{"slug":"ncaaf","dest":"https://sportsbookscienceanalytics.com/ncaaf/"},"ssa-cfl-model":{"slug":"cfl","dest":"https://sportsbookscienceanalytics.com/cfl/"},"ssa-nba-model":{"slug":"nba","dest":"https://sportsbookscienceanalytics.com/nba/"}}'
```

Rollback is the same command with the three-tool value. Verify: the new
revision at 100%, `IPL_TOOL_MAP` parses to four keys, the env-name list
unchanged otherwise, empty POSTs to `/launch` and `/launch-test` still 422,
and the first `ipl launch ok: tool=ssa-nba-model` line in the hub logs (seen
2026-12-02 05:25:56Z, test lane; see "First launch" above). In
the same pass: add `ssa-nba-model` to `tests/test_partner_billing_guard.py`'s
`TOOL_MAP` / `IPL_SKUS` and move "NBA Package" from its not-available list to
available, update this doc (drop PENDING) and the hub `CLAUDE.md` Partner
view, and add `ssa-nba-model` to the `ssa-landing-partner` launch config.

---

## Launch keeps a member's own SSA session (2026-12-03) — no change on their side

**LIVE 2026-12-03 in `ssa-landing-00049-gsf`** (John: "Yes, deploy it"). ADR-0002
decision 10 has the design.

- **Why**: the launch set the partner `__session` on the parent domain,
  replacing any session the browser already held. A member who also has their
  own SSA account was signed out of it for the 7-day window: John's All-Access
  account, by the production NCAAF launch at 2026-12-02 20:24Z.
- **What changes for them**: nothing to send or reconfigure. Same launch URLs,
  same form field, same status codes (303 on success, 403 refused, 500 ours).
  A verified launch now answers 303 to our own `/partner/inplaylabs/resume`,
  which keeps or sets the session and 303s to the tool; the browser follows
  both. Only a QA tool that inspects the first `Location` header sees the
  difference.
- **What a member sees**: signed in to their own SSA account that covers the
  tool, they stay in it. Otherwise (signed out, a plan without that sport,
  another member's partner session) they get the partner session, as before.
  On a partner session, /signin and the /pricing note explain how to switch
  to their own account and what it costs (the inplayLABS session ends on that
  browser until the next launch).
- **New refusal**: the resume step's one-time ticket lives 120 s and works
  once. Reloading or bookmarking `/partner/inplaylabs/resume` gets the same
  generic 403 as a refused launch; launching again from inplayLABS fixes it.
- **Checked after the deploy** (2026-12-03): empty POSTs to `/launch` and
  `/launch-test` still 422; `GET /partner/inplaylabs/resume` without a ticket
  403s; HEAD there 405s. On www our front door 301s every path to the apex
  first, a launch POST included, so launches must use the apex URL (as
  registered). Next signal: the first real launch logs `ipl launch ok: …`
  then one `ipl resume: …` line. A test-lane check runs only together with
  John.
