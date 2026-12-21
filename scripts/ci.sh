#!/usr/bin/env bash
# The project's CI, run on your own machines. There is no GitHub Actions workflow: see docs/local-ci.md.
#
#   scripts/ci.sh                    tests on every Python in CI_PYTHONS, then a secret scan of this branch's own commits
#   scripts/ci.sh --base origin/main the base the secret scan measures from (default origin/main)
#   scripts/ci.sh --history          also scan the whole history reachable from HEAD (the weekly check)
#   scripts/ci.sh --only tests|secrets
#   scripts/ci.sh --repo DIR         check another checkout with THIS script (the watcher does that)
#
# Exit 0 only when every stage passed. A stage that cannot run (no Python, no gitleaks) FAILS; nothing is skipped quietly.
set -uo pipefail

GITLEAKS_VERSION="8.30.1"
PYTHONS="${CI_PYTHONS:-3.11 3.12}"
CACHE="${CI_CACHE:-$HOME/.cache/distributed-infra-ci}"

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
base="origin/main"
history=0
only=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --repo) repo="$(cd "${2:?--repo needs a folder}" && pwd)" || exit 2; shift 2 ;;
    --base) base="${2:?--base needs a ref}"; shift 2 ;;
    --history) history=1; shift ;;
    --only) only="${2:?--only needs tests or secrets}"; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
case "$only" in ""|tests|secrets) ;; *) echo "--only takes tests or secrets" >&2; exit 2 ;; esac

failed=0
results=()
pass() { results+=("PASS $1"); }
fail() { results+=("FAIL $1: $2"); failed=1; }

tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT

run_tests() {
  local v venv
  for v in $PYTHONS; do
    venv="$tmp/venv-$v"
    if command -v uv >/dev/null 2>&1; then
      uv venv --quiet --seed --python "$v" "$venv" || { fail "tests py$v" "Python $v is not available"; continue; }
    elif command -v "python$v" >/dev/null 2>&1; then
      "python$v" -m venv "$venv" || { fail "tests py$v" "could not create a virtualenv"; continue; }
    else
      fail "tests py$v" "Python $v is not available"; continue
    fi
    "$venv/bin/python" -m pip install --quiet --disable-pip-version-check -r "$repo/requirements.txt" \
      || { fail "tests py$v" "could not install requirements"; continue; }
    if (cd "$repo" && "$venv/bin/python" -m pytest -q); then pass "tests py$v"; else fail "tests py$v" "tests failed"; fi
  done
}

# Prints the path of the pinned gitleaks: the installed one when it is that version, else a checksum-verified download.
gitleaks_bin() {
  if command -v gitleaks >/dev/null 2>&1 && [[ "$(gitleaks version 2>/dev/null)" == "$GITLEAKS_VERSION" ]]; then
    command -v gitleaks; return 0
  fi
  local cached="$CACHE/bin/gitleaks-$GITLEAKS_VERSION" asset sum got
  if [[ -x "$cached" ]]; then echo "$cached"; return 0; fi
  case "$(uname -s)-$(uname -m)" in
    Linux-x86_64)  asset=linux_x64;    sum=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb ;;
    Linux-aarch64) asset=linux_arm64;  sum=e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080 ;;
    Darwin-x86_64) asset=darwin_x64;   sum=dfe101a4db2255fc85120ac7f3d25e4342c3c20cf749f2c20a18081af1952709 ;;
    Darwin-arm64)  asset=darwin_arm64; sum=b40ab0ae55c505963e365f271a8d3846efbc170aa17f2607f13df610a9aeb6a5 ;;
    *) return 1 ;;
  esac
  curl -sSfL -o "$tmp/gitleaks.tar.gz" \
    "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_${asset}.tar.gz" || return 1
  if command -v sha256sum >/dev/null 2>&1; then got="$(sha256sum "$tmp/gitleaks.tar.gz")"; else got="$(shasum -a 256 "$tmp/gitleaks.tar.gz")"; fi
  [[ "${got%% *}" == "$sum" ]] || { echo "gitleaks download does not match its checksum" >&2; return 1; }
  mkdir -p "$CACHE/bin" && tar -xzf "$tmp/gitleaks.tar.gz" -C "$tmp" gitleaks && mv "$tmp/gitleaks" "$cached" && echo "$cached"
}

scan() {  # scan <name> <git log options>
  local bin
  bin="$(gitleaks_bin)" || { fail "$1" "gitleaks $GITLEAKS_VERSION is not available"; return; }
  if "$bin" detect --source "$repo" --config "$repo/.gitleaks.toml" --redact --no-banner --log-opts "$2"; then
    pass "$1"
  else
    fail "$1" "findings (redacted above)"
  fi
}

# Only this branch's own commits: a bare `gitleaks detect` scans every ref, so a finding on an unrelated branch
# would turn every run red.
run_secrets() {
  local merge_base count
  if merge_base="$(git -C "$repo" merge-base "$base" HEAD 2>/dev/null)"; then
    count="$(git -C "$repo" rev-list --count "$merge_base..HEAD")"
    if [[ "$count" -eq 0 ]]; then pass "secret scan (no commits of its own)"; else scan "secret scan ($count commits)" "$merge_base..HEAD"; fi
  else
    fail "secret scan" "no merge base with $base (fetch it first)"
  fi
  if [[ "$history" -eq 1 ]]; then scan "secret scan (history)" "--full-history HEAD"; fi
}

[[ "$only" == "secrets" ]] || run_tests
[[ "$only" == "tests" ]] || run_secrets

echo
for line in "${results[@]}"; do echo "ci: $line"; done
if [[ "$failed" -eq 0 ]]; then echo "ci: RESULT PASS"; else echo "ci: RESULT FAIL"; fi
exit "$failed"
