# Local CI

This project has no GitHub Actions workflow and must not get one. Tests and secret scans run on your own machines.

## By hand

    scripts/ci.sh                      # tests on Python 3.11 and 3.12, then a secret scan of this branch's commits
    scripts/ci.sh --only tests
    scripts/ci.sh --history            # also scan the whole history reachable from HEAD

It needs `bash`, `git`, `curl` and either `uv` (which fetches a missing Python) or `python3.11` and `python3.12`.
gitleaks is used at the pinned version; when the installed one differs, the pinned release is downloaded and its
checksum verified. A stage that cannot run fails. The last line is `ci: RESULT PASS` or `ci: RESULT FAIL`.

## Automatically

`scripts/ci_watch.py`, started by a timer, checks open pull requests and reports a `local-ci` commit status on each.
Once a week it also scans the history of the default branch (`local-ci/history`). The full output stays on the machine
that ran it, under `~/.cache/distributed-infra-ci/logs/`; the public status names only the stage that failed.

| Machine | Unit |
|---|---|
| pop-os (Linux), the normal CI host | `scripts/ci-watch.service.example` and `ci-watch.timer.example` |
| the thinkpad (Linux), when it is on | the same unit. It is a work laptop that may be off, so nothing may depend on it |
| mac-mini (macOS), used when the others have not started within 15 minutes | `scripts/com.techstartups.ci-watch.plist.example` |

The two Linux machines run the watcher without a delay, so whichever starts first posts the `pending` status and the
other skips that commit. Only the macOS one passes `--fallback-after`. Where the fleet's other CI runs (GitHub
self-hosted runners, cron CI) and how to operate a runner is in [ARCHITECTURE.md](ARCHITECTURE.md), section 14.

## What is run automatically, and what is not

The tests are the pull request's own code and run on your machine, so the watcher runs only a branch of this
repository opened by an owner, member or collaborator. **A pull request from a fork gets no result.** Read its diff,
then run it on purpose:

    python3 scripts/ci_watch.py --pr 123 --allow-fork

The tests run with an empty home directory and without tokens or keys in the environment. That is not a sandbox.
