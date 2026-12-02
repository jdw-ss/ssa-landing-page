#!/usr/bin/env bash
# Deploy ssa-landing Cloud Run service (apex + www domains).
# Since 2026-07-30 this is a FastAPI app (auth + billing hub), not static nginx.
# Builds + pushes image to us-east1 Artifact Registry, deploys to us-east1.
# IMPORTANT: --region=us-east1 must be explicit. See ANALYTICS_PROJECT_GUIDELINES.md.
#
#   ./deploy.sh            — deploy + validate + the inplayLABS sweep scheduler
#                            (OIDC, read back fail-loud) + health check
#   ./deploy.sh bootstrap  — PRINT the one-time setup steps for the paywall
#                            (Firestore, IAM, Firebase domains, Stripe). Nothing
#                            is executed; run the steps deliberately.

set -euo pipefail

PROJECT=golf-data-projects
REGION=us-east1
SERVICE=ssa-landing
AUTH_PROJECT=ssa-auth-71d16
# inplayLABS partner sweep (ADR-0002). Since 2026-11-30 Cloud Scheduler calls
# it with a Google-signed OIDC ID token minted AS SWEEP_INVOKER, an account
# that holds no role, for the audience SWEEP_AUDIENCE (the sweep URL). The app
# reads both from the env this script sets on the same deploy, so the token
# and the check cannot drift. No secret lives in the scheduler job.
SWEEP_JOB=ipl-entitlement-sweep
SWEEP_URI="https://sportsbookscienceanalytics.com/partner/inplaylabs/sweep"
SWEEP_AUDIENCE="${SWEEP_URI}"
SWEEP_INVOKER_NAME=ipl-sweep-invoker
SWEEP_INVOKER="${SWEEP_INVOKER_NAME}@${PROJECT}.iam.gserviceaccount.com"

if [[ "${1:-}" == "bootstrap" ]]; then
  cat <<'EOF'
── One-time paywall bootstrap (run each step deliberately) ─────────────────────

1. Firestore for entitlements (shared auth project, us-east1):
   gcloud firestore databases create --project=ssa-auth-71d16 --location=us-east1

2. Runtime SA needs Firestore access on ssa-auth-71d16, TokenCreator ON THE
   SHARED SSO SIGNER, AND session-cookie minting rights (the 2026-07-31 field
   lesson: without the last two lines, POST /api/session 500s and sign-in
   looks fine client-side while every league site stays signed out):
   SA=$(gcloud run services describe ssa-landing --region=us-east1 \
        --project=golf-data-projects \
        --format='value(spec.template.spec.serviceAccountName)')
   gcloud projects add-iam-policy-binding ssa-auth-71d16 \
     --member="serviceAccount:${SA}" --role="roles/datastore.user"
   # GET /api/session/exchange signs its custom token AS the shared signer
   # (api/auth.py's serviceAccountId), so the grant goes ON THE SIGNER.
   # TokenCreator on ${SA} itself (this step's advice until 2026-11-11) signs
   # nothing auth.py mints. A runtime-SA change drops this grant (nba and nhl
   # 500'd every exchange for weeks, 2026-11-11): re-run it for any new SA.
   # Today ${SA} is golf-data-projects' default compute SA, which
   # golf-dashboard also runs as; golf's deploy.sh re-grants it fail-loud.
   gcloud iam service-accounts add-iam-policy-binding \
     ssa-session-signer@ssa-auth-71d16.iam.gserviceaccount.com \
     --project=ssa-auth-71d16 --member="serviceAccount:${SA}" \
     --role="roles/iam.serviceAccountTokenCreator" --condition=None
   # create_session_cookie calls the Identity Toolkit API: it must be ENABLED
   # on the CALLING project (the SA's home project), and the SA needs
   # firebaseauth.users.createSession on the auth project. The apex holds it
   # through firebaseauth.admin (2026-07-31). This line used to claim it
   # "mirrors what every league runtime SA already has": NO league had either
   # until 2026-11-11, when each got the API plus the one-permission custom
   # role ssaSessionCookieMinter (guidelines → the SSO section):
   gcloud services enable identitytoolkit.googleapis.com --project=golf-data-projects
   gcloud projects add-iam-policy-binding ssa-auth-71d16 \
     --member="serviceAccount:${SA}" --role="roles/firebaseauth.admin"

3. Firebase (Console/API, per soccer-hub CLAUDE.md gotchas):
   - authorizedDomains += sportsbookscienceanalytics.com AND www.… (GET current
     list first, PATCH the MERGED list — it's a full replace).
   - OAuth Web client (ssa-auth-71d16) Authorized redirect URIs +=
     https://sportsbookscienceanalytics.com/__/auth/handler
   - Set FIREBASE_API_KEY / FIREBASE_APP_ID envs on the service (copy from any
     league service: gcloud run services describe cfl-dashboard …)

4. Service env vars (first deploy only — they persist afterwards):
   ⚠ ALWAYS --update-env-vars, NEVER --set-env-vars. --set-env-vars REPLACES the
     whole env set, so step 5 below would delete everything this step just wrote
     and customer sign-in would break with no error anywhere.
   gcloud run services update ssa-landing --region=us-east1 --project=golf-data-projects \
     --update-env-vars=FIREBASE_PROJECT_ID=ssa-auth-71d16,FIREBASE_AUTH_DOMAIN=sportsbookscienceanalytics.com,FIREBASE_API_KEY=…,FIREBASE_APP_ID=…,FIRESTORE_PROJECT_ID=ssa-auth-71d16,PUBLIC_BASE_URL=https://sportsbookscienceanalytics.com

5. Stripe go-live (NOTHING exists in live mode until this):
   a. Put the LIVE secret key in Secret Manager — John pastes it himself, once:
        printf '%s' 'sk_live_PASTE_ME' | gcloud secrets create stripe-secret-key \
          --replication-policy=automatic --project=golf-data-projects --data-file=-
      (secret already exists? `gcloud secrets versions add` instead of `create`.)
      Prefer a RESTRICTED key (rk_live_…) scoped to: Customers, Checkout
      Sessions, Subscriptions, Invoices, Billing Portal, Prices/Products,
      Coupons/Promotion Codes, Webhook Endpoints (write for bootstrap; the
      running service itself never writes products/webhooks).
   b. Run the live bootstrap (idempotent, safe to re-run). It mints the 8
      Products × 2 Prices (monthly + 6-month) at the amounts in
      api/entitlements.py::LAUNCH_PRICE_CENTS, the Friends & Family 100%
      coupon + single-use codes, the webhook endpoint (signing secret goes
      STRAIGHT into Secret Manager, never printed), and the Customer Portal
      configuration (cancel at period end; no portal-side plan switches):
        STRIPE_SECRET_KEY="$(gcloud secrets versions access latest \
            --secret=stripe-secret-key --project=golf-data-projects)" \
          python3 -m scripts.stripe_bootstrap_live
   c. Bind both secrets and set the env lines the script printed (16×
      STRIPE_PRICE_* + STRIPE_PORTAL_CONFIG \
    IPL_JWKS_URL IPL_ISSUER IPL_TOOL_MAP; ./deploy.sh sets the sweep's own
    IPL_SWEEP_AUDIENCE + IPL_SWEEP_INVOKER on every deploy):
      ⚠ --update-env-vars here too (see step 4) or this WIPES the Firebase vars.
      gcloud run services update ssa-landing --region=us-east1 --project=golf-data-projects \
        --set-secrets=STRIPE_SECRET_KEY=stripe-secret-key:latest,STRIPE_WEBHOOK_SECRET=stripe-webhook-secret:latest \
        --update-env-vars=STRIPE_PRICE_SPORT_CFL=price_…,…,STRIPE_PORTAL_CONFIG=bpc_…
   - CHANGING A PRICE LATER: Stripe Prices are immutable, so a new amount means a
     NEW price id while existing subscriptions keep the old one. PREPEND the new
     id, keep the old — STRIPE_PRICE_<SKU> (and …_6MO) accepts a comma-separated
     list and the first entry is what new checkouts use. ⚠ gcloud splits
     --update-env-vars on commas, so a list value NEEDS the delimiter override:
       --update-env-vars=^:^STRIPE_PRICE_SPORT_NCAAF=price_NEW,price_OLD
     Dropping the old id makes the next webhook for a legacy customer refuse to
     write (500, Stripe retries) rather than silently revoking them.
   - MORE FRIEND CODES: re-run the bootstrap — it tops the pool of unredeemed
     single-use codes back up to ten and prints the full list with states.
EOF
  exit 0
fi

echo "── inplayLABS sweep invoker ${SWEEP_INVOKER} (OIDC identity, no roles) ──"
# Cloud Scheduler mints the sweep's ID token AS this account: its service
# agent holds roles/cloudscheduler.serviceAgent on the project, which carries
# iam.serviceAccounts.getOpenIdToken (checked 2026-11-30). The account needs
# no role of its own and this script grants it none; the app only checks the
# token's email. Created before the deploy, so a missing permission stops the
# script before a revision that refuses the old shared secret goes live.
if gcloud iam service-accounts describe "${SWEEP_INVOKER}" --project="${PROJECT}" >/dev/null 2>&1; then
  echo "  ✓ exists"
else
  gcloud iam service-accounts create "${SWEEP_INVOKER_NAME}" --project="${PROJECT}" \
    --display-name="inplayLABS sweep invoker (OIDC identity for ${SWEEP_JOB}; no roles)"
  echo "  ✓ created"
fi

echo
echo "── Deploying ${SERVICE} from source to ${REGION} ──"
# --update-env-vars, NEVER --set-env-vars (bootstrap step 4): the sweep's
# audience and invoker join the existing env. --remove-secrets drops the
# retired IPL_SWEEP_TOKEN binding (a no-op once it is gone). The Secret
# Manager secret ipl-sweep-token itself was deleted 2026-12-02 (John:
# "Delete the token if it's not needed"); nothing here reads it.
gcloud run deploy "${SERVICE}" \
  --source=. \
  --region="${REGION}" \
  --project="${PROJECT}" \
  --update-env-vars="IPL_SWEEP_AUDIENCE=${SWEEP_AUDIENCE},IPL_SWEEP_INVOKER=${SWEEP_INVOKER}" \
  --remove-secrets=IPL_SWEEP_TOKEN \
  --quiet

echo
echo "── Verify image landed in ${REGION} Artifact Registry ──"
IMAGE=$(gcloud run services describe "${SERVICE}" \
  --region="${REGION}" \
  --project="${PROJECT}" \
  --format='value(spec.template.spec.containers[0].image)')
echo "  image: ${IMAGE}"

if [[ "${IMAGE}" != us-east1-docker.pkg.dev/* ]]; then
  echo "❌ ERROR: image is NOT in us-east1 AR. Check gcloud config."
  exit 1
fi
echo "✓ Image in correct region."

echo
echo "── Config sanity (warn-only) ──"
ENVS=$(gcloud run services describe "${SERVICE}" --region="${REGION}" --project="${PROJECT}" \
  --format='value(spec.template.spec.containers[0].env)')
# The STRIPE_PRICE_* vars are checked too: a --set-env-vars anywhere in the
# runbook drops them, and the next webhook per customer then hits an
# unresolvable price. That now refuses to write (500 + Stripe retry) instead of
# silently revoking, but the deploy should still say so out loud.
for key in FIREBASE_API_KEY FIREBASE_PROJECT_ID FIREBASE_AUTH_DOMAIN FIREBASE_APP_ID \
           FIRESTORE_PROJECT_ID PUBLIC_BASE_URL STRIPE_SECRET_KEY STRIPE_WEBHOOK_SECRET \
           STRIPE_PORTAL_CONFIG \
           STRIPE_PRICE_SPORT_CFL STRIPE_PRICE_SPORT_NCAAF STRIPE_PRICE_SPORT_NFL \
           STRIPE_PRICE_SPORT_GOLF STRIPE_PRICE_SPORT_NBA STRIPE_PRICE_SPORT_NHL \
           STRIPE_PRICE_BUNDLE_FOOTBALL STRIPE_PRICE_ALL_ACCESS \
           STRIPE_PRICE_SPORT_CFL_6MO STRIPE_PRICE_SPORT_NCAAF_6MO STRIPE_PRICE_SPORT_NFL_6MO \
           STRIPE_PRICE_SPORT_GOLF_6MO STRIPE_PRICE_SPORT_NBA_6MO STRIPE_PRICE_SPORT_NHL_6MO \
           STRIPE_PRICE_BUNDLE_FOOTBALL_6MO STRIPE_PRICE_ALL_ACCESS_6MO; do
  # exact-name match: a substring test let a missing STRIPE_PRICE_SPORT_NBA hide
  # behind its _6MO sibling (review 2026-10-14)
  if ! printf '%s' "${ENVS}" | grep -o '[A-Z][A-Z0-9_]*' | grep -qx "${key}"; then
    echo "  ⚠ ${key} not set on the service — sign-in/billing degraded. See ./deploy.sh bootstrap"
  fi
done

echo
echo "── Ensure the inplayLABS sweep scheduler (ADR-0002): OIDC, no secret ──"
# Prunes lapsed partner entitlements daily. Describe-else-create so a
# hand-tuned cadence survives deploys (portfolio rule since the CFL
# scheduler was found living only in the console, 2026-08-25): the update
# sets only the auth token and the headers. Until 2026-11-30 the job sent the
# ipl-sweep-token secret in a plaintext x-ipl-sweep-token header, and
# cloudscheduler.viewer on this project shows every job's headers to every
# holder (the pipeline auditor's C13 grant, ssa-pipeline-audit ADR-0008).
# --clear-headers, not --remove-headers=x-ipl-sweep-token: in gcloud 587 the
# update hook crashes on --remove-headers alone (TypeError on a None dict,
# before any API call). The job's only other header, User-Agent, is Cloud
# Scheduler's own and is sent regardless.
if gcloud scheduler jobs describe "${SWEEP_JOB}" --location="${REGION}" --project="${PROJECT}" >/dev/null 2>&1; then
  gcloud scheduler jobs update http "${SWEEP_JOB}" \
    --location="${REGION}" --project="${PROJECT}" \
    --oidc-service-account-email="${SWEEP_INVOKER}" \
    --oidc-token-audience="${SWEEP_AUDIENCE}" \
    --clear-headers \
    --quiet
  echo "  ✓ sweep scheduler updated: OIDC, headers cleared (cadence left as-is)"
else
  gcloud scheduler jobs create http "${SWEEP_JOB}" \
    --location="${REGION}" --project="${PROJECT}" \
    --schedule="20 4 * * *" --time-zone="America/New_York" \
    --uri="${SWEEP_URI}" \
    --http-method=POST \
    --oidc-service-account-email="${SWEEP_INVOKER}" \
    --oidc-token-audience="${SWEEP_AUDIENCE}" \
    --quiet
  echo "  ✓ sweep scheduler created (daily 4:20 AM ET, OIDC)"
fi
# Read it back, fail-loud. Header presence only: never print a header value.
# ssa-pipeline-audit's deploy.sh refuses its cloudscheduler.viewer grant while
# that header is on the job, so this repo deploys first.
if ! SWEEP_HEADERS="$(gcloud scheduler jobs describe "${SWEEP_JOB}" --location="${REGION}" \
    --project="${PROJECT}" --format='json(httpTarget.headers)')"; then
  echo "ERROR: could not read ${SWEEP_JOB} back."
  exit 1
fi
if grep -qi '"x-ipl-sweep-token"' <<< "${SWEEP_HEADERS}"; then
  echo "ERROR: ${SWEEP_JOB} still carries an x-ipl-sweep-token header (value not shown). Clear it:"
  echo "  gcloud scheduler jobs update http ${SWEEP_JOB} --location=${REGION} --project=${PROJECT} --clear-headers"
  exit 1
fi
if ! SWEEP_OIDC="$(gcloud scheduler jobs describe "${SWEEP_JOB}" --location="${REGION}" --project="${PROJECT}" \
    --format='value(httpTarget.oidcToken.serviceAccountEmail,httpTarget.oidcToken.audience)')"; then
  echo "ERROR: could not read ${SWEEP_JOB}'s auth token back."
  exit 1
fi
if [[ "${SWEEP_OIDC}" != "${SWEEP_INVOKER}"$'\t'"${SWEEP_AUDIENCE}" ]]; then
  echo "ERROR: ${SWEEP_JOB} does not send an OIDC token as ${SWEEP_INVOKER} for ${SWEEP_AUDIENCE}"
  echo "       (it reads: '${SWEEP_OIDC//$'\t'/ | }'). The sweep route would refuse every run."
  exit 1
fi
echo "  ✓ ${SWEEP_JOB}: OIDC as ${SWEEP_INVOKER}, audience ${SWEEP_AUDIENCE}, no x-ipl-sweep-token header"
echo

echo "── Health check (apex + www + API) ──"
# -L: www 301s to the apex by design (SEO canonical host, 2026-08-13) — follow
# the redirect so the check still validates end-to-end content delivery.
for url in "https://sportsbookscienceanalytics.com" "https://www.sportsbookscienceanalytics.com" "https://sportsbookscienceanalytics.com/api/health"; do
  CODE=$(curl -s -o /dev/null -w "%{http_code}" -L "${url}")
  echo "  ${url} → HTTP ${CODE}"
done
