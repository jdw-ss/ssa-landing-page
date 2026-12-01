"""
Pins on the SSO-signer step of `./deploy.sh bootstrap` (2026-11-11), and on
the inplayLABS sweep scheduler's switch to OIDC (2026-11-30).

The SSO pins are static reads, no gcloud, no network. Ported from nba-dashboard's
tests/test_deploy_script.py (commit 338e082): GET /api/session/exchange mints
its Firebase custom token signed AS the shared signer named in api/auth.py
(`serviceAccountId`), so the runtime SA needs roles/iam.serviceAccountTokenCreator
ON THAT SIGNER, granted fail-loud by deploy.sh. The 2026-08-08 grant was a
one-off over that day's runtime SAs; when nba and nhl moved to dedicated SAs it
silently did not follow, and every exchange with a valid cookie 500'd
("signBlob denied") for weeks, unseen (guidelines → the 2026-11-11 Key Lesson).

The sweep pins run deploy.sh itself against a fake `gcloud` and `curl` on PATH
(no real gcloud is ever invoked, nothing reaches the network): the scheduler
sends a Google-signed OIDC token as a role-less invoker account, the deploy sets
the audience + invoker the app checks and unbinds IPL_SWEEP_TOKEN, and no path
reads the old secret or puts a header on the job (John, 2026-11-30: "Move sweep
to OIDC first", before the pipeline auditor's cloudscheduler.viewer grant).
"""

from __future__ import annotations

import re
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = (ROOT / "deploy.sh").read_text(encoding="utf-8")


def _code(text: str = DEPLOY) -> str:
    """The script minus comment lines — negative assertions must not trip on
    a comment that NAMES the thing they forbid."""
    return "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))


def _var(name: str) -> str:
    m = re.search(rf"^{name}=(\S+)$", DEPLOY, re.M)
    assert m, f"deploy.sh does not define {name}"
    return m.group(1).strip('"')


def _signer_from_auth_py() -> str:
    """The signer api/auth.py passes as serviceAccountId — read from CODE, so a
    commented-out option cannot satisfy the pin."""
    auth = (ROOT / "api" / "auth.py").read_text(encoding="utf-8")
    m = re.search(r'"serviceAccountId":\s*"([^"]+)"', _code(auth))
    assert m, "api/auth.py no longer names a serviceAccountId"
    signer = m.group(1)
    assert signer.endswith("@ssa-auth-71d16.iam.gserviceaccount.com"), signer
    return signer


def _token_creator_grants(text: str) -> list[tuple[str, str]]:
    """(target, block) for every add-iam-policy-binding invocation in `text`
    that grants serviceAccountTokenCreator; a block runs to the first newline
    not continued by a backslash."""
    out = []
    for s in re.finditer(r"add-iam-policy-binding\s+(?:\\\n\s*)?(\S+)", text):
        end = re.search(r"[^\\]\n", text[s.start():])
        block = text[s.start():s.start() + (end.end() if end else len(text))]
        if "serviceAccountTokenCreator" in block:
            out.append((s.group(1), block))
    return out


def _bootstrap() -> str:
    m = re.search(r"cat <<'EOF'\n(.*?)\nEOF\n", DEPLOY, re.S)
    assert m, "deploy.sh no longer prints the bootstrap heredoc"
    return m.group(1)


def test_the_bootstrap_grants_token_creator_on_the_signer_auth_py_signs_as():
    """This repo's deploy.sh grants no IAM role by design (since 2026-11-30 it
    creates one account, the role-less sweep invoker, and binds nothing):
    `./deploy.sh bootstrap` PRINTS the one-time grants. Until 2026-11-11 its step 2 printed
    TokenCreator on the runtime SA ITSELF, which signs nothing auth.py mints
    (it signs AS the shared signer, its serviceAccountId). The printed grant
    must target the signer auth.py names (read from auth.py so the two cannot
    drift), for the SA the LIVE service runs as, and no step may print the
    self-grant."""
    signer = _signer_from_auth_py()
    boot = _code(_bootstrap())
    grants = _token_creator_grants(boot)
    assert len(grants) == 1, grants
    target, block = grants[0]
    assert target == signer, target
    assert "--project=ssa-auth-71d16" in block
    assert '--member="serviceAccount:${SA}"' in block
    assert '--role="roles/iam.serviceAccountTokenCreator"' in block
    assert "--condition=None" in block
    sa = boot.index("SA=$(gcloud run services describe ssa-landing")
    assert "spec.template.spec.serviceAccountName" in boot[sa:boot.index("')\n", sa)]
    assert sa < boot.index(block)


# ── The inplayLABS sweep scheduler: OIDC, no secret (2026-11-30) ────────────

PROJECT = "golf-data-projects"
SWEEP_JOB = "ipl-entitlement-sweep"
SWEEP_URI = "https://sportsbookscienceanalytics.com/partner/inplaylabs/sweep"
INVOKER = f"ipl-sweep-invoker@{PROJECT}.iam.gserviceaccount.com"
SECRET_VALUE = "s3cret-header-value"   # what a leftover header holds in the fake describe

FAKE_GCLOUD = r"""#!/bin/bash
echo "$*" >> "$CALLS"
case "$*" in
  "iam service-accounts describe"*) [ -n "${INVOKER_EXISTS:-}" ] || exit 1 ;;
  "iam service-accounts create"*) [ -z "${FAIL_INVOKER_CREATE:-}" ] || { echo "PERMISSION_DENIED" >&2; exit 1; } ;;
  "run services describe"*"containers[0].image"*) echo "us-east1-docker.pkg.dev/golf-data-projects/cloud-run-source-deploy/ssa-landing@sha256:feed" ;;
  "run services describe"*) echo "FIREBASE_API_KEY" ;;
  "scheduler jobs describe"*"json(httpTarget.headers)"*)
    if [ -n "${HEADER_LEFT:-}" ]; then
      printf '{\n  "httpTarget": {\n    "headers": {\n      "User-Agent": "Google-Cloud-Scheduler",\n      "x-ipl-sweep-token": "%s"\n    }\n  }\n}\n' "$SECRET_VALUE"
    else
      printf '{\n  "httpTarget": {\n    "headers": {\n      "User-Agent": "Google-Cloud-Scheduler"\n    }\n  }\n}\n'
    fi ;;
  "scheduler jobs describe"*"oidcToken"*) printf '%s\t%s\n' "${OIDC_SA}" "${OIDC_AUD}" ;;
  "scheduler jobs describe"*) [ -n "${SWEEP_EXISTS:-}" ] || exit 1 ;;
esac
exit 0
"""


def _exe(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def run_deploy(tmp_path, **env):
    """./deploy.sh (no argument) with a fake gcloud + curl first on PATH; the
    real gcloud lives outside /usr/bin:/bin. Returns (proc, gcloud calls)."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    _exe(bindir / "gcloud", FAKE_GCLOUD)
    _exe(bindir / "curl", "#!/bin/bash\necho 200\n")
    calls = tmp_path / "calls.txt"
    calls.write_text("")
    full = {"PATH": f"{bindir}:/usr/bin:/bin", "HOME": str(tmp_path), "CALLS": str(calls),
            "SECRET_VALUE": SECRET_VALUE, "OIDC_SA": INVOKER, "OIDC_AUD": SWEEP_URI}
    full.update(env)
    proc = subprocess.run(["/bin/bash", str(ROOT / "deploy.sh")], capture_output=True, text=True,
                          env=full, cwd=tmp_path, timeout=60)
    return proc, calls.read_text().splitlines()


def _first(calls, prefix):
    return next(i for i, c in enumerate(calls) if c.startswith(prefix))


def test_an_existing_sweep_job_moves_to_oidc_and_drops_its_header(tmp_path):
    proc, calls = run_deploy(tmp_path, SWEEP_EXISTS="1", INVOKER_EXISTS="1")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    updates = [c for c in calls if c.startswith("scheduler jobs update")]
    assert updates == [
        f"scheduler jobs update http {SWEEP_JOB} --location=us-east1 --project={PROJECT} "
        f"--oidc-service-account-email={INVOKER} --oidc-token-audience={SWEEP_URI} --clear-headers --quiet"]
    assert not any(c.startswith("scheduler jobs create") for c in calls)
    assert not any(c.startswith("iam service-accounts create") for c in calls)
    assert f"✓ {SWEEP_JOB}: OIDC as {INVOKER}, audience {SWEEP_URI}, no x-ipl-sweep-token header" in proc.stdout


def test_a_new_sweep_job_is_created_with_oidc_and_no_header(tmp_path):
    proc, calls = run_deploy(tmp_path, INVOKER_EXISTS="1")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    creates = [c for c in calls if c.startswith("scheduler jobs create")]
    assert creates == [
        f"scheduler jobs create http {SWEEP_JOB} --location=us-east1 --project={PROJECT} "
        f"--schedule=20 4 * * * --time-zone=America/New_York --uri={SWEEP_URI} --http-method=POST "
        f"--oidc-service-account-email={INVOKER} --oidc-token-audience={SWEEP_URI} --quiet"]


@pytest.mark.parametrize("sweep_exists", ["", "1"])
def test_no_path_reads_the_old_secret_or_sends_a_header(tmp_path, sweep_exists):
    proc, calls = run_deploy(tmp_path, SWEEP_EXISTS=sweep_exists, INVOKER_EXISTS="1")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not any(c.startswith("secrets ") for c in calls), calls      # never describes or reads ipl-sweep-token
    assert not any("--headers" in c or "--update-headers" in c or "--remove-headers" in c for c in calls)
    assert not any("ipl-sweep-token" in c for c in calls)
    assert not any("add-iam-policy-binding" in c for c in calls)         # the main path grants no IAM at all


def test_the_deploy_sets_the_apps_audience_and_invoker_and_unbinds_the_secret(tmp_path):
    proc, calls = run_deploy(tmp_path, SWEEP_EXISTS="1", INVOKER_EXISTS="1")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    deploys = [c for c in calls if c.startswith("run deploy")]
    assert deploys == [
        f"run deploy ssa-landing --source=. --region=us-east1 --project={PROJECT} "
        f"--update-env-vars=IPL_SWEEP_AUDIENCE={SWEEP_URI},IPL_SWEEP_INVOKER={INVOKER} "
        f"--remove-secrets=IPL_SWEEP_TOKEN --quiet"]                       # --update-, never --set-env-vars
    assert _first(calls, "run deploy") < _first(calls, "scheduler jobs update")


def test_the_env_the_deploy_sets_is_what_the_route_reads(monkeypatch):
    """The audience the scheduler mints for is the one the route verifies, and
    both name the route's own path."""
    from api import partner
    monkeypatch.setenv("IPL_SWEEP_AUDIENCE", SWEEP_URI)
    monkeypatch.setenv("IPL_SWEEP_INVOKER", INVOKER)
    assert partner.sweep_auth_config() == (SWEEP_URI, INVOKER)
    assert _var("SWEEP_URI") == SWEEP_URI and _var("SWEEP_AUDIENCE") == "${SWEEP_URI}"
    assert _var("SWEEP_INVOKER") == "${SWEEP_INVOKER_NAME}@${PROJECT}.iam.gserviceaccount.com"
    assert _var("SWEEP_INVOKER_NAME") == "ipl-sweep-invoker" and _var("PROJECT") == PROJECT
    app_py = (ROOT / "api" / "app.py").read_text(encoding="utf-8")
    assert '@app.post("/partner/inplaylabs/sweep")' in app_py
    assert SWEEP_URI.endswith("/partner/inplaylabs/sweep")


def test_a_missing_invoker_is_created_before_the_deploy_with_no_role(tmp_path):
    proc, calls = run_deploy(tmp_path, SWEEP_EXISTS="1")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    create = calls[_first(calls, "iam service-accounts create")]
    assert create.startswith(f"iam service-accounts create ipl-sweep-invoker --project={PROJECT} --display-name=")
    assert _first(calls, "iam service-accounts create") < _first(calls, "run deploy")
    assert not any(INVOKER in c and "add-iam-policy-binding" in c for c in calls)


def test_a_failed_invoker_create_stops_before_the_deploy(tmp_path):
    proc, calls = run_deploy(tmp_path, SWEEP_EXISTS="1", FAIL_INVOKER_CREATE="1")
    assert proc.returncode != 0
    assert not any(c.startswith(("run deploy", "scheduler jobs")) for c in calls)


def test_a_header_left_on_the_job_fails_the_deploy_without_printing_it(tmp_path):
    proc, calls = run_deploy(tmp_path, SWEEP_EXISTS="1", INVOKER_EXISTS="1", HEADER_LEFT="1")
    assert proc.returncode == 1
    assert f"ERROR: {SWEEP_JOB} still carries an x-ipl-sweep-token header (value not shown)" in proc.stdout
    assert SECRET_VALUE not in proc.stdout + proc.stderr
    assert not any(c.startswith("scheduler jobs describe") and "oidcToken" in c for c in calls)


@pytest.mark.parametrize("oidc_sa, oidc_aud", [
    ("", ""),                                                              # no OIDC token at all
    (f"golf-data-service-account@{PROJECT}.iam.gserviceaccount.com", SWEEP_URI),
    (INVOKER, "https://sportsbookscienceanalytics.com/"),
])
def test_a_job_that_does_not_send_the_invokers_token_fails_the_deploy(tmp_path, oidc_sa, oidc_aud):
    proc, _ = run_deploy(tmp_path, SWEEP_EXISTS="1", INVOKER_EXISTS="1", OIDC_SA=oidc_sa, OIDC_AUD=oidc_aud)
    assert proc.returncode == 1
    assert f"ERROR: {SWEEP_JOB} does not send an OIDC token as {INVOKER} for {SWEEP_URI}" in proc.stdout


def test_the_header_check_reads_presence_only():
    """The read-back greps the describe output into nothing (`grep -q`); no
    line prints the headers it captured."""
    code = _code()
    assert "grep -qi '\"x-ipl-sweep-token\"' <<< \"${SWEEP_HEADERS}\"" in code
    assert not re.search(r"echo[^\n]*\$\{?SWEEP_HEADERS", code)
