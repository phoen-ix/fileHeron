"""Behavioural tests for scripts/deploy.sh and scripts/rollback.sh.

These two scripts decide what code runs in production and what a rollback
returns to, and until 2026-08-23 neither had a single test. Both carried a
defect that made them do the opposite of what their own header promised, and
both were found by hand while updating the reference host:

* **deploy.sh ignored `FH_TAG` from the environment.** It sourced `.env` with
  `set -o allexport` *after* the caller's environment, unconditionally, so
  `FH_TAG=v2.15.0 scripts/deploy.sh` deployed whatever `.env` already said and
  reported success. A deploy tool that silently deploys the wrong version is
  worse than one that fails.
* **deploy.sh's source-build fallback overwrote published images.** Any
  non-zero `docker pull` dropped it into building the working tree and tagging
  it `ghcr.io/<owner>/fileheron-<svc>:$FH_TAG` - so one flaky pull replaced a
  real release with local code wearing its name, and destroyed the only local
  image a rollback could return to.
* **rollback.sh preflighted five images and rolled back four.** The fifth,
  `updater-executor`, is never left on a host by a normal update (the shim
  pulls it per run and `docker run --rm` takes the container with it), so the
  preflight `exit 2`'d and rolled back nothing - the emergency path was
  unavailable exactly when it was needed.

The tests run the REAL scripts against a fake `docker` on PATH that records
invocations, in a throwaway tree. Nothing touches a real daemon, a real
registry, or the live stack.

Verified to discriminate: run against the pre-fix scripts, four of the original
eight fail and four pass, and the four that pass are the deliberate controls.
(This paragraph first claimed five and three; it was measured afterwards and was
wrong - the kind of unverified record this repo keeps having to correct.)

An adversarial review of the first version of the fix then found three more
defects, all covered below: `latest` - the shipped default and, because it is
exempt from pruning, often the only local rollback anchor - was not treated as a
published tag; the new short-circuit made the source-build fallback fire only
once, so a `local-*` hotpatch silently shipped the previous build forever; and an
empty `docker images` aborted both scripts under `set -o pipefail`.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[3]
_SCRIPTS = _ROOT / "scripts"
_SERVICES = ("backend", "worker", "frontend", "updater-shim")

_FAKE_DOCKER = """#!/usr/bin/env bash
# Records every invocation to $FAKE_LOG. Behaviour knobs:
#   FAKE_PULL_FAILS=1     -> `docker compose pull` and `docker pull` exit 1
#   FAKE_PRESENT="a b"    -> refs that `docker image inspect` resolves
#   FAKE_NO_IMAGES=1      -> `docker images` prints nothing (exit 0), which is
#                            what real docker does for a repo with no local
#                            images - the case that tripped `pipefail`
#   FAKE_RUNNING=vX.Y.Z   -> the version label of the running backend
#   FAKE_LATEST=vX.Y.Z    -> the version label of an image pulled as :latest
#   FAKE_ARCH=arm64       -> the daemon's architecture (default amd64)
#   FAKE_DB_DATA=/path    -> where the project's database container keeps its
#                            data (unset: no such container)
# `docker run ... sh -c SCRIPT ARGS` runs SCRIPT - the signature verifier -
# with this directory's fake cosign on PATH, so the scripts' own verifier is
# what is tested.
if [ "$1" = run ]; then
  shift
  while [ "$#" -gt 0 ] && [ "$1" != sh ]; do shift; done
  if [ "$#" -lt 3 ] || [ "$2" != -c ]; then echo "run other" >> "$FAKE_LOG"; exit 0; fi
  script=$3
  shift 3
  echo "run verifier $*" >> "$FAKE_LOG"
  exec sh -c "$script" "$@"
fi
echo "$*" >> "$FAKE_LOG"
case "$1 $2" in
  "compose pull")
      [ "${FAKE_PULL_FAILS:-0}" = "1" ] && { echo "fake: pull failed" >&2; exit 1; }; exit 0 ;;
  "compose up") exit 0 ;;
  "compose logs") exit 0 ;;
  "image inspect")
      [ "$3" = "--format" ] && { echo "${FAKE_LATEST:-v7.7.7}"; exit 0; }
      for p in ${FAKE_PRESENT:-}; do [ "$p" = "$3" ] && exit 0; done; exit 1 ;;
esac
case "$1" in
  version) echo "${FAKE_ARCH:-amd64}"; exit 0 ;;
  inspect)
      case "$*" in
        */var/lib/mysql*) [ -z "${FAKE_DB_DATA:-}" ] || echo "$FAKE_DB_DATA" ;;
        *image.version*) [ -n "${FAKE_RUNNING:-}" ] || exit 1; echo "$FAKE_RUNNING" ;;
        *) echo healthy ;;
      esac
      exit 0 ;;
  pull)
      [ "${FAKE_PULL_FAILS:-0}" = "1" ] && { echo "fake: pull failed" >&2; exit 1; }; exit 0 ;;
  build|tag|rmi) exit 0 ;;
  # Must emit rows: deploy.sh's prune pipes through grep under `set -o
  # pipefail`, and an empty grep exits 1 and would abort the script.
  images)
      [ "${FAKE_NO_IMAGES:-0}" = "1" ] && exit 0
      printf 'v0.9.0 2026-01-01 00:00:00 +0000 UTC\\nlatest 2026-01-01 00:00:00 +0000 UTC\\n'; exit 0 ;;
esac
exit 0
"""

# Answers like the real `cosign verify` (3.1) for an image the release workflow
# of <owner>/fileHeron signed - <owner> from the ref - for the tag it is pulled
# as, or for FAKE_LATEST when pulled as :latest. Like the real one it applies
# EVERY certificate option to the one signature, and its answer carries the
# digest and an empty `optional`: the certificate's subject is not in it, which
# is where these scripts read the release from until cosign stopped printing it
# and every signed image was refused. Its digest is the sha256 of the
# repository name (_digest below). Knobs:
#   FAKE_UNSIGNED="repo ..."       -> no signature at all on these
#   FAKE_SIGNED_FOR="repo=vX ..."  -> their signature names vX: an older signed
#                                     image re-tagged as the one asked for
_FAKE_COSIGN = """#!/usr/bin/env bash
echo "cosign $*" >> "$FAKE_LOG"
if [ "$1 $2 $3" != "verify --certificate-oidc-issuer https://token.actions.githubusercontent.com" ]; then
  echo "fake cosign: unexpected arguments $*" >&2; exit 2
fi
shift 3
identity= identity_re= workflow_ref=
while [ "$#" -gt 1 ]; do
  case "$1" in
    --certificate-identity) identity=$2 ;;
    --certificate-identity-regexp) identity_re=$2 ;;
    --certificate-github-workflow-ref) workflow_ref=$2 ;;
    *) echo "fake cosign: unexpected option $1" >&2; exit 2 ;;
  esac
  shift 2
done
ref=$1
repo=${ref%:*} tag=${ref##*:}
for r in ${FAKE_UNSIGNED:-}; do
  [ "$r" = "$repo" ] && { echo "Error: no signatures found" >&2; exit 1; }
done
release=$tag
[ "$tag" = latest ] && release=${FAKE_LATEST:-v7.7.7}
for pair in ${FAKE_SIGNED_FOR:-}; do
  [ "${pair%%=*}" = "$repo" ] && release=${pair#*=}
done
owner=${repo#ghcr.io/}
owner=${owner%%/*}
subject="https://github.com/$owner/fileHeron/.github/workflows/server-release.yml@refs/tags/$release"
if [ -z "$identity$identity_re" ]; then
  echo "Error: --certificate-identity or --certificate-identity-regexp is required" >&2; exit 1
fi
if [ -n "$identity" ] && [ "$identity" != "$subject" ]; then
  echo "Error: no matching CertificateIdentity found, expected SAN value \"$identity\", got \"$subject\"" >&2; exit 1
fi
if [ -n "$identity_re" ] && ! printf '%s\n' "$subject" | grep -qE -- "$identity_re"; then
  echo "Error: no matching CertificateIdentity found, got \"$subject\"" >&2; exit 1
fi
if [ -n "$workflow_ref" ] && [ "$workflow_ref" != "refs/tags/$release" ]; then
  echo "Error: expected GithubWorkflowRef to be \"$workflow_ref\", got \"refs/tags/$release\"" >&2; exit 1
fi
digest=$(printf %s "$repo" | sha256sum | cut -c1-64)
printf '[{"critical":{"image":{"docker-manifest-digest":"sha256:%s"}},"optional":{}}]\n' "$digest"
"""

# The registry, as the verifier asks it which release `:latest` is: the
# anonymous pull token, the manifest (an image index when FAKE_LATEST_INDEX=1,
# as buildx pushes one), then the image config with its version label -
# FAKE_LATEST, or none at all for FAKE_LATEST=none. FAKE_REGISTRY_DOWN=1 -> no
# answer, as on a host that cannot reach ghcr.io.
_FAKE_WGET = """#!/usr/bin/env bash
url=${!#}
echo "wget $url" >> "$FAKE_LOG"
if [ "${FAKE_REGISTRY_DOWN:-0}" = 1 ]; then echo "wget: bad address 'ghcr.io'" >&2; exit 1; fi
child=sha256:$(printf '%064d' 1) config=sha256:$(printf '%064d' 2)
case "$url" in
  https://ghcr.io/token\\?service=ghcr.io\\&scope=repository:*:pull) echo '{"token":"anonymous"}' ;;
  https://ghcr.io/v2/*/manifests/latest)
      if [ "${FAKE_LATEST_INDEX:-0}" = 1 ]; then
        printf '{"manifests":[{"digest":"sha256:%064d","platform":{"os":"unknown","architecture":"unknown"}},' 9
        printf '{"digest":"%s","platform":{"os":"linux","architecture":"amd64"}}]}\\n' "$child"
      else
        printf '{"config":{"digest":"%s"}}\\n' "$config"
      fi ;;
  https://ghcr.io/v2/*/manifests/"$child") printf '{"config":{"digest":"%s"}}\\n' "$config" ;;
  https://ghcr.io/v2/*/blobs/"$config")
      if [ "${FAKE_LATEST:-v7.7.7}" = none ]; then echo '{"config":{"Labels":{}}}'
      else printf '{"config":{"Labels":{"org.opencontainers.image.version":"%s"}}}\\n' "${FAKE_LATEST:-v7.7.7}"; fi ;;
  *) echo "fake wget: unexpected url $url" >&2; exit 1 ;;
esac
"""

_FAKE_GIT = """#!/usr/bin/env bash
[ "$1" = "rev-parse" ] && { echo deadbeefcafe; exit 0; }
exit 0
"""


def _digest(repo: str) -> str:
    import hashlib

    return "sha256:" + hashlib.sha256(repo.encode()).hexdigest()


def _images(tag: str, services: tuple[str, ...] = _SERVICES, owner: str = "phoen-ix") -> str:
    """The refs `docker image inspect` finds for images present locally: each
    by its tag and by the digest the fake cosign verifies for it."""
    repos = [f"ghcr.io/{owner}/fileheron-{s}" for s in services]
    return " ".join(f"{r}:{tag} {r}@{_digest(r)}" for r in repos)


@pytest.fixture
def harness(tmp_path: Path):
    binp = tmp_path / "bin"
    binp.mkdir()
    (binp / "docker").write_text(_FAKE_DOCKER)
    (binp / "cosign").write_text(_FAKE_COSIGN)
    (binp / "wget").write_text(_FAKE_WGET)
    (binp / "git").write_text(_FAKE_GIT)
    for f in binp.iterdir():
        f.chmod(0o755)
    tree = tmp_path / "tree"
    (tree / "scripts").mkdir(parents=True)
    for name in ("deploy.sh", "rollback.sh"):
        shutil.copy(_SCRIPTS / name, tree / "scripts" / name)
    # Both source their shared definitions and health wait from here.
    shutil.copytree(_SCRIPTS / "lib", tree / "scripts" / "lib")
    log = tmp_path / "log"

    def run(script: str, *args: str, **env: str):
        # rollback.sh REWRITES .env (it pins FH_TAG there on purpose), so each
        # run starts from a known one or the cases poison each other.
        dotenv = "OTHER=x\n" if env.pop("FAKE_NO_FH_TAG", None) else "FH_TAG=v1.0.0\nOTHER=x\n"
        (tree / ".env").write_text(dotenv + env.pop("FAKE_DOTENV_EXTRA", ""))
        log.write_text("")
        e = {
            **os.environ,
            "PATH": f"{binp}:{os.environ['PATH']}",
            "FAKE_LOG": str(log),
        }
        for name in (
            "FH_TAG",
            "GHCR_OWNER",
            "SHIM_REQUIRE_SIGNATURE",
            "SHIM_SIGNER_IDENTITY_RE",
            "COMPOSE_PROJECT_NAME",
        ):
            e.pop(name, None)
        e.update(env)
        # S603/S607: argv is an absolute bash resolved here plus a path built
        # from this file's own constants - no untrusted input reaches it. Same
        # shape as tests/test_promote_user_script.py.
        bash = shutil.which("bash")
        assert bash, "bash is required to exercise the deploy scripts"
        p = subprocess.run(  # noqa: S603
            [bash, str(tree / "scripts" / script), *args],
            capture_output=True,
            text=True,
            env=e,
            timeout=120,
        )
        return p.returncode, p.stdout + p.stderr, log.read_text()

    return run


# --- deploy.sh: the environment must beat .env -------------------------------


def test_caller_fh_tag_beats_dotenv(harness) -> None:
    """`FH_TAG=x scripts/deploy.sh` must deploy x, not what .env says.

    This is docker compose's own precedence and what deploy.sh's header has
    always claimed. Sourcing .env with allexport silently reversed it.
    """
    rc, out, _ = harness("deploy.sh", FH_TAG="v9.9.9", FAKE_PRESENT=_images("v9.9.9"))
    assert "target tag: v9.9.9" in out, out
    assert rc == 0, out


def test_dotenv_is_still_used_when_the_environment_says_nothing(harness) -> None:
    """Control: the fix must not break the ordinary path."""
    rc, out, _ = harness("deploy.sh", FAKE_PRESENT=_images("v1.0.0"))
    assert "target tag: v1.0.0" in out, out
    assert rc == 0, out


# --- deploy.sh: the fallback must not overwrite a published release ----------


def test_failed_pull_with_images_already_local_does_not_rebuild(harness) -> None:
    """Retrying a deploy of a tag you already have must not build anything."""
    rc, out, log = harness("deploy.sh", FH_TAG="v2.0.0", FAKE_PULL_FAILS="1", FAKE_PRESENT=_images("v2.0.0"))
    assert rc == 0, out
    assert "build " not in log, f"rebuilt despite having the images:\n{log}"


def test_failed_pull_of_a_release_tag_refuses_to_build(harness) -> None:
    """The one that destroyed the rollback anchor.

    A source build is not the release it would be tagged as, and tagging it so
    overwrites the published image locally. Fail loudly instead.
    """
    rc, out, log = harness("deploy.sh", FH_TAG="v3.0.0", FAKE_PULL_FAILS="1", FAKE_PRESENT="")
    assert rc == 3, f"expected refusal (exit 3), got {rc}:\n{out}"
    assert "build " not in log, f"built a release tag from source:\n{log}"


def test_bootstrap_build_still_works_for_a_non_release_tag(harness) -> None:
    """Control: the fallback exists to bootstrap a host, and must survive."""
    rc, out, log = harness("deploy.sh", FH_TAG="local-deadbeef", FAKE_PULL_FAILS="1", FAKE_PRESENT="")
    assert rc == 0, out
    assert "build " in log, f"bootstrap path no longer builds:\n{out}"
    # Assert the TAG, not just that a build happened: pre-fix this same control
    # passed while building `…:v1.0.0`, the clobbered .env tag, which is bug #1
    # wearing a green test.
    assert "fileheron-backend:local-deadbeef" in log, (
        f"built under the wrong tag - .env clobbered the caller again:\n{log}"
    )


# --- rollback.sh: preflight only what it actually rolls ----------------------


def test_absent_updater_executor_does_not_block_a_rollback(harness) -> None:
    """Absent is the NORMAL state for that image; it must never block."""
    rc, out, log = harness("rollback.sh", "v1.2.3", FAKE_PRESENT=_images("v1.2.3"))
    assert rc == 0, f"rollback refused with only the executor missing:\n{out}"
    assert "compose up -d" in log, f"nothing was rolled:\n{log}"
    assert "not local" in out, "should say the executor is absent, as a note"


def test_a_missing_service_image_still_blocks_the_rollback(harness) -> None:
    """Control: the preflight must still refuse when it genuinely cannot roll."""
    rc, out, log = harness("rollback.sh", "v1.2.3", FAKE_PRESENT="ghcr.io/phoen-ix/fileheron-backend:v1.2.3")
    assert rc == 2, f"expected exit 2, got {rc}:\n{out}"
    assert "compose up -d" not in log, f"rolled despite a missing image:\n{log}"


@pytest.mark.parametrize(
    ("script", "args", "env"),
    [("rollback.sh", ("v1.2.3",), {}), ("deploy.sh", (), {"FH_TAG": "v1.2.3", "FAKE_PULL_FAILS": "1"})],
)
def test_a_forks_owner_in_dotenv_is_the_owner_whose_images_are_checked(harness, script, args, env) -> None:
    """A fork sets GHCR_OWNER in .env (operator guide), and compose runs
    ghcr.io/${GHCR_OWNER}/... (I1-04). rollback.sh sourced release-common.sh,
    which fixes REPO_OWNER, BEFORE .env: on a fork it looked for upstream's
    images, found none and exited 2, so the manual rollback did not work there."""
    acme = _images("v1.2.3", owner="acme")
    rc, out, log = harness(script, *args, FAKE_DOTENV_EXTRA="GHCR_OWNER=acme\n", FAKE_PRESENT=acme, **env)
    assert rc == 0, out
    inspected = [line.split()[2] for line in log.splitlines() if line.startswith("image inspect ")]
    assert inspected and all(ref.startswith("ghcr.io/acme/") for ref in inspected), inspected


# --- the derivation that stops the two lists drifting again ------------------


def test_the_image_list_derives_from_the_service_list(harness) -> None:
    """`fileheron-<service>` must match what docker-compose.yml actually runs.

    Both scripts now derive their image names from SERVICES instead of keeping
    a second hand-written list. That derivation is only safe while the naming
    holds, so pin it against compose rather than assuming.
    """
    compose = (_ROOT / "docker-compose.yml").read_text()
    for svc in _SERVICES:
        assert f"ghcr.io/${{GHCR_OWNER:-phoen-ix}}/fileheron-{svc}:" in compose, (
            f"service {svc} does not run image fileheron-{svc}; the derivation in deploy.sh/rollback.sh no longer holds"
        )


# --- the three defects the adversarial review found in the first fix ---------


def test_latest_is_treated_as_a_published_tag(harness) -> None:
    """`latest` is CI-maintained, is the shipped default, and is exempt from the
    prune - so on a stock self-host it is the ONLY local rollback anchor.

    The first version of the guard matched `^v\\d+\\.\\d+\\.\\d+$` only, so a
    flaky pull under the default configuration still built the working tree over
    published images and exited 0.
    """
    rc, out, log = harness("deploy.sh", FH_TAG="latest", FAKE_PULL_FAILS="1", FAKE_PRESENT="")
    assert rc == 3, f"expected refusal for :latest, got {rc}:\n{out}"
    assert "build " not in log, f"built over the :latest anchor:\n{log}"


def test_latest_proceeds_when_every_image_is_already_local(harness) -> None:
    """Control: a registry blip on :latest with the images present is fine."""
    rc, out, log = harness("deploy.sh", FH_TAG="latest", FAKE_PULL_FAILS="1", FAKE_PRESENT=_images("latest"))
    assert rc == 0, out
    assert "build " not in log, log


# Both paths: with signatures checked (the default) every image must be local at
# its verified digest; with SHIM_REQUIRE_SIGNATURE=false, `HAVE_ALL` at the tag.
_BOTH_PATHS = pytest.mark.parametrize(
    "signatures", [{}, {"SHIM_REQUIRE_SIGNATURE": "false"}], ids=["signed", "unsigned"]
)


@_BOTH_PATHS
def test_a_published_tag_with_only_some_images_local_refuses(harness, signatures) -> None:
    """A partial pull must not roll a mixed-version stack.

    `HAVE_ALL` requires all four at the target tag; three-of-four is a refusal,
    not a deploy.
    """
    partial = _images("v4.0.0", ("backend", "worker", "frontend"))
    rc, out, log = harness("deploy.sh", FH_TAG="v4.0.0", FAKE_PULL_FAILS="1", FAKE_PRESENT=partial, **signatures)
    assert rc == 3, f"expected refusal on a partial set, got {rc}:\n{out}"
    assert "compose up -d" not in log, f"rolled a mixed-version stack:\n{log}"


def test_the_source_build_fallback_is_repeatable(harness) -> None:
    """A `local-*` tag can NEVER be pulled, so it must rebuild every time.

    The first fix short-circuited on "the images are already here", which made
    run 2 silently ship run 1's binaries while printing 'done' - every later
    edit invisible. That is the deploys-the-wrong-thing-and-reports-success
    failure this whole change exists to prevent.
    """
    rc1, out1, log1 = harness("deploy.sh", FH_TAG="local-abc", FAKE_PULL_FAILS="1", FAKE_PRESENT="")
    assert rc1 == 0 and "build " in log1, out1
    # Second run: images now exist locally at that tag.
    rc2, out2, log2 = harness("deploy.sh", FH_TAG="local-abc", FAKE_PULL_FAILS="1", FAKE_PRESENT=_images("local-abc"))
    assert rc2 == 0, out2
    assert "build " in log2, (
        "the fallback became one-shot: run 2 shipped run 1's build without "
        f"rebuilding, so an edited tree would never reach the stack:\n{out2}"
    )


def test_deploy_survives_an_empty_image_list(harness) -> None:
    """`grep -v` exits 1 when it filters everything away; under `set -o pipefail`
    that aborted the prune AFTER a successful deploy - "healthy", then exit 1.
    """
    rc, out, _ = harness("deploy.sh", FH_TAG="v5.0.0", FAKE_PRESENT=_images("v5.0.0"), FAKE_NO_IMAGES="1")
    assert rc == 0, f"a successful deploy exited {rc} in the prune:\n{out}"
    assert "done" in out, f"never reached the done line:\n{out}"


def test_rollback_listing_survives_an_empty_image_list(harness) -> None:
    """`scripts/rollback.sh` with no args is the first command run in an
    incident; it must not die on a repo with no local images."""
    rc, out, _ = harness("rollback.sh", FAKE_NO_IMAGES="1")
    assert rc == 0, f"the listing exited {rc}:\n{out}"


def test_missing_image_still_exits_2_with_an_empty_image_list(harness) -> None:
    """The documented exit 2 must survive the listing it prints on the way out."""
    rc, out, _ = harness("rollback.sh", "v1.2.3", FAKE_PRESENT="", FAKE_NO_IMAGES="1")
    assert rc == 2, f"expected the documented exit 2, got {rc}:\n{out}"


def test_an_exported_empty_fh_tag_does_not_silently_fall_through(harness) -> None:
    """`FH_TAG=""` is a caller value, not "unset" - it comes out of a lookup that
    returned nothing. Compose resolves an empty one to the default, so match it
    rather than silently using .env."""
    rc, out, _ = harness("deploy.sh", FH_TAG="", FAKE_PRESENT=_images("latest"))
    assert "target tag: latest" in out, f"an exported-empty FH_TAG fell through to .env instead of the default:\n{out}"
    assert rc == 0, out


def test_a_caller_tag_that_differs_from_dotenv_is_called_out(harness) -> None:
    """.env is what `docker compose up -d` and the updater's rollback anchor
    read, so a deploy that does not match it must say so."""
    _, out, _ = harness("deploy.sh", FH_TAG="v9.9.9", FAKE_PRESENT=_images("v9.9.9"))
    assert ".env resolves to" in out, f"no drift warning:\n{out}"


def test_a_dotenv_without_fh_tag_is_called_out(harness) -> None:
    """docker-compose.yml has no FH_TAG default, so a .env without one leaves
    every later `docker compose` call refusing to run. That is the note, not
    the revert warning: nothing would revert."""
    rc, out, _ = harness("deploy.sh", FH_TAG="latest", FAKE_PRESENT=_images("latest"), FAKE_NO_FH_TAG="1")
    assert rc == 0, out
    assert ".env sets no FH_TAG" in out, f"no missing-FH_TAG note:\n{out}"
    assert "NOTE: deploying" not in out, f"false drift warning:\n{out}"


@_BOTH_PATHS
def test_a_published_tag_missing_only_its_first_image_refuses(harness, signatures) -> None:
    """Guards the accumulator, not just the outcome.

    `HAVE_ALL` is set once before the loop and only ever cleared inside it.
    Hoisting the initialiser INTO the loop makes it last-iteration-wins, which
    still passes a partial-presence test whose missing image happens to be last.
    This one omits the FIRST service, so that mutation is caught.
    """
    partial = _images("v6.0.0", ("worker", "frontend", "updater-shim"))  # backend absent
    rc, out, log = harness("deploy.sh", FH_TAG="v6.0.0", FAKE_PULL_FAILS="1", FAKE_PRESENT=partial, **signatures)
    assert rc == 3, f"expected refusal when only the first image is missing, got {rc}:\n{out}"
    assert "compose up -d" not in log, f"rolled a mixed-version stack:\n{log}"


def test_both_scripts_take_the_service_list_from_one_place(harness) -> None:
    """The five-versus-four bug came from two hand-written lists drifting, then
    the fix left one SERVICES array in each script, which could drift the same
    way one level up. Since 2026-11-08 there is ONE, in scripts/lib/
    release-common.sh, and both scripts source it - so neither may define its
    own again."""
    import re

    for path in ("deploy.sh", "rollback.sh"):
        text = (_SCRIPTS / path).read_text()
        assert not re.search(r"^SERVICES=\(", text, re.M), f"{path} defines its own SERVICES again"
        assert '. "$SCRIPT_DIR/lib/release-common.sh"' in text, f"{path} no longer sources the shared list"
    m = re.search(r"^SERVICES=\(([^)]*)\)", (_SCRIPTS / "lib" / "release-common.sh").read_text(), re.M)
    assert m, "no SERVICES array in scripts/lib/release-common.sh"
    assert tuple(m.group(1).split()) == _SERVICES, (
        f"this test file's own _SERVICES {_SERVICES} has drifted from the scripts {m.group(1)} - "
        "it is a second copy of the same list and must track it"
    )


# --- audit 2026-12 (I1-18): deploy.sh and install.sh check image signatures ---
#
# The in-app updater verified every image's signature; install.sh, deploy.sh and
# the manual path pulled whatever GHCR served under the tag - the root
# updater-shim included. Both scripts now run the updater's policy before
# anything is pulled: cosign, keyless, the release workflow's identity on the
# one release every image must be signed for. The fake cosign above answers
# for the scripts' OWN verifier script, which the fake `docker run` executes.

_SHIM = "ghcr.io/phoen-ix/fileheron-updater-shim"
_IDENTITY = "https://github.com/phoen-ix/fileHeron/.github/workflows/server-release.yml@refs/tags/"


def _lines(log: str, prefix: str) -> list[str]:
    return [line for line in log.splitlines() if line.startswith(prefix)]


def test_deploy_verifies_every_image_and_pulls_it_by_digest(harness) -> None:
    rc, out, log = harness("deploy.sh", FH_TAG="v2.40.0")
    assert rc == 0, out
    verified = _lines(log, "cosign verify")
    assert [line.split()[-1] for line in verified] == [f"ghcr.io/phoen-ix/fileheron-{s}:v2.40.0" for s in _SERVICES]
    assert all(f"--certificate-identity {_IDENTITY}v2.40.0 " in line for line in verified), verified
    for svc in _SERVICES:
        repo = f"ghcr.io/phoen-ix/fileheron-{svc}"
        assert f"pull -q {repo}@{_digest(repo)}" in log
        assert f"tag {repo}@{_digest(repo)} {repo}:v2.40.0" in log
    assert "compose pull" not in log, "a pull by tag after the check could fetch other bytes"
    first_pull = log.index("pull -q ")
    assert all(log.index(line) < first_pull for line in verified)


@pytest.mark.parametrize("unsigned", [_SHIM, "ghcr.io/phoen-ix/fileheron-backend"])
def test_deploy_refuses_an_unsigned_image_before_pulling_anything(harness, unsigned) -> None:
    """The updater-shim most of all: it runs as root with the docker socket."""
    rc, out, log = harness("deploy.sh", FH_TAG="v2.40.0", FAKE_UNSIGNED=unsigned)
    assert rc == 4, out
    assert "Nothing was pulled or changed" in out
    assert not _lines(log, "pull") and not _lines(log, "compose ") and not _lines(log, "tag "), log


def test_deploy_refuses_an_older_signed_image_under_a_newer_tag(harness) -> None:
    """Signed, by the right workflow - for v2.39.0. Re-pointing a tag is what a
    leaked registry token CAN do; making a v2.40.0 signature is not."""
    rc, out, log = harness("deploy.sh", FH_TAG="v2.40.0", FAKE_SIGNED_FOR=f"{_SHIM}=v2.39.0")
    assert rc == 4, out
    assert not _lines(log, "pull"), log


def test_latest_is_verified_as_the_one_release_it_names(harness) -> None:
    rc, out, log = harness("deploy.sh", FH_TAG="latest", FAKE_LATEST="v2.41.0")
    assert rc == 0, out
    assert "signed for v2.41.0" in out, out
    assert f"--certificate-identity {_IDENTITY}v2.41.0 {_SHIM}:latest" in log
    assert f"tag {_SHIM}@{_digest(_SHIM)} {_SHIM}:latest" in log


def test_which_release_latest_is_comes_from_the_registry_and_pulls_nothing(harness) -> None:
    """The version label of the first image, read from its config in the
    registry. Pulling the image to read it would put unverified bytes on the
    host before the check that exists to keep them off."""
    rc, out, log = harness("deploy.sh", FH_TAG="latest", FAKE_LATEST="v2.41.0", FAKE_UNSIGNED=_SHIM)
    assert rc == 4, out
    asked = [line.split()[1] for line in _lines(log, "wget ")]
    assert asked[0].startswith("https://ghcr.io/token?") and "phoen-ix/fileheron-backend:pull" in asked[0], asked
    assert [a.rsplit("/", 2)[1] for a in asked[1:]] == ["manifests", "blobs"], asked
    assert not _lines(log, "pull") and not _lines(log, "tag "), log


def test_latest_is_read_through_an_image_index(harness) -> None:
    rc, out, log = harness("deploy.sh", FH_TAG="latest", FAKE_LATEST="v2.41.0", FAKE_LATEST_INDEX="1")
    assert rc == 0, out
    assert "signed for v2.41.0" in out, out
    assert len(_lines(log, "wget ")) == 4, log


def test_a_registry_that_cannot_be_asked_is_not_called_unsigned(harness) -> None:
    """Exit 3, the "could not fetch" code, and its own words: the operator has a
    network problem, and "not signed" would send them looking for an attack."""
    rc, out, log = harness("deploy.sh", FH_TAG="latest", FAKE_REGISTRY_DOWN="1")
    assert rc == 3, out
    assert "could not ask ghcr.io which release" in out and "bad address" in out, out
    assert "is signed by the release workflow" not in out, out
    assert not _lines(log, "cosign") and not _lines(log, "pull"), log


def test_a_latest_that_names_no_release_is_refused(harness) -> None:
    rc, out, log = harness("deploy.sh", FH_TAG="latest", FAKE_LATEST="none")
    assert rc == 4, out
    assert "names no release in its version label" in out, out
    assert not _lines(log, "cosign") and not _lines(log, "pull"), log


def test_the_stand_in_cosign_answers_without_a_subject_like_the_real_one() -> None:
    """These scripts read the release from `.optional.Subject` of cosign's
    answer, and the stand-in printed one long after the real cosign had stopped:
    the tests stayed green while no release could be installed (2026-12)."""
    assert '"optional":{}' in _FAKE_COSIGN and "Subject" not in _FAKE_COSIGN


def test_latest_whose_images_name_different_releases_is_refused(harness) -> None:
    """`latest` mid-promotion, or tampered: the stack would mix two releases."""
    rc, out, log = harness("deploy.sh", FH_TAG="latest", FAKE_LATEST="v2.41.0", FAKE_SIGNED_FOR=f"{_SHIM}=v2.40.0")
    assert rc == 4, out
    assert not _lines(log, "pull"), log


def test_a_dev_build_is_refused_unless_the_check_is_off(harness) -> None:
    """dev-* builds are signed under refs/heads - never as a release - so no
    check can pass; the updater refuses them too. Off, deploy.sh pulls by tag."""
    rc, out, log = harness("deploy.sh", FH_TAG="dev-0123abcd")
    assert rc == 4 and "SHIM_REQUIRE_SIGNATURE=false FH_TAG=dev-0123abcd" in out, out
    assert log == "", log
    rc, out, log = harness("deploy.sh", FH_TAG="dev-0123abcd", SHIM_REQUIRE_SIGNATURE="false")
    assert rc == 0, out
    assert "compose pull" in log and not _lines(log, "cosign")


@pytest.mark.parametrize(
    ("value", "checked"), [("false", False), ("No", False), ("0", False), ("flase", True), ("", True)]
)
def test_only_an_explicit_false_in_dotenv_turns_the_check_off(harness, value, checked) -> None:
    rc, out, log = harness("deploy.sh", FH_TAG="v2.40.0", FAKE_DOTENV_EXTRA=f"SHIM_REQUIRE_SIGNATURE={value}\n")
    assert rc == 0, out
    assert bool(_lines(log, "cosign")) is checked, log
    assert ("verification is OFF" in out) is not checked, out
    assert ("compose pull" in log) is not checked, log


def test_a_fork_with_its_own_identity_must_still_sign_for_the_tag(harness) -> None:
    """SHIM_SIGNER_IDENTITY_RE replaces the identity, not the binding to the
    release: a subject the expression matches, made for another release, is
    refused - as in shim.sh."""
    any_tag = r"^https://github\.com/phoen-ix/fileHeron/\.github/workflows/server-release\.yml@refs/tags/v.*$"
    extra = f"SHIM_SIGNER_IDENTITY_RE={any_tag}\n"
    rc, out, log = harness("deploy.sh", FH_TAG="v2.40.0", FAKE_DOTENV_EXTRA=extra)
    assert rc == 0, out
    checks = _lines(log, "cosign")
    assert all("--certificate-identity-regexp" in line for line in checks), log
    assert all(" --certificate-github-workflow-ref refs/tags/v2.40.0 " in line for line in checks), log
    rc, out, _ = harness("deploy.sh", FH_TAG="v2.40.0", FAKE_DOTENV_EXTRA=extra, FAKE_SIGNED_FOR=f"{_SHIM}=v2.39.0")
    assert rc == 4, out
    assert "expected GithubWorkflowRef to be" in out and "got refs/tags/v2.39.0" in out, out


def test_a_local_build_is_never_checked(harness) -> None:
    rc, out, log = harness("deploy.sh", FH_TAG="local-abc", FAKE_PULL_FAILS="1")
    assert rc == 0 and "build " in log, out
    assert not _lines(log, "cosign") and "verification is OFF" not in out


# --- install.sh, run whole against fakes in a scratch tree --------------------

_FAKE_INSTALL_GIT = """#!/usr/bin/env bash
echo "git $*" >> "$FAKE_LOG"
[ "$1" = -C ] && shift 2
case "$1" in
  clone) mkdir -p "$3/.git" && cp "$FAKE_REPO/.env.example" "$3/.env.example" ;;
  merge) [ "${FAKE_MERGE_FAILS:-0}" = 1 ] && exit 1 ;;
  rev-parse) echo 0123456789abcdef0123456789abcdef01234567 ;;
esac
exit 0
"""


@pytest.fixture
def install(tmp_path: Path):
    binp = tmp_path / "bin"
    binp.mkdir()
    (binp / "docker").write_text(_FAKE_DOCKER)
    (binp / "cosign").write_text(_FAKE_COSIGN)
    (binp / "wget").write_text(_FAKE_WGET)
    (binp / "git").write_text(_FAKE_INSTALL_GIT)
    (binp / "openssl").write_text("#!/bin/sh\necho 5f3c0a5f3c0a5f3c0a5f3c0a5f3c0a5f3c0a5f3c0a5f3c0a5f3c0a5f3c0a5f3c\n")
    for f in binp.iterdir():
        f.chmod(0o755)
    target = tmp_path / "fileHeron"
    log = tmp_path / "log"

    def run(*args: str, dotenv: str | None = None, script: Path | None = None, no_dir: bool = False, **env: str):
        """dotenv: an existing install's .env (a checkout is made for it).
        script / no_dir: a copy of install.sh run without --dir."""
        if dotenv is not None:
            (target / ".git").mkdir(parents=True, exist_ok=True)
            shutil.copy(_ROOT / ".env.example", target / ".env.example")
            (target / ".env").write_text(dotenv)
        log.write_text("")
        e = {**os.environ, "PATH": f"{binp}:{os.environ['PATH']}", "FAKE_LOG": str(log), "FAKE_REPO": str(_ROOT)}
        for name in (
            "FH_TAG",
            "GHCR_OWNER",
            "SHIM_REQUIRE_SIGNATURE",
            "SHIM_SIGNER_IDENTITY_RE",
            "COMPOSE_PROJECT_NAME",
        ):
            e.pop(name, None)
        e.update(env)
        bash = shutil.which("bash")
        assert bash
        # S603: an absolute bash running this repo's own installer, in a scratch tree.
        p = subprocess.run(  # noqa: S603
            [
                bash,
                str(script or _ROOT / "install.sh"),
                "--url=https://files.example.test",
                *([] if no_dir else [f"--dir={target}"]),
                *args,
            ],
            capture_output=True,
            text=True,
            env=e,
            timeout=120,
            cwd=tmp_path,
        )
        dotenv_after = (target / ".env").read_text() if (target / ".env").exists() else ""
        return p.returncode, p.stdout + p.stderr, log.read_text(), dotenv_after

    return run


def _existing_env(tag: str) -> str:
    """An installed host's .env: the example, as install.sh copies it."""
    import re

    example = (_ROOT / ".env.example").read_text()
    return re.sub(r"^FH_TAG=.*$", f"FH_TAG={tag}", example, flags=re.M)


def _acted(log: str) -> list[str]:
    """What changed the host: everything but the preflight and the check."""
    quiet = (
        "compose version",
        "version --format",
        "run verifier",
        "wget https://ghcr.io/",
        "cosign verify",
        "inspect --format",
    )
    return [line for line in log.splitlines() if not line.startswith(quiet)]


def _fh_tag(dotenv: str) -> str:
    return [line for line in dotenv.splitlines() if line.startswith("FH_TAG=")][-1].removeprefix("FH_TAG=")


def test_a_fresh_install_pins_the_verified_release_and_checks_out_its_tag(install) -> None:
    rc, out, log, dotenv = install(FAKE_LATEST="v2.41.0")
    assert rc == 0, out
    assert _fh_tag(dotenv) == "v2.41.0", "latest must be pinned as the release it named"
    assert " reset --hard --quiet refs/tags/v2.41.0" in log, log
    assert log.index("cosign verify") < log.index("git clone"), "verify before anything is written"
    assert f"tag {_SHIM}@{_digest(_SHIM)} {_SHIM}:v2.41.0" in log
    assert "compose pull" not in log and "compose up -d" in log
    assert log.index(f"tag {_SHIM}@") < log.index("compose up -d")


def test_a_rerun_keeps_the_release_dotenv_pins(install) -> None:
    """The testing-channel host of I1-03: v2.42.0 (unpromoted, migrated) while
    :latest is v2.41.0. A re-run without --tag wrote `latest` and went back."""
    rc, out, log, dotenv = install(dotenv=_existing_env("v2.42.0"), FAKE_LATEST="v2.41.0", FAKE_RUNNING="v2.42.0")
    assert rc == 0, out
    assert _fh_tag(dotenv) == "v2.42.0"
    assert f"--certificate-identity {_IDENTITY}v2.42.0 {_SHIM}:v2.42.0" in log
    assert " merge --ff-only refs/tags/v2.42.0" in log
    assert "pull --ff-only" not in log, "main's HEAD is not a release (I1-12)"


def test_no_run_installs_a_version_older_than_the_one_running(install) -> None:
    before = _existing_env("v2.42.0")
    rc, out, log, dotenv = install("--tag=latest", dotenv=before, FAKE_LATEST="v2.41.0", FAKE_RUNNING="v2.42.0")
    assert rc == 1, out
    assert "runs v2.42.0; v2.41.0 is older" in out, out
    assert dotenv == before
    assert not _lines(log, "git ") and not _acted(log), log
    rc, out, _, _ = install("--tag=v2.42.1", dotenv=before, FAKE_RUNNING="v2.42.0")
    assert rc == 0, out


def test_an_unsigned_image_stops_the_install_before_it_clones(install, tmp_path) -> None:
    rc, out, log, _ = install(FAKE_UNSIGNED=_SHIM)
    assert rc == 1, out
    assert not (tmp_path / "fileHeron").exists()
    assert not _lines(log, "git ") and not _acted(log)


@pytest.mark.parametrize("arch", ["arm64", "arm", "riscv64"])
def test_another_processor_stops_the_install_before_anything_is_checked_or_written(install, tmp_path, arch) -> None:
    """The images are linux/amd64 only. On an ARM server the installer cloned,
    wrote .env and then failed in a pull with `no matching manifest`."""
    rc, out, log, _ = install(FAKE_ARCH=arch)
    assert rc == 1, out
    assert f"processor is {arch}" in out and "x86-64" in out and "Nothing was changed" in out, out
    assert not (tmp_path / "fileHeron").exists()
    assert not _lines(log, "git ") and not _lines(log, "cosign") and not _acted(log), log


def test_a_forks_images_are_not_held_to_the_published_platform(install) -> None:
    rc, out, _, _ = install(FAKE_ARCH="arm64", GHCR_OWNER="acme")
    assert rc == 0, out


# --- one compose project per install ------------------------------------------


def _kv(dotenv: str, key: str) -> str:
    return [line for line in dotenv.splitlines() if line.startswith(f"{key}=")][-1].split("=", 1)[1]


def test_the_install_writes_the_project_name_it_used(install) -> None:
    """Derived from the install directory, where the example's fixed `fileheron`
    made every second install on a host answer to the first one's name."""
    rc, out, log, dotenv = install()
    assert rc == 0, out
    assert _kv(dotenv, "COMPOSE_PROJECT_NAME") == "fileheron", "the harness installs into .../fileHeron"
    assert "compose project 'fileheron'" in out
    rc, out, log, dotenv = install(COMPOSE_PROJECT_NAME="acme_files", APP_FRONTEND_PORT="8081")
    assert rc == 0, out
    assert _kv(dotenv, "COMPOSE_PROJECT_NAME") == "acme_files"
    assert _kv(dotenv, "APP_FRONTEND_PORT") == "8081"
    assert _lines(log, "inspect --format")[-1].endswith(" acme_files-backend"), log


def test_a_fresh_install_does_not_blame_the_environment_for_the_examples_values(install) -> None:
    """Every fresh install printed "SHIM_REQUIRE_SIGNATURE='' came from the
    environment, but .env says 'true'": nobody had set it, .env did not exist
    when it was read. A value the caller did set, and .env lacks, is still said."""
    rc, out, _, _ = install()
    assert rc == 0, out
    assert "came from the environment" not in out, out
    rc, out, _, _ = install(SHIM_REQUIRE_SIGNATURE="false", FAKE_LATEST="v2.41.0")
    assert rc == 0, out
    assert "SHIM_REQUIRE_SIGNATURE='false' came from the environment" in out, out


def test_a_rerun_keeps_the_project_name_dotenv_holds(install) -> None:
    before = _existing_env("v2.42.0").replace("COMPOSE_PROJECT_NAME=fileheron", "COMPOSE_PROJECT_NAME=kanzlei")
    rc, out, _, dotenv = install(dotenv=before, FAKE_RUNNING="v2.42.0")
    assert rc == 0, out
    assert _kv(dotenv, "COMPOSE_PROJECT_NAME") == "kanzlei"


def test_an_install_does_not_take_over_another_installs_stack(install, tmp_path) -> None:
    """A stack of this name whose database lives in another directory is another
    install: `docker compose up` here would recreate its containers."""
    other = tmp_path / "first-install" / "data" / "db"
    other.mkdir(parents=True)
    rc, out, log, _ = install(FAKE_DB_DATA=str(other))
    assert rc == 1, out
    assert "already runs on this host" in out and str(other) in out and "COMPOSE_PROJECT_NAME=" in out, out
    assert not (tmp_path / "fileHeron").exists()
    assert not _lines(log, "git ") and not _lines(log, "cosign") and not _acted(log), log


def test_a_rerun_in_its_own_directory_is_not_mistaken_for_another_install(install, tmp_path) -> None:
    own = tmp_path / "fileHeron" / "data" / "db"
    own.mkdir(parents=True)
    rc, out, _, _ = install(dotenv=_existing_env("v2.42.0"), FAKE_RUNNING="v2.42.0", FAKE_DB_DATA=str(own))
    assert rc == 0, out


def test_an_odd_directory_name_still_gives_a_project_name() -> None:
    """The derivation in install.sh, run on names a directory can have."""
    src = (_ROOT / "install.sh").read_text()
    start = src.index('    COMPOSE_PROJECT_NAME="$(basename "$INSTALL_DIR"')
    derive = src[start : src.index("fi\n", start)]
    bash = shutil.which("bash")
    assert bash
    for directory, expected in [
        ("/opt/fileHeron", "fileheron"),
        ("/srv/File Heron (test)", "file-heron--test-"),
        ("/srv/_kunden.files", "kunden-files"),
        ("/srv/---", "fileheron"),
    ]:
        # S603: bash running three lines of this repo's installer.
        out = subprocess.run(  # noqa: S603
            [bash, "-c", f'INSTALL_DIR="$1"\n{derive}\nprintf %s "$COMPOSE_PROJECT_NAME"', "x", directory],
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout
        assert out == expected, (directory, out)
        assert re.fullmatch(r"[a-z0-9][a-z0-9_-]*", out)


def test_run_from_a_clone_the_installer_installs_into_it(tmp_path, install) -> None:
    """`git clone ... && cd fileHeron && ./install.sh` cloned a second copy into
    /opt/fileHeron and installed that one."""
    clone = tmp_path / "my-clone"
    (clone / ".git").mkdir(parents=True)
    shutil.copy(_ROOT / "install.sh", clone / "install.sh")
    shutil.copy(_ROOT / "docker-compose.yml", clone / "docker-compose.yml")
    shutil.copy(_ROOT / ".env.example", clone / ".env.example")
    rc, out, log, _ = install(script=clone / "install.sh", no_dir=True)
    assert rc == 0, out
    assert (clone / ".env").exists() and f"Installed in {clone} as compose project 'my-clone'" in out, out
    assert "git clone" not in log, log


def test_the_installer_ends_on_the_backup_and_the_secret(install) -> None:
    """A fresh install had no backup, and the operator learnt that .env is in
    none from a comment inside backup.sh."""
    rc, out, _, _ = install()
    assert rc == 0, out
    assert "Nightly backup: OFF" in out, out
    assert "Keep a copy of" in out and "/.env somewhere else" in out and "NOT part" in out, out


@pytest.mark.parametrize(("flag", "state"), [("--backup=yes", "ON"), ("--backup=no", "OFF"), (None, "OFF")])
def test_the_installer_switches_the_backup_on_only_when_told(tmp_path, install, flag, state) -> None:
    """No terminal here, so nothing is asked: without the flag it stays off and
    the command is printed."""
    clone = tmp_path / "srv"
    (clone / ".git").mkdir(parents=True)
    (clone / "scripts" / "ops").mkdir(parents=True)
    for name in ("install.sh", "docker-compose.yml", ".env.example"):
        shutil.copy(_ROOT / name, clone / name)
    units = clone / "scripts" / "ops" / "install-units.sh"
    units.write_text('#!/bin/sh\necho "install-units $(id -u)" >> "$FAKE_LOG"\n')
    units.chmod(0o755)
    for tool in ("systemctl", "sudo"):
        fake = tmp_path / "bin" / tool
        fake.write_text('#!/bin/sh\n[ "$(basename "$0")" = sudo ] && exec "$@"\nexit 0\n')
        fake.chmod(0o755)
    rc, out, log, _ = install(*([flag] if flag else []), script=clone / "install.sh", no_dir=True)
    assert rc == 0, out
    assert f"Nightly backup: {state}" in out, out
    assert bool(_lines(log, "install-units")) is (state == "ON"), log
    if state == "OFF":
        assert f"sudo {units}" in out, out


def test_an_empty_directory_is_cloned_into(install, tmp_path) -> None:
    (tmp_path / "fileHeron").mkdir()
    rc, out, log, _ = install()
    assert rc == 0, out
    assert "git clone" in log
    (tmp_path / "fileHeron" / "stray.txt").write_text("x")
    (tmp_path / "fileHeron" / ".git").rmdir()
    rc, out, _, _ = install()
    assert rc == 1 and "is not empty and is not a git checkout" in out, out


def test_install_installs_releases_only(install) -> None:
    rc, out, log, _ = install("--tag=dev-0123abcd")
    assert rc == 1 and "installs releases" in out, out
    assert not _acted(log) and not _lines(log, "git ")


def test_a_checkout_that_cannot_fast_forward_stops_the_install(install) -> None:
    before = _existing_env("v2.42.0")
    rc, out, log, dotenv = install("--tag=v2.43.0", dotenv=before, FAKE_MERGE_FAILS="1")
    assert rc == 1, out
    assert dotenv == before
    assert not [line for line in _acted(log) if not line.startswith("git ")], log


def test_install_with_the_check_off_pins_what_latest_names(install) -> None:
    rc, out, log, dotenv = install(SHIM_REQUIRE_SIGNATURE="false", FAKE_LATEST="v2.41.0")
    assert rc == 0, out
    assert "verification is OFF" in out
    assert not _lines(log, "cosign")
    assert _fh_tag(dotenv) == "v2.41.0"
    assert "compose pull" in log
    # .env still says true, and the in-app updater reads .env.
    assert "SHIM_REQUIRE_SIGNATURE='false' came from the environment" in out, out


# --- one policy, three copies -------------------------------------------------

_BLOCK = r"^# --- BEGIN image signatures \(shared\).*?^# --- END image signatures \(shared\)[^\n]*$"


def test_install_carries_the_signature_check_byte_for_byte() -> None:
    """install.sh runs before a checkout exists to source from, so it carries
    a copy of lib/release-common.sh's block; a copy must not drift."""
    import re

    lib = re.search(_BLOCK, (_SCRIPTS / "lib" / "release-common.sh").read_text(), re.M | re.S)
    inst = re.search(_BLOCK, (_ROOT / "install.sh").read_text(), re.M | re.S)
    assert lib and inst, "the shared block's markers are gone"
    assert inst.group(0) == lib.group(0)


def test_install_rolls_the_same_services_as_deploy() -> None:
    import re

    m = re.search(r"^INSTALL_SERVICES=\(([^)]*)\)", (_ROOT / "install.sh").read_text(), re.M)
    assert m and tuple(m.group(1).split()) == _SERVICES


def test_the_verifier_follows_the_updaters_policy() -> None:
    """Same identity as shim.sh::verify_image, and the cosign and jq the shim
    image installs (docker/updater-shim/Dockerfile)."""
    import re

    lib = (_SCRIPTS / "lib" / "release-common.sh").read_text()
    shim = (_ROOT / "docker" / "updater-shim" / "shim.sh").read_text()
    shape = "/fileHeron/.github/workflows/server-release.yml@refs/tags/"
    assert f"https://github.com/$GHCR_OWNER{shape}$2" in shim
    assert f'identity="https://github.com/$owner{shape}$release"' in lib
    # A fork's own identity is bound to the release the same way in both.
    binding = '--certificate-identity-regexp "{}" --certificate-github-workflow-ref "refs/tags/{}"'
    assert binding.format("$SIGNER_IDENTITY_RE", "$2") in shim
    assert binding.format("$custom", "$release") in lib
    # cosign 3.1 prints no certificate subject: nothing may be read from one.
    assert "optional" not in shim.replace("is optional", "") and ".optional" not in lib.split("VERIFIER")[1]
    assert 'OIDC_ISSUER="https://token.actions.githubusercontent.com"' in shim
    assert "issuer=https://token.actions.githubusercontent.com" in lib
    dockerfile = (_ROOT / "docker" / "updater-shim" / "Dockerfile").read_text()
    for pkg in ("cosign", "jq"):
        pin = re.search(rf'"({pkg}=~[^"]+)"', dockerfile)
        assert pin, f"the shim no longer installs {pkg} by apk"
        assert f'"{pin.group(1)}"' in lib, f"the verifier's {pkg} pin differs from the shim's {pin.group(1)}"


def test_a_rerun_over_an_env_without_a_newer_secret_adds_it(install) -> None:
    """gen_secret's grep found no SETUP_TOKEN line, exited 1, and pipefail plus
    set -e ended the install there, silently."""
    import re

    old = re.sub(r"^SETUP_TOKEN=.*\n", "", _existing_env("v2.42.0"), flags=re.M)
    assert "SETUP_TOKEN" not in old.replace("# ", "")
    rc, out, _, dotenv = install(dotenv=old, FAKE_RUNNING="v2.42.0")
    assert rc == 0, out
    assert re.search(r"^SETUP_TOKEN=[0-9a-f]{64}$", dotenv, re.M), dotenv
