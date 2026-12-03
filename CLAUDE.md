# SSA Landing Page / Apex Hub

## Snapshot

The apex for **sportsbookscienceanalytics.com** (apex + www) — since 2026-07-30
the portfolio's **customer auth + billing hub**, not just a landing page (see
`docs/adr/0001-apex-auth-billing-hub.md`). Four jobs: (1) league directory at
`/` + `/help` FAQ + `/terms` + `/privacy` legal pages (2026-08-13); (2) customer
Google sign-in at `/signin` — the ONE origin
where the popup runs for the whole SSA family, with the Firebase auth handler
self-proxied at `/__/auth/*`; (3) the parent-domain `__session` SSO mint for
ANY verified Google user (no allow-list — this is the customer path; league
internal hosts keep their own `ADMIN_EMAILS` mints); (4) Stripe billing:
`/pricing` → Checkout, `/account` + Customer Portal, and the webhook that
writes Firestore entitlements. Status: **LIVE** — deployed on Cloud Run,
Stripe bound (secret + webhook + every price ID) and selling since 2026-08-08;
`/pricing` renders real prices from `/api/billing/catalog`. The live payload
reported `show_prices: true` and `billing_configured: true` on 2026-09-29.
NBA and NHL packages (`sport_nba` / `sport_nhl`, $99.99/mo or $299.99 per 6
months) sell since 2026-10-14 (rev `ssa-landing-00045-pnh`; the live bootstrap
minted products `prod_VRP7H1DhV3DmZB` / `prod_VRP75FD5WYBJP0` with lookup keys
`sport_nba_*` / `sport_nhl_*`, the four `STRIPE_PRICE_SPORT_N{BA,HL}[_6MO]` envs
went on the service as rev 00044 before the code deploy); Soccer is the only
coming-soon league. **Live revision**: `ssa-landing-00049-gsf` (2026-12-03, `98b2075`, the
inplayLABS resume hop, ADR-0002 decision 10; env and secret refs unchanged). Before it
`ssa-landing-00048-v4g` (2026-12-01, `e4e62db`,
the backlog-2026-11-30 merge: raw `.html` 301s, no-JS Sign in, HEAD on page routes,
theme-color + `color-scheme: dark`, the sweep on Cloud Scheduler OIDC; env carried over
plus `IPL_SWEEP_AUDIENCE` / `IPL_SWEEP_INVOKER`, `IPL_SWEEP_TOKEN` unbound). The revision
before that, `ssa-landing-00047-d6v` (2026-12-01, env-only on the `920e321` image of
`00046-f6b`), gave `IPL_TOOL_MAP` `ssa-nba-model`, so inplayLABS sells four tools: NFL,
NCAAF, CFL, NBA. All-Access stayed at
$299.99 (John: no increase, nobody migrated), which makes it half the six-sport
sum — the chip reads "Save 50% + future sports".
The "Pricing announced at launch" string in `pricing.html` is `planCard`'s
fallback for `show_prices: false`, which production never hits. It is not
no-JS markup: no-JS visitors get the `<noscript>` ladder with real prices.
The launch-gate gotcha below covers this.

**Since 2026-12-03 (`ssa-landing-00049-gsf`; John: "Yes, deploy it")** an
inplayLABS launch keeps the browser's own member session when it already
covers the launched sport, through a one-time resume hop, and /signin +
/pricing explain the way back from a partner session (ADR-0002 decision 10;
see the resume-hop gotcha).

**Since 2026-08-26 this service is also the DEFAULT BACKEND of the apex front
door** — one global ALB (`34.160.208.32`) fronting the whole family. The hub's
own public URLs did not move (`/`, `/help`, `/pricing`, `/terms`, `/privacy`,
`/signin`, `/account`), but it no longer owns the whole apex path namespace:
the public league surfaces are now apex paths — `/nfl` (+`/nfl/mockdrafts`,
`/nfl/elomodel`), `/ncaaf`, `/cfl`, `/golf`, `/nhl`, `/nba`, `/soccer`, and
flat `/epl` (deliberately NOT `/soccer/epl`). Legacy `<league>.SSA` hosts are
PERMANENT 301 host rules on the same urlmap — their DNS repoints at the LB and
is NEVER deleted. `internal.<league>.SSA` is unchanged (operator tier, own
hosts, noindex, same auth). The hub needs no apex middleware — it IS the
default backend and serves at the root; the dual-depth `root_path` recipe
applies to the league apps. Architecture of record:
`docs/adr/0003-apex-path-consolidation.md`; provisioning is
`infra/apex-frontdoor.sh` (staged + idempotent).

## Stack

- **Language**: Python 3.11 (use `python3`, no venv on the dev box)
- **Framework**: FastAPI + uvicorn; vanilla-JS static pages (no build step)
  served from `static/`
- **Data layer**: Firestore in the shared `ssa-auth-71d16` project —
  `customers/{uid}` (written at first checkout; the session mint stamps the
  accepted ToS version) + `entitlements/{uid}`, which has TWO writers: the
  Stripe webhook (a full-overwrite recompute, run only for a uid that has a
  `checkout.session.completed` or `customer.subscription.*` event, resolved
  from the session's `client_reference_id`, the subscription's `uid`
  metadata or a reverse lookup of `customers/{uid}` by Stripe customer id;
  billing refuses partner sessions in code since 2026-09-29 (commit
  `21c791d`, **deployed 2026-09-29 in `ssa-landing-00043-sr2`**), so that uid should be an `ipl_*` one only for a
  purchase or a Checkout session opened before the deploy (Stripe keeps a
  session completable up to 24h) or a bypass such as a Dashboard-created
  subscription, and the webhook logs a WARNING naming it) and the ADR-0002
  inplayLABS bridge (`api/partner.py`, only synthetic `ipl_*`/`ipltest_*`
  uids). See the partner-writer gotcha. The bridge also keeps
  `partner_jti/{sha256(jti)}` (burned assertion ids) and, since 2026-12-03,
  `partner_resume/{sha256(ticket)}` (one-time launch tickets, 120 s); the
  daily sweep prunes both.
- **Billing**: Stripe Checkout + Customer Portal + webhook (`api/billing.py`);
  SKU catalog + slugs + the decided launch price ladder
  (`LAUNCH_PRICE_CENTS`, John 2026-08-08) in `api/entitlements.py`. Two
  billing TERMS per SKU — monthly and 6-month prepaid (50% off six cycles);
  upgrades (sport → bundle/all, monthly → 6-month) go through
  `/api/billing/change`, which since 2026-08-26 opens a NEW Stripe Checkout
  for the target plan (no promo codes). Nothing changes until that checkout
  completes: on `checkout.session.completed` the webhook cancels the replaced
  subscriptions with `prorate=True`. Stripe records their unused time as a
  PENDING proration invoice item on the CUSTOMER (linked to no
  subscription), and the new plan's first renewal applies it exactly once:
  measured on Managed Payments subscriptions 2026-11-30, see the
  upgrade-credit gotcha. The old in-place
  `Subscription.modify` price swap is gone (see `apply_plan_change`).
  Customer copy makes NO claim about credit for unused time (John's
  decision, 2026-09-29: ship the partner block and the webhook fix now,
  with copy that is true whether or not the credit ever lands): "you pay
  the new package price today, and your current plan is canceled once
  checkout completes" in the /pricing foot-notes and the checkout 409, a
  plain "Upgrade" button, the confirm box ("Replaces Y. You'll pay the full
  price, $X/month plus any applicable tax, at checkout — nothing changes
  until you do.", nothing after it), and the /account `?upgrade=success`
  banner ("Upgrade received — your previous plan is being replaced. Your new
  package can take a minute or two to appear under Your packages.", true
  before the webhook runs; that URL has no `&sku=` poll). Never "credit",
  "unused time", "prorat…" or "pay the difference" (the retired swap), never
  a refund. `tests/test_upgrade_copy.py` bans those words on /pricing and
  /account (whole file, comments included) and in every `HTTPException(409,
  …)` detail under `api/`; a credit sentence comes back only after the
  sandbox check, with the ban narrowed in the same commit. `/terms` §7
  "Upgrades" still says "the upgrade is prorated ... against the new one";
  that is legal text, left for John. If a replaced subscription can't be
  confirmed cancelled (a transient Stripe error on the cancel, and a re-read
  that doesn't show it `canceled`/`incomplete_expired` or missing), the
  webhook logs an ERROR ending "may still be billing" and answers 500 AFTER
  the entitlement write, so Stripe redelivers the event and the retry
  finishes the cancel (`_retire_superseded`). Until 2026-09-29 it logged
  INFO "assuming already retired" and answered 200, leaving the old plan
  billing beside the new one
- **Auth**: firebase-admin session cookies (`api/auth.py`); shared
  `ssa-auth-71d16` Firebase project; `static/js/auth.js` façade (vendored,
  same as every league) + `static/js/account.js` (the Account widget all apex
  pages share)

## Run locally

`.claude/launch.json` config: `ssa-landing` (port **8085**). It sets
`DISABLE_AUTH=1` (dev@local stub user, Firestore never touched) and
`DEV_ENTITLEMENTS=cfl,golf` so `/account` + `/pricing` render a customer who
owns two packages. Stripe unconfigured locally → checkout/portal 503 with
friendly banners (by design).

```bash
cd '/Users/johnwilson/Claude Projects/ssa-landing-page' && \
  DISABLE_AUTH=1 DEV_ENTITLEMENTS=cfl,golf PUBLIC_BASE_URL=http://127.0.0.1:8085 \
  python3 -m uvicorn api.app:app --reload --host 127.0.0.1 --port 8085
```

**Tests**: `FIREBASE_PROJECT_ID=ssa-auth-71d16 python3.13 -m pytest -q` (323 on
2026-12-03 after the resume hop; the node-based `tests/js/*` run inside pytest). The value is
public (`api/app.py` defaults the auth proxy host to it). Since 2026-12-03 the suite also
passes without it: the launch route no longer initializes firebase_admin (it used to, and
`test_routes_registered_and_fail_closed` then 500'd in a fresh worktree). `tests/conftest.py`
fails any test that constructs a real Firestore client: a socket tripwire cannot see
Firestore, whose gRPC C core opens its own sockets, and `/api/billing/catalog` swallows a
Firestore error, so the guard records each attempt and fails the test at teardown. In-memory
Firestore for the partner tests: `tests/fakes.py`.

**Partner view** (an inplayLABS member's /pricing): the `ssa-landing-partner`
launch config (port **8087**) adds `DEV_UID=ipl_preview`,
`DEV_ENTITLEMENTS=nfl` and an `IPL_TOOL_MAP` with the four registered tools
(nfl, ncaaf, cfl, nba). `DEV_UID` swaps the dev stub's uid (dev mode only,
`api/auth.py::_dev_user`), so the catalog reports `partner_member: true` and
`partner_skus` (the sport SKUs the tool map sells). /pricing then shows the
inplayLABS note, the NFL card "✓ Included through inplayLABS", NCAAF, CFL and
NBA "Available through inplayLABS", Golf, NHL, the Football Bundle and
All-Access "Not available with an inplayLABS sign-in", and no foot-notes (purchase copy plus
an `/account` link). Since 2026-12-03 the inplayLABS note ends with a
"Sign in with Google" link to /signin and what it costs (the inplayLABS session
ends on that browser until the next launch). `POST /api/billing/checkout` returns the 403. The
header still shows the dev menu, not the partner chip: the dev-mode
`auth.js` stub user has an email and no uid. For the same reason /account
renders in this preview (production redirects an email-less partner session
to /signin before it does), and its Manage billing button shows the 403
detail, and /signin's inplayLABS note (2026-12-03, shown only to an
email-less `ipl_`/`ipltest_` user) does not show here; `tests/test_partner_resume.py`
runs /signin's script in node with a partner user instead.

## Cloud infrastructure

- **GCP project**: `golf-data-projects` (shared with `golf-dashboard`)
- **Region**: `us-east1`
- **Cloud Run service**: `ssa-landing`
- **Custom domains**: `sportsbookscienceanalytics.com` (apex) + `www.…`
- **Apex front door** (2026-08-26): global ALB `34.160.208.32` in this project,
  `ssa-landing-be` as the urlmap default; league prefixes point at backend
  services in six projects. Built by `infra/apex-frontdoor.sh`. The old Cloud
  Run domain mappings stay during the soak as instant rollback
- **Cross-project deps**: Firestore + Firebase Auth in `ssa-auth-71d16`
  (runtime SA needs `roles/datastore.user` there); Stripe secrets in
  `golf-data-projects` Secret Manager (`stripe-secret-key`,
  `stripe-webhook-secret`)

## Schedules

| Job | Cadence | Target | Auth |
|-----|---------|--------|------|
| `ipl-entitlement-sweep` (us-east1, `golf-data-projects`) | daily 04:20 America/New_York (`20 4 * * *`) | `POST https://sportsbookscienceanalytics.com/partner/inplaylabs/sweep` | Google-signed OIDC ID token as `ipl-sweep-invoker@golf-data-projects.iam.gserviceaccount.com` (no roles), audience = that URL. Built 2026-11-30, LIVE since the 2026-12-01 deploy (`ssa-landing-00048-v4g`): the job sends no `x-ipl-sweep-token` header, a manual run at 23:04Z returned 200, and the first scheduled run (2026-12-02 09:20:06Z) returned 200 (`ipl sweep: 0 entitlements pruned, 0 lapsed slugs dropped, 1 jti pruned`) |

Created by `./deploy.sh` (describe-else-create, so a hand-tuned cadence survives deploys; the
update path sets only the auth token and clears the headers). This section read "None" from
2026-08-26, when the job first went live, until 2026-11-30.

## External connections

- **Stripe** — Checkout sessions, Customer Portal, subscriptions webhook at
  `/api/billing/webhook` (events: `checkout.session.completed`,
  `customer.subscription.created/updated/deleted`)
- **inplayLABS** (partner platform, ADR-0002) — INBOUND launch assertions
  (signed JWTs, ES256) at `POST /partner/inplaylabs/launch` (+ `/launch-test`,
  `/sweep`). We fetch their JWKS over HTTPS; nothing flows out. ARMED
  2026-08-26: prod iss `https://tracker.inplaylabs.io/` (trailing slash
  significant), test iss `.../test`, JWKS on their Supabase functions host —
  exact strings in `docs/INPLAYLABS_ONBOARDING.md`.
  **The first NBA launch** (`ssa-nba-model`, in the map since `00047-d6v`) came
  on the TEST lane, 2026-12-02 05:25Z on `00048-v4g`: `/launch-test` answered
  303, logging `ipl grant: uid=ipltest_… slug=nba tool=ssa-nba-model window=1d`
  then `ipl launch ok: tool=ssa-nba-model`. It passed the exact claim checks,
  so it carried the production values (their `-dev` tile would 403). **Next
  signal**: the first PRODUCTION-lane launch (`/launch`, an `ipl_` uid, 7-day
  window) once inplayLABS lists the staged production row.
  Partner members are synthetic `ipl_*` Firebase uids with time-boxed
  entitlements (`source: inplaylabs`, 7-day window) — see the gotcha.
  Since 2026-12-03 (`ssa-landing-00049-gsf`) a verified
  launch answers 303 to our own `GET /partner/inplaylabs/resume`, which sets
  or keeps the session and 303s to the tool (ADR-0002 decision 10). Nothing
  changes on their side: same URLs, form field and status codes.
  `/sweep` is not theirs: only our own Cloud Scheduler job calls it (see
  Schedules), and since 2026-11-30 it verifies Google's OIDC token, fetching
  Google's OAuth2 certs (`www.googleapis.com/oauth2/v1/certs`) per call.
- **Firebase Auth** (`ssa-auth-71d16`) — id-token verify, session-cookie
  mint/verify, custom-token exchange; `/__/auth/*` + `/__/firebase/*`
  reverse-proxy to `ssa-auth-71d16.firebaseapp.com`

## Deploy

- **Command**: `./deploy.sh` (validates us-east1 image, warns on any of the 16
  `STRIPE_PRICE_*` keys missing — NBA/NHL × 2 terms added 2026-10-14, exact-name
  match — or a FIREBASE env, health-checks apex + www + `/api/health`)
- **The sweep's OIDC switch (2026-11-30; DEPLOYED 2026-12-01 in `ssa-landing-00048-v4g`,
  which created the invoker)**: every `./deploy.sh` (1) creates `ipl-sweep-invoker@golf-data-projects` if missing, with no
  role (needs `iam.serviceAccounts.create`, and `actAs` on it for step 3; John's
  owner account has both), BEFORE the build; (2) deploys with
  `--update-env-vars=IPL_SWEEP_AUDIENCE=<sweep URL>,IPL_SWEEP_INVOKER=<that account>`
  and `--remove-secrets=IPL_SWEEP_TOKEN`; (3) updates `ipl-entitlement-sweep` to
  `--oidc-service-account-email` + `--oidc-token-audience` + `--clear-headers`
  (create path: the same OIDC flags, no header); (4) reads the job back and exits 1
  if an `x-ipl-sweep-token` header is still there (presence only, value never
  printed) or the OIDC account / audience differ. The Secret Manager secret
  `ipl-sweep-token` was **DELETED 2026-12-02 19:59:26Z** (Admin Activity audit
  log; John: "Delete the token if it's not needed"), after a read-only check
  found nothing live that reads it: `00048-v4g` binds no `IPL_SWEEP_TOKEN`, the
  job sends OIDC with no header, and this script only `--remove-secrets` the
  binding. **Rollback consequence**: every revision before `00048-v4g`, back to
  `00028-qbb` (2026-08-26, when the partner bridge was armed), still binds
  `IPL_SWEEP_TOKEN` from `ipl-sweep-token:latest`: 20 revisions (`gcloud run
  revisions describe`, 2026-12-02). Moving traffic to any of them first needs the
  secret recreated (with a new value) AND the job's `x-ipl-sweep-token` header
  restored with that value, which reopens the exposure the OIDC move closed.
  Revisions before `00028-qbb` bind no `IPL_SWEEP_TOKEN`; they predate the
  bridge's arming. Verify after: the job's `httpTarget` shows
  `oidcToken` and no header, and the next 04:20 ET run returns 200 (Cloud
  Scheduler's last-attempt status, or the app's `ipl sweep:` log line). Verified
  2026-12-01: that read-back, plus a manual `gcloud scheduler jobs run` at 23:04Z
  answered 200 on `00048-v4g` ("0 entitlements pruned"), and anonymous POSTs 401.
  The first scheduled run, 2026-12-02 09:20:06Z, answered 200 too ("0 entitlements
  pruned, 0 lapsed slugs dropped, 1 jti pruned").
- **Deploy ORDER with `ssa-pipeline-audit`** (satisfied 2026-12-01: `00048-v4g`
  cleared the header): this repo FIRST. The auditor's next
  `./deploy.sh` grants its SA `roles/cloudscheduler.viewer` on `golf-data-projects`
  (C13), which shows every job's headers, so its pre-check refuses to run while
  `ipl-entitlement-sweep` still carries `x-ipl-sweep-token` (John, 2026-11-30: "Move
  sweep to OIDC first").
- **Rolling back the resume hop** (`ssa-landing-00049-gsf`, 2026-12-03): `gcloud run services
  update-traffic ssa-landing --to-revisions=ssa-landing-00048-v4g=100 --region=us-east1
  --project=golf-data-projects`. `00048-v4g` has the same env, secret refs and OIDC sweep,
  so nothing else has to move. It brings back the launch that replaces a member's own
  session, and its sweep leaves `partner_resume` docs in place (each is dead after 120 s).
- **One-time paywall bootstrap**: `./deploy.sh bootstrap` prints the exact
  steps (Firestore create, IAM grants, Firebase authorizedDomains + OAuth
  redirect URI, envs, Stripe products/webhook). Steps 3's redirect-URI add is
  **Google Cloud Console only** and the client is shared by every league —
  edit carefully.
- **Preview required?** Yes (UI changes)

## Companion docs

- `docs/adr/0001-apex-auth-billing-hub.md` — the paywall architecture +
  league-side rollout checklist
- `SESSION_LOG.md` — read top entries at session start

## Related projects

- **`golf-tournament-predictor`** — same GCP project + shared custom domain;
  region drift in either deploy.sh affects both
- **`cfl-elo-dashboard`** — the auth/session/proxy pattern source (ADR-0002/0004)
- **All league services** — consume the entitlements this service's webhook
  writes; league rollout adds `require_entitlement` per league (ADR-0001 here)

## Gotchas

- **NEVER "tighten" the `/__/` frame policy to DENY.** `security_headers`
  (api/app.py, module end) stamps `X-Frame-Options: DENY` on everything EXCEPT
  paths under `/__/`, which get `SAMEORIGIN`. That carve-out is load-bearing
  and looks like an oversight: the Firebase JS SDK **frames** the self-proxied
  `/__/auth/iframe` **first-party** to carry popup sign-in events (ADR-0004),
  and DENY refuses same-origin framing too — firebaseapp.com sends no policy of
  its own, so ours lands on the proxied response and kills sign-in for the
  whole SSA family (this is the ONE origin the customer popup runs on). The
  failure is silent and looks exactly like the 2026-07-31 mint incident: **the
  popup completes, then the page stays signed out** — no error, no 4xx, nothing
  obvious in the apex logs. A blanket DENY reads as a hardening win in review;
  it is an outage. Both branches are pinned in `tests/test_public_hardening.py`.
- **HSTS is set UNCONDITIONALLY — never gate it on `request.url.scheme`.**
  Behind Cloud Run and the ALB the inbound scheme reads as `http`, so a scheme
  test would look correct and silently ship nothing forever. It matters most
  here: this service mints `__session` on the PARENT domain, so a downgrade on
  ANY host in the family exposes it — hence `includeSubDomains`. The whole
  middleware is fill-in only (`setdefault`), and it must stay registered at
  module END: Starlette wraps later registrations OUTERMOST, which is what
  makes the www 301 and the 404 fallback carry the headers.
- **`/favicon.ico` is a real route (E45, wave 3).** An explicit `api/app.py`
  handler returns the SSA monogram SVG (`image/svg+xml`, long cache) so the
  bare request browsers and crawlers always make no longer falls through the
  catch-all to the 404 page. The SVG must stay byte-in-step with the inline
  `data:` favicon in every apex shell's `<head>`; the hex literals in both
  are token VALUES (#0b0f16 = `--bg`, #58a6ff = `--accent`) because a
  standalone SVG cannot read CSS custom properties.
- **Page shells answer ONLY at their routes (2026-11-30).** The catch-all and
  the `/static` mount serve files by path, so every shell used to answer 200
  at its raw filename too (`/pricing.html`, `/help/index.html`,
  `/static/signin.html` ...; live-checked 2026-11-30). Those were duplicates,
  and the `/static` form of `/signin` + `/account` took the 5-minute public
  asset cache instead of `no-store`. Middleware `canonicalize_raw_html` (in
  `api/app.py`, Pages section) now 301s each raw form to its route with the
  query kept, keyed on the NORMALISED path (`//`, `./`, `../`, a decoded
  `%2f` and a trailing slash all reach the file). `/404.html` by path is a
  real 404. It is a redirect, not a 404, because the pre-2026-07-30 nginx
  apex served `/index.html`; no shell, front-door rule or Stripe URL in the
  portfolio links a raw form. **A new apex page needs its route AND an entry
  in `_RAW_HTML_CANONICAL`**: `tests/test_public_hardening.py` walks every
  `.html` under `static/` and fails on one that is in neither map. Non-HTML
  files (`/js/auth.js` etc.) still pass through by path. Its spelling test
  sends `./` and `../` straight into the ASGI app (`_asgi_get`): httpx, under
  TestClient, removes those segments before sending, so through it they
  passed even with `posixpath.normpath` deleted (measured 2026-11-30).
- **Page routes answer HEAD (2026-12-01; LIVE since `ssa-landing-00048-v4g`).** FastAPI's `@app.get` registers GET
  alone (Starlette's own `Route` adds HEAD, FastAPI's `APIRoute` does not), so every page answered
  HEAD with 405, live and locally (live `/`, `/pricing`, `/signin`: HEAD 405, GET 200, measured
  2026-12-01), and an uptime monitor or link checker using HEAD saw the storefront as down.
  `_HeadAsGet` (pure ASGI, `api/app.py` Pages section, inside `security_headers`) runs a HEAD
  outside `_OWN_METHOD_PREFIXES` (`/api`, `/partner`, `/__`) as the GET on a COPY of the scope and
  drops the body, so status and headers are the GET's: pages, the slash / raw-filename / www 301s,
  the 404 page, root assets, `/static`. Those three families keep their own methods: HEAD there is
  still 405 with the route's old `Allow`, and no handler runs (the Firebase proxy would fetch
  upstream). Never set `scope["method"]` in place: uvicorn reads its own scope to decide whether a
  body may be written. A new GET page route goes into `PAGE_ROUTES` in
  `tests/test_head_requests.py` (a listing test fails until it does); a new route family that must
  keep its own methods goes into `_OWN_METHOD_PREFIXES`. Those tests drive the ASGI app directly,
  because TestClient drops a HEAD body itself: through it a HEAD that leaks the body still passes.
- **`tokens.css`'s `:root` block is synced, and every page carries one theme-color meta
  (2026-12-01).** The block, which opens with `color-scheme: dark` since 2026-12-01 (native controls
  and scrollbars render dark), is written by the workspace's `scripts/sync-tokens.sh` (`--root
  ssa-landing-page=<worktree>` on a branch), never by hand. Every page has `<meta
  name="theme-color" content="#0b0f16">` (the §1 `--bg`) on the line after its viewport meta, once
  (DESIGN_SYSTEM.md §3). A new apex page needs that line: `tests/test_browser_theme.py` pins both,
  and the workspace's `token-drift-check.sh --root` checks them against the doc. The apex has no
  select, input or checkbox, and every button and link sets its own colours, so nothing rendered
  changed (measured; see the 2026-11-30 session-log entry, 12-01 extras pass).
- **`/signin` has three `<noscript>` blocks (2026-11-30; the header's 2026-12-01).** One in `<head>` hides
  `#state-loading`, and one in the card says sign-in needs JavaScript, with
  links to /pricing and /help (both work without it). Without them a no-JS
  visitor saw "Checking your session…" forever. Pinned by
  `tests/test_signin_and_legal_static.py`. The header's block only hides the
  inert Account control: a Sign in link there would link to itself.
- **Every header page offers Sign in without JavaScript, and the header row is
  the league row's height (2026-12-01, John's item 14).** The `.account-stub`
  menu is display:none until account.js opens it, so it is not a no-JS
  fallback. Each page's `.nav-right` ends with nhl-dashboard's `<noscript>`
  block: it hides the stub and links `/signin?next=` back to the page's own
  route (the 404 uses `/account`). The league block in `static/css/tokens.css`
  takes its line metrics from the body: 14px / 1.5 on a league page
  (DESIGN_SYSTEM.md §2), 16px / normal here, so the apex row was 37px against
  39.5px. An apex-only `.site-nav` rule after that block gives the row 14px /
  1.5 and a content-box `min-height: calc(15px * 1.5)`, the league row's
  tallest item (the `.active` league link, which no apex page has). Without
  the floor the row is 38.5px. Do not move those line metrics onto `body`: the
  apex body typography stays 16px / normal. Measured equal to the nhl public
  shell, 0.000px apart: 39.5px with JS off and signed out, 51px signed in. A
  new header page goes into `HEADER_PAGES` in `tests/test_header_chrome.py`,
  which pins the blocks, the rule and one `tokens.css?v=` across the pages.
- **`/og-default.png` is served from the ROOT, not `/static/`** — twelve shells
  across ten repos hardcode the absolute apex URL for `og:image` /
  `twitter:image` / the schema.org Organization logo. Moving or renaming it
  breaks every social share preview in the portfolio silently (it 404'd
  unnoticed from the SEO pass until the 2026-08-26 QA sweep).
- **Partner entitlements MERGE per sport — never write `slugs` wholesale.**
  One IPL assertion names one tool, so a two-tool member launches twice;
  `partner.grant()` keeps `grants: {slug: {tool_id, expires_at}}` as the
  authority and rebuilds `slugs` from the unexpired entries. A plain
  `set({"slugs": [slug]})` (the original) silently revokes the sport the
  member launched five minutes ago. Pinned by
  `tests/test_partner_launch.py::test_second_tool_launch_does_not_revoke_the_first`.
- **`_init_firebase_admin()` must run BEFORE anything that touches
  firebase_admin** — since 2026-12-03 that is `_partner_resume`, where the
  init precedes the ticket redemption, so it runs before the member-session
  check and `partner.mint_id_token()` (the launch POST no longer mints). The
  mint calls `create_custom_token`, which raises "The default Firebase app
  does not exist" without it. The init used to sit one line below the mint
  in `_partner_launch` and survived every test, because all 22 partner tests
  exercised `partner.*` helpers directly and every rejection case fails
  BEFORE the mint. inplayLABS' first real launch 500'd on it (2026-08-26).
  The routes have endpoint-level tests, and the test fakes of
  `create_custom_token` raise if the init has not run; keep them — a partner
  bridge whose happy path is never executed is not tested, only rehearsed.
- **Partner launch: 403 means the assertion was refused, 500 means WE broke.**
  `_partner_launch` catches `LaunchError` → 403 and anything else → 500 with a
  logged traceback and the jti. Don't collapse them: a partner debugging a
  valid token against a generic 403 will chase their own signer forever.
  The resume GET (2026-12-03) keeps the split: a missing, unknown, used or
  expired ticket is the same generic 403; anything after a valid ticket (a
  mint failure, a ticket naming a non-partner uid) is the 500. Every resume
  answer clears the ticket cookie.
- **The launch must never replace a member's own session (2026-12-03, ADR-0002
  decision 10; LIVE since `ssa-landing-00049-gsf`).** The
  launch used to set the partner uid's `__session` on the parent domain, the
  same name, domain and path as a member's Google session, and the
  cross-site launch POST cannot see that session (a SameSite=Lax cookie never
  rides a cross-site POST): a production NCAAF launch on 2026-12-02 20:24Z
  switched John's own All-Access account to the partner identity. Now the
  POST sets only a one-time ticket and 303s to `GET /partner/inplaylabs/resume`,
  a same-site top-level GET that does carry the Lax session (measured in
  Chromium 2026-12-03). `_member_session_covering` keeps a session whose uid
  is a customer (never a partner) uid and whose entitlements hold the slug or
  `all` (the league gates' rule, without their `ADMIN_EMAILS` bypass, which
  the hub lacks); anything else, a failed entitlement read included, sets the
  partner session. Both branches set `ssa_auth=1`. Traps: (1) the ticket
  cookie is `__Host-inplaylabs-resume` (Secure, Path=/, no Domain), and a
  deletion must meet the same rules or the browser ignores it
  (`_clear_resume_cookie`; a mutant clearing without Secure failed 12
  tests); (2) the ticket is host-only, so `canonicalize_www` lets `/partner/`
  through: a launch that reached the hub on www must resume on www. In
  production none does: the front door's `www-redirect` urlmap rule 301s every
  www path and method to the apex before the hub (measured 2026-12-03, no hub
  headers on the 301), so a www launch POST has failed since 2026-08-26 (a
  browser re-sends a 301'd POST as a GET) and inplayLABS posts to the apex.
  The exemption matters only if www ever reaches the service directly; (3) the
  ticket never goes in
  the URL or a log, and Firestore keeps only `partner_resume/{sha256(ticket)}`,
  redeemed by a transaction that reads and deletes it; (4) HEAD on the resume
  route is 405 (`_OWN_METHOD_PREFIXES`), so it never redeems; (5) the
  partner grant is still written at launch when the member's session is kept
  (the partner uid's own doc; the sweep prunes it). The way back from a
  partner session is on the apex only: /signin's note and /pricing's link
  (John: "Apex pages only"; the header chip stays inert). Pinned by
  `tests/test_partner_resume.py` (27 cases).
- **Bump `TOS_VERSION` (api/entitlements.py) whenever `/terms` changes
  materially** — the session mint stamps the accepted version on
  `customers/{uid}` (best-effort, never blocks sign-in). The clickwrap line
  lives in `/signin`'s fineprint; keep both in step with the Terms.
  The 2026-11-30 scope edit was NOT treated as material: the Terms and
  Privacy openers (and the Privacy `__session` line) now name the apex
  league paths (`/nfl`, `/ncaaf` ...) first and keep "its league
  subdomains" as coverage, so the Service they describe did not change.
  `TOS_VERSION` and both effective dates stay 2026-08-13. If John wants it
  treated as a new version, set all three to the deploy date in that deploy.
- **`static/help/index.html` FAQ answers exist TWICE** — visible `<details>`
  AND the FAQPage JSON-LD in `<head>`. Google requires them to match; edit
  both in the same commit (the 2026-08-13 legal pass tripped on this).
- **`/pricing` carries a `<noscript>` price ladder as static text** — it names
  every package and price so no-JS visitors aren't left with blank grids. It
  cannot read `/api/billing/catalog`, so whenever prices change
  (`LAUNCH_PRICE_CENTS` in `api/entitlements.py`), update the `<noscript>`
  block in `static/pricing.html` in the same commit or it quotes stale prices.
  The ladder is the `<noscript>` holding the `catalog-status` line, and the
  header's no-JS Sign in block (2026-12-01) comes before it on the page.
  Pinned since 2026-10-14 by `tests/test_pricing_static.py`: every sport label
  and every `LAUNCH_PRICE_CENTS` amount must appear in the block, and no amount
  in the block may be absent from the table.
- **`/api/billing/catalog` is a cross-surface contract — additive fields
  only.** League public lock cards fetch and render it (wave 1, 2026-09-02).
  The latest additions are `partner_member` (2026-09-29, true for an
  inplayLABS partner session; /pricing swaps its controls on it) and
  `partner_skus` (same day: for a partner session only, the single-sport SKUs
  whose slug the live `IPL_TOOL_MAP` grants, empty otherwise or when the map
  is unset/malformed; the partner cards read "Available through inplayLABS"
  only for those). It also carries per-SKU `free_features` /
  `paid_features` (the /pricing free-vs-paid checklist, wave 2); those lists
  MIRROR each league public shell's tab ladder ("Free" vs "Subscribers"
  tags), so when a repo's tabs change, update `SKUS` in
  `api/entitlements.py` in the same pass. NBA and NHL `free_features` carry
  only "Power rankings" although both public shells tag Margins & Totals
  "Free": that tab renders an in-development stub — add it to both SKUs when
  the keynumbers module ships.
- **/pricing emits Product/Offer JSON-LD at render, gated on `show_prices`.**
  Prices come from the same catalog payload the cards display, so structured
  data can never disagree with checkout; while the launch gate hides amounts
  there is deliberately NO JSON-LD at all (a price a crawler can read that the
  page doesn't display is a Merchant-listing violation).
- **The post-checkout loop is closed client-side (E4, 2026-09-02).** Checkout
  success URLs are `/account?checkout=success&sku=<sku>[&sport=<slug>]` —
  `sport` is the buyer's origin league (`?sport=` deep link into /pricing),
  allow-listed against `SPORT_SLUGS` in `billing.py` because it lands in a
  URL. `/account` polls `/api/me` every ~3s for up to ~30s until that SKU
  appears, then re-renders the packages panel and deep-links the unlocked
  dashboard (NFL links both modules). Webhook logic is untouched — the poll
  just watches for the entitlement write to land. Legacy success URLs minted
  before `&sku=` existed can't name the purchase; since wave 3 the poll only
  declares their success when the package COUNT grows past the pre-poll
  render (a package merely existing proves a PRIOR purchase, not this one).
  Each package row's name also deep-links its product via the same
  `dashLinksFor` helper (E5) — NFL both modules, bundle both leagues,
  All-Access the homepage.

- **Launch gate (`billing.show_prices()`): /pricing shows NO dollar amounts
  and no purchase path while `STRIPE_SECRET_KEY` is unset on the service.**
  In production the gate has been open since Stripe was bound (2026-08-08),
  so the deployed site renders the decided ladder (`LAUNCH_PRICE_CENTS`):
  six sports (CFL, NCAAF, NFL, Golf, NBA, NHL) $99.99/mo, bundle $149.99
  (25% off its parts), All-Access $299.99 (half the six-sport sum since
  2026-10-14); 6-month terms $299.99/$449.99/$899.99. The live catalog reported `show_prices: true` on
  2026-09-29. "Pricing announced at launch" (plus a disabled "Launching soon"
  button) is `planCard`'s fallback in `static/pricing.html` when the catalog
  says `show_prices: false`. You only see it locally when neither Stripe nor
  the override is set. `SHOW_PREVIEW_PRICES=1` overrides for LOCAL
  exploration only (it's in the launch config); never set it on Cloud Run.
- **An upgrade's proration credit IS applied, once, at the new plan's first renewal (measured 2026-11-30;
  John: "Keep it").** The webhook cancels each replaced subscription with `Subscription.cancel(id,
  prorate=True)` and no `invoice_now`. In a sandbox copied from live, on Managed Payments subscriptions
  bought through production's exact Checkout parameters (John completed the four Checkouts with card
  4242; test clocks; NBA $99.99 monthly upgraded to All-Access $299.99 at day 15 of 30):
  - the cancel leaves a -$50.00 pending item ("Unused time on NBA ...") on the customer, linked to NO
    subscription (the 2026-09-29 reading of the docs, "tied to the cancelled subscription, likely never
    applied", was wrong for this account);
  - the upgrade Checkout charges the full $299.99; the first All-Access renewal carries the -$50.00 line
    and charges $249.99; the second charges $299.99; the customer balance never moves;
  - `invoice_now=True` is ACCEPTED under Managed Payments (no error) and nets the same: a -$50.00 invoice on
    the old subscription, a -$50.00 balance, $249.99 at the first renewal. John kept the code as it is.
  - `/terms` §7 "Upgrades" ("credit for the unused portion ... against the new one") matches what Stripe
    does: no change, no `TOS_VERSION` bump. The customer-facing upgrade copy still makes no credit claim
    (John's 2026-09-29 call); a credit sentence may now come back on his say-so (narrow the ban in
    `tests/test_upgrade_copy.py` in the same commit).
  - Not measured: a taxed renewal (the sandbox Checkout estimated Colorado tax at 9.15% before the address was
    confirmed; the test used a $0-tax California address), the 6-month case (arithmetic: ~$250 of credit for
    5 of 6 months left), and an upgrade cancelled before its first renewal (the credit only ever comes off a
    later invoice under any option, so such a customer gets nothing back; inferred).
  - Scripts and an ids-only log of both runs (no live call, every test object deleted or archived) were kept in
    the hub session's scratch dir, not in the repo.
- **Local `.env` points at a disposable Stripe CLI sandbox** (created
  2026-08-08, expires 2026-08-15 unless claimed) — the previous test key had
  expired. Re-run `stripe sandbox create` + `python3 -m
  scripts.stripe_bootstrap_test` when it lapses.
- **Stripe API 2026-07-29.dahlia renamed PromotionCode.create's `coupon` param**
  to the nested `promotion={"type": "coupon", "coupon": id}`; the LIST filter
  is still flat `coupon=`. Both bootstrap scripts encode this.
- **Stripe test keys never go on the deployed service** — a live site wired to
  test mode grants real entitlements for 4242-card "purchases". Test checkout
  locally: `.env` + `python3 -m scripts.stripe_bootstrap_test` + Stripe CLI
  webhook forwarding (steps in `.env.example`). Dev mode (`DISABLE_AUTH=1`)
  skips all Firestore writes, so local webhook tests exercise checkout +
  webhook receipt, not the entitlement write (that's verified at launch).
- **The Stripe account runs Managed Payments (merchant-of-record, "sold
  through Link").** Products REQUIRE an eligible `tax_code` or Checkout 400s —
  the bootstrap script sets `txcd_10000000` (General – Electronically Supplied
  Services). Stripe handles sales tax and is the merchant of record, with its
  own fee structure and Link-branded checkout. Keep-vs-disable is an open
  business decision (John) before launch.
- **Stripe SDK objects do NOT support dict-style `.get()`** (attribute lookup
  raises `AttributeError: get`) — use `api/billing.py::field()` for any
  optional field on webhook payloads or API responses.
- **The session mint accepts ANY Google user — on purpose.** Don't "fix" it by
  adding an allow-list; customer authorization = Firestore entitlements,
  enforced league-side. Operator gating lives on `internal.<league>` hosts.
- **Only the Stripe webhook writes `entitlements/{uid}` — with ONE carve-out
  (ADR-0002).** `api/partner.py` also writes, but exclusively to synthetic
  `ipl_*`/`ipltest_*` uids that billing refuses, so the webhook's
  full-overwrite recompute and the partner writer should never touch the
  same doc. `partner.grant()` hard-refuses any other uid. Never widen that
  carve-out; a partner slug on a real customer's doc would be silently
  clobbered by the next Stripe event. **Enforced in both directions in code
  since 2026-09-29 (commit `21c791d` plus its review-fix follow-up), LIVE
  since the 2026-09-29 deploy (`ssa-landing-00043-sr2`).** (John: block partner members from Stripe.) One predicate,
  `api/partner_uid.py::is_partner_uid`, holds the only prefix literals in
  `api/`. `partner.grant()` uses it, and so does `billing._refuse_partner`,
  which 403s a partner session (detail names inplayLABS) before any Stripe
  or Firestore call in `create_checkout_session`, `plan_change_preview`,
  `apply_plan_change`, `create_portal_session` and, as the backstop,
  `_get_or_create_customer`. The webhook is NOT gated: a Stripe event that
  resolves to a partner uid still recomputes, so the doc keeps tracking
  Stripe, and logs a WARNING naming the uid for manual reconciliation. Once
  deployed, such an event should only come from a purchase made before the
  deploy, a Checkout session opened before it and completed afterwards
  (sessions carry no `expires_at`, so Stripe's 24h default applies), or a
  bypass such as a subscription created in the Stripe Dashboard. **At
  deploy** (John, Stripe access needed): list open Checkout sessions and
  Stripe customers whose `client_reference_id` or `metadata.uid` starts
  with `ipl_` or `ipltest_`, expire the open sessions, and cancel or
  reconcile any subscription found. **Live check, 2026-09-29** (read-only,
  Firestore `ssa-auth-71d16`): no partner uid has a Stripe customer mapping
  (`customers/{uid}.stripe_customer_id`, which `_get_or_create_customer`
  writes before any Checkout session exists), so no partner account has
  reached checkout. An unmapped Stripe customer is still possible (a
  `set_customer` failure after `stripe.Customer.create`), but no session
  could have been created for it. All 11 partner `entitlements` docs are in
  partner shape (`source: inplaylabs` plus `grants`) and none was
  overwritten by the webhook; the one partner `customers/{uid}` doc holds
  only the ToS stamp.
  Stripe itself was not queried, so the at-deploy step still stands for
  anything opened between that check and the deploy. **Finding the
  WARNINGs**: the app logs plain text (`api/app.py` `basicConfig`), so on
  Cloud Run the level is
  only a prefix inside `textPayload` and a `severity>=WARNING` filter is not
  reliable. Filter on the text in Logs Explorer:
  `resource.type="cloud_run_revision" resource.labels.service_name="ssa-landing" textPayload:"resolved to inplayLABS partner uid"`
  (the webhook's reconcile signal) or
  `textPayload:"refused for inplayLABS partner uid"` (a refused billing
  call). A log-based alert on the first is optional, set up at deploy.
  `tests/test_partner_billing_guard.py` fails if either string stops
  matching the emitted line. /pricing hides the purchase controls and the
  foot-notes for a partner session (`partner_member` from the catalog); each
  card says whether inplayLABS sells it (`partner_skus`), because it sells
  one tool per sport and not Golf, the bundle or All-Access. That is
  cosmetic, and the 403s are the control. Pinned by
  `tests/test_partner_billing_guard.py`, including an AST scan that fails on
  a prefix literal anywhere in `api/` outside `partner_uid.py`.
  `static/js/account.js` keeps its own `/^ipl(test)?_/` for the header chip;
  it is vendored byte-identically to every surface and
  `tests/test_partner_launch.py` pins it. `static/signin.html` carries a third
  copy for its inplayLABS note (2026-12-03), pinned by
  `tests/test_partner_resume.py`.
- Partner entitlements are TIME-BOXED (`expires_at`, 7d): league gates don't
  check expiry, so the daily sweep (`POST /partner/inplaylabs/sweep`, Cloud
  Scheduler `ipl-entitlement-sweep`) is what actually revokes them. If
  partner members report access that never expires, check the scheduler.
  Since 2026-12-03 (`ssa-landing-00049-gsf`) it also prunes lapsed `partner_resume`
  tickets, and its log line ends `, N resume tickets pruned`.
- **The sweep accepts only Cloud Scheduler's OIDC token (2026-11-30; LIVE since
  2026-12-01 in `ssa-landing-00048-v4g`, the job moved to OIDC in the same deploy).** `partner.verify_sweep_caller`
  takes `Authorization: Bearer <Google-signed ID token>` and checks, through
  google-auth's `verify_oauth2_token` (Google's OAuth2 certs, 30 s clock skew) and
  again itself: audience == `IPL_SWEEP_AUDIENCE`, issuer `accounts.google.com` or
  `https://accounts.google.com`, email == `IPL_SWEEP_INVOKER` with `email_verified`
  the boolean `true`. Anything else is refused: 401 (no / malformed / unverifiable /
  expired / wrong-audience or -issuer token, and a cert-fetch failure) or 403 (a
  valid Google token for another account); the log line says which, never the
  token. Either env var unset = 404 (dormant). The `x-ipl-sweep-token` path is
  gone, so the old secret was no credential, and it was deleted 2026-12-02 (see
  Deploy for what that means for a rollback). Why: Cloud Scheduler has no per-job
  IAM, so `roles/cloudscheduler.viewer` on `golf-data-projects` showed that
  plaintext header to every holder, the pipeline auditor's C13 grant included.
  `./deploy.sh` sets both env vars and the scheduler's `--oidc-token-audience`
  from one variable, so they cannot drift. If the sweep starts failing: 401 =
  audience / issuer / token problem (compare the job's `oidcToken.audience` with
  the env), 403 = the job mints as another account. Minting needs the Cloud
  Scheduler service agent's `roles/cloudscheduler.serviceAgent` on the project
  (`iam.serviceAccounts.getOpenIdToken`); checked present 2026-11-30.
  `gcloud scheduler jobs update http --remove-headers=KEY` on its own crashes in
  gcloud 587 (TypeError on a None dict, before any API call), hence
  `--clear-headers`; the job's only other header, `User-Agent`, is Cloud
  Scheduler's own.
- **League live/coming-soon status has ONE declared authority:
  `LEAGUE_STATUS` in `api/entitlements.py` (E45, wave 3).** The homepage card
  badges (static/index.html) and the /help live-products copy (which exists
  TWICE — visible FAQ and FAQPage JSON-LD) are still static text, but
  `tests/test_league_status_drift.py` parses all three statements and fails
  the suite on any disagreement with the map — this exact drift already bit
  CFL (stale Coming-Soon after launch). When a league launches: flip the map
  AND the homepage card AND both /help copies in the same commit. Since
  2026-10-14 `tests/test_billing_entitlements.py::test_sellable_sports_agree_with_skus_prices_and_status`
  also ties `SELLABLE_SPORTS`, the sport SKUs, `LAUNCH_PRICE_CENTS` and this
  map together (a sport sold while coming-soon, or sold without both price
  rows, fails the suite), and the /help drift regex accepts the singular
  "Soccer is in development".
- **Repricing a SKU never changes existing subscriptions.** Stripe Prices are
  immutable: the bootstrap mints a NEW id and prints
  `STRIPE_PRICE_<SKU>=price_NEW,price_OLD`; the list goes on the service with
  the delimiter override (`--update-env-vars='^:^STRIPE_PRICE_ALL_ACCESS=price_NEW,price_OLD'`),
  the first id serves new checkouts and the old one keeps resolving existing
  subscriptions. All-Access was NOT repriced when NBA + NHL joined (2026-10-14),
  so no such list exists today; ToS §7 promises advance notice before a
  renewal is charged at an INCREASED price.
- **The apex is INDEXABLE as of 2026-08-16 — the launch gate is open.** John's
  call; `static/robots.txt` is `Allow: /` with the sitemap reference and the
  `noindex` metas came off `/`, `/pricing`, `/terms`, `/privacy` (`/help` was
  already indexable). Context for why it mattered: every league subdomain had
  been `Allow: /` with a sitemap since the SEO pass, so the apex was the ONLY
  host search engines could not see — the homepage, pricing and legal pages,
  i.e. the entire commercial front door, with Stripe live since 2026-08-08.
  **`/signin` and `/account` stay out, and in two ways at once**: a `noindex`
  meta AND a `robots.txt Disallow`. That is not belt-and-braces paranoia — a
  Disallow'd URL can still be indexed title-only from an inbound link, because
  the crawler never fetches it and therefore never sees the meta. `404.html`
  keeps its `noindex` too. **The indexable set is exactly `_PORTFOLIO_URLS` in
  `api/app.py`** — if you add an apex page, add it there and give it an
  `index, follow` meta, or it will be crawlable but absent from the sitemap.
- Two domain mappings (apex + www) — recreating either triggers 15min–hours of
  cert re-provisioning; check both when debugging cache/cert issues.
- `nginx.conf` at repo root is **dead** post-conversion (Dockerfile no longer
  references it) — kept pending John's OK to delete.
- Firestore reads fail-closed: `/api/me` 503s rather than showing a paying
  customer as unsubscribed; `/api/billing/catalog` degrades to signed-out
  rendering instead.
- **Session-cookie minting needs TWO cloud prerequisites** (found in the field
  2026-07-31 after sign-in "worked" but every league site stayed signed out):
  `identitytoolkit.googleapis.com` enabled on `golf-data-projects` (the calling
  project) AND `roles/firebaseauth.admin` for the runtime SA on `ssa-auth-71d16`.
  Without them `POST /api/session` 500s — and the CLIENT deliberately doesn't
  block sign-in on that failure, so the popup looks successful while the
  parent-domain cookie never exists. Both are in `./deploy.sh bootstrap` now.
  Diagnose via: apex logs "Failed to mint session cookie", league logs
  `/api/session/exchange` → 401. The LEAGUE internal-host mints need the same
  pair and had neither until 2026-11-11 (the bootstrap comment claimed they
  did): each league project now has the API on and its SA holds the
  one-permission custom role `ssaSessionCookieMinter` instead of
  `firebaseauth.admin` (guidelines → the SSO section). The apex SA keeps
  `firebaseauth.admin`; golf-dashboard shares it.
