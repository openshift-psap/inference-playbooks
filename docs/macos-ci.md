# Native macOS CI

`Native macOS` owns Apple Silicon contributor packaging, native bootstrap,
synthetic Forge/Caliper harnesses, portable evidence and cleanup checks.
`Recipe evidence` independently owns Linux and recipe validation.
Separating workflows does not hide a failing native check.

## Coverage policy

Every PR and push to `main` runs a Linux scope check against the complete tested
Git diff (the PR merge's actual base parent or the push's previous commit).
Native tests run for changes under `tools/`, `tests/`, `benchmarks/`, `schema/`,
`templates/`, `engine-versions/`, and `.github/`, plus root Python/test configuration,
pre-commit configuration and `docs/contributor-benchmarks.md`. The latter contains
runner pins asserted by the native contracts. Directory-wide selection deliberately
covers transitive imports and new shared dependencies.

The fixtures create their own recipe, model, hardware profile and manifests;
recipe-only, hardware-profile-only, general documentation and `site/`-only changes
do not need native execution. The scope summary says **not applicable; tests not
run**, and the macOS job is skipped, not presented as a passed test. Scope errors
fail the Linux job rather than silently suppressing coverage. Changes moved out
of a relevant directory still select native coverage.

A daily run at 05:23 UTC and **Run workflow** / `workflow_dispatch` always select
full native coverage. For example:

```sh
gh workflow run contributor-macos.yml --repo openshift-psap/inference-playbooks
```

Update the selector and regression tests when adding new native inputs outside
these directories. The full scheduled smoke is a backstop, not per-PR proof for
changes excluded by the policy.

## Infrastructure recovery

GitHub sometimes cancels `macos-15` jobs after approximately 15 minutes without
assigning a runner. This is independent of execution `timeout-minutes`.
See [tracking issue #205](https://github.com/openshift-psap/inference-playbooks/issues/205)
and [upstream report](https://github.com/actions/runner-images/issues/15291).

The trusted `Recover macOS infrastructure` workflow examines the completed
`Native macOS` run using REST metadata. It requests **one targeted job rerun**
only when all of the following hold:

- Exact workflow identity/path and current attempt; source run concluded failure.
- Exactly one native macOS job, cancelled with no runner and no steps.
- Both the explicit hosted-runner acquisition error and macOS ARM capacity notice.
- All other jobs passed or were skipped.
- PR remains open on the same head, or a maintenance run still targets the current
  default-branch commit. Missing PR associations are not guessed.
- Source attempt is 1; a final reread confirms no newer attempt has started.

Recovery runs are serialized per source run. A manual retry also consumes the
attempt budget: attempts 2 and later are never automatically retried. Genuine
test failures, ordinary/manual cancellations, stale revisions, unknown metadata,
and API errors are not converted to success. The recovery summary links to the
original run; its own success only means the recovery decision was processed.
After another acquisition failure, the summary explicitly reports **infrastructure
unavailable; tests not executed; automatic retry budget exhausted**.

The handler executes only default-branch code at `github.sha`, with a short-lived
token granting Actions write, Checks read, Pull requests read and Contents read.
It never checks out the triggering PR, reads its artifacts, or changes check
conclusions. Original failures remain visible until actual execution succeeds.
The completion handler becomes active only after it reaches the default branch.

For manual recovery, inspect the job annotations and then use the specific job ID:

```sh
gh run rerun RUN_ID --job JOB_ID --repo openshift-psap/inference-playbooks
```

Prefer a fresh PR run if the branch has advanced. Do not repeatedly rerun an
executed test failure as an infrastructure workaround.

## Verification and rollout

Run `python3 -m pytest tests/test_macos_ci.py tests/test_ci_baseline.py -q`.
After merge, verify a relevant PR executes native tests, an unrelated PR skips
them with an explicit scope summary, and a manual dispatch runs full coverage.
On the next real acquisition failure, verify the handler's token permissions,
one targeted retry, completion-event delivery for attempt 2, and preservation of
the original test result. Local API fixtures prove the decision policy, not
GitHub's hosted capacity or live event delivery.
