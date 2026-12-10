# Forge import check action

**Status: implementation is in review. A deployable AWS receiver and worker are
provided under [`infra/forge-import-webhook`](../infra/forge-import-webhook),
but nothing has been deployed. The live App permissions, webhook, secrets,
installation approval, and end-to-end click have not been exercised. Treat this
page as the behavior contract and the [AWS runbook](forge-import-webhook-aws.md)
as the approval-gated deployment plan, not as proof that the button works on the
live repository.**

An eligible open recipe PR shows a `Forge evidence` check with an **Import
latest data** button whenever a trusted, successful Forge run is available for
its current head. The button imports exactly that pinned execution through the
existing open-PR pipeline: signed evidence-only commit with an atomic head
guard, or a patch for forks and oversized imports. It does not rerun
benchmarks, deploy anything, or change maturity.

## Why the click handler is not a workflow

GitHub delivers `check_run.requested_action` only to the GitHub App that
created the check run. A workflow cannot receive its own check action through
the `check_run` event: GitHub Actions suppresses `check_run` workflows when the
check suite or head SHA is already associated with GitHub Actions, and the
check must be owned by an App to carry a button at all.

The split is therefore:

1. a trusted Actions workflow publishes the App-owned check run; and
2. the App's webhook service handles the click by dispatching
   `benchmark-import-pr.yml` on `main` with a short-lived signed attestation.

The reference service is deployable from this repository; see
[Forge import webhook on AWS](forge-import-webhook-aws.md). It is not deployed
until the owner approves that runbook.

## Components

### `tools/forge_import_check.py`

| Command | Purpose |
| --- | --- |
| `publish --repository R --pr-number N` | Resolve live PR state, create/update/supersede the App-owned check run, and attach or omit the action. |
| `handle-event --payload F --signature S --delivery D` | Verify the webhook HMAC, revalidate the click against live GitHub state, mark the check in progress, then dispatch the import workflow. |
| `verify-dispatch --attestation T ...` | Required check-side verification of the dispatch attestation; prints the authorized requester login and, with `--github-output`, exports the attested repository, PR, check run, head, run, and workspace as bounded step outputs. |
| `report --repository R --pr-number N --check-run-id I ...` | Report the import outcome only to the live check whose signed identity matches the attested repository, PR, head, run, and workspace. |

`publish` uses only the App token. The handler uses an App token with Checks
write, Actions write, and read access to Contents, Issues, and Pull requests.
Nothing in the handler executes PR code or contributor-provided scripts.

### `tools/forge_import_webhook/`

AWS Lambda handlers used by the reference deployment:

| Module | Purpose |
| --- | --- |
| `receiver.py` | Verify the raw webhook HMAC, bound and validate the click, and enqueue it. |
| `worker.py` | Claim the delivery, revalidate live state, dispatch the attested import under a per-attempt owner, and reconcile ambiguous or unreported attempts with bounded SQS delays. |
| `store.py` | DynamoDB delivery claims, per-check import attempts with an opaque owner fence, and leases. |
| `github_app.py` | App JWT, cached downscoped installation token, and a `urllib` REST client. |

The worker injects that REST client into `forge_import_check` instead of
shelling out to `gh`; it does not execute PR code.

### `.github/workflows/forge-import-check.yml`

Runs on `pull_request_target` (`opened`, `reopened`, `synchronize`,
`ready_for_review`), on Forge bot comments, and by manual dispatch. It checks
out the default branch only, never a PR head, and never runs contributor
tooling. It mints a repository-scoped App token with:

- Checks write (to create and update its own check runs);
- Contents, Issues, and Pull requests read (live PR, comment, and tree data).

### `.github/workflows/benchmark-import-pr.yml`

The existing maintainer import workflow now accepts optional `check_run_id` and
`import_attestation` inputs. A manual `workflow_dispatch` without an attestation
still prepares, publishes, and writes the Actions summary, but it mints no
Checks-write token and writes no check outcome; `inputs.check_run_id` alone is
never a reporting target.

The attested path adds three guards before `prepare`:

1. `verify-dispatch` recomputes the HMAC-SHA256 attestation and binds the
   repository, PR number, report comment ID, check run ID, requester,
   dispatcher, and expiry to the dispatched inputs. The workflow must be
   dispatched by the App identity (`<slug>[bot]`); a human dispatcher cannot
   reuse an attestation. The verified claims are the only source of the
   selected head SHA, run ID, and workspace; they are exported as step outputs
   and passed to `prepare` as `--expected-head-sha`, `--expected-run-id`, and
   `--expected-workspace`, never taken from raw workflow inputs.
2. The requester's live repository permission is re-read with
   `repos/{repo}/collaborators/{login}/permission` and must still be `write`,
   `maintain`, or `admin`. The webhook service checked the same permission, but
   the workflow does not trust a stale claim.
3. `prepare` requires the three pins together and rejects a PR head, selected
   run, or workspace that no longer matches the attested selection before it
   performs any MLflow read or writes plan, patch, or summary artifacts. The
   existing `prepare --actor` path still revalidates maintainership itself, so
   both paths retain the importer's own authorization check.

The job still runs only on `refs/heads/main`, in the protected
`forge-evidence` environment, with the existing concurrency group. The evidence
App token for publication is minted only after `prepare` succeeds and is
limited to Contents and Pull requests write. The separate Checks-write token
and the outcome report are gated on successful attestation verification and use
only the verified step outputs, never raw inputs. `report` re-reads the live
check, requires App and name ownership, and matches its external ID to the
attested repository, PR, head, run, and workspace even when preparation failed
and no plan exists. It does not compare the current PR head, so a later
compatible commit does not prevent reporting a failure to the original check. A
failed import is therefore reported to the check that was clicked, while a
forged or missing attestation produces zero check writes.

The click is a pin, not a subscription: if a newer successful report arrives
while the dispatched run is in flight, the run still imports the execution the
maintainer clicked. It never silently substitutes an older or different run.

## Check states

The check is never a required merge gate. Its conclusion reflects evidence
availability, not recipe validity.

| State | Conclusion | Action | Meaning |
| --- | --- | --- | --- |
| `available` | `action_required` | **Import latest data** | The latest trusted success is importable. Importing it revalidates the source and makes no commit when the evidence already matches. |
| `imported` | `action_required` | **Import latest data** | This head already contains normalized results for the selected run. The action stays available so an intentional reimport (for example a metadata update) is possible; preparation still proves a no-op before any commit. |
| `unavailable` | `neutral` | none | No trusted successful Forge report exists on the PR. |
| `invalid` | `neutral` | none | The latest successful report is malformed, untrusted, or has an unapproved workspace. There is no older fallback. |
| `in_progress` | in progress | none | An import was claimed and dispatched. |
| outcome | `success`, `failure`, or `neutral` | none | Publication, no-op, patch delivery, or failure result. |

The action is opt-in. `forge-import-check.yml` publishes it only when the
repository variable `FORGE_IMPORT_BUTTON_ENABLED` is `true`; otherwise the check
still reports the selected execution but directs maintainers to the manual
dispatch. Enable the variable only after the webhook service is deployed and its
secrets are configured. A check published before the variable was enabled can
retain a visible button because GitHub does not document how to remove one.

Check identity is
`forge-import/v1:<repo>:<pr>:<tag>:<head>`, where `<tag>` is
`<run-id>.<workspace>` for an actionable check, `imported.<run-id>.<workspace>`
for already-imported evidence, and `none` when nothing is actionable. The
reported outcome replaces the body of the check that was clicked, so it always
describes the execution that was actually selected.

Selection uses `forge_report_selection.selected_run`: only
`psap-forge-bot[bot]` reports count, only an explicit success counts, the latest
by `created_at` and ID wins, the MLflow link origin/path and workspace must be
approved, and a malformed latest report blocks the check instead of falling
back to an older run. Repeated reports for the same parent run are the same
execution; the check pins the run ID, not the comment ID, and the newest
comment for that run is used only as the human-readable report link.

## Race and idempotency behavior

- **PR head advanced after publish:** the handler refreshes the check for the
  new head and refuses the stale click (`409`). The action moves to the new
  check; it never imports against a different head.
- **Latest selection changed before the click:** the handler refreshes, then
  refuses with `409`. It does not silently switch to the newer execution.
- **Duplicate webhook deliveries:** the service records an `X-GitHub-Delivery`
  claim in DynamoDB before work. A replay loses the conditional claim and stops.
  The worker also PATCHes the check to `in_progress` and re-reads it before
  dispatching; a concurrent delivery sees the live state and does not dispatch
  again.
- **Attempt ownership and fencing:** every dispatch claim records a random
  16-hex-character attempt owner on the import item and in the check's external
  ID, the attestation, the workflow run title, and the reconciliation message.
  State writes and outcome reports are conditional on that owner, so an older
  worker, reconciler, or workflow run cannot overwrite a newer claim or a check
  that already reported. The owner is opaque and does not authorize anything by
  itself; the signed attestation remains the credential.
- **Claim PATCH or confirmation GET fails before dispatch:** the worker cannot
  know whether the check landed in `in_progress`. It marks the import `unknown`
  and queues a delayed `claim` reconciliation under the same owner instead of
  leaving the check stuck or blindly dispatching twice. Reconciliation looks for
  a workflow run for that exact attempt. If none exists, it reclaims the import
  and dispatches under a fresh owner; if one is active it adopts it; if one
  finished without reporting it restores the action.
- **Accepted but canceled or replaced run:** after a successful dispatch the
  worker queues a bounded `watch`. If the workflow was accepted and then canceled
  or replaced by the PR's concurrency group before it started, no report arrives;
  the watch finds a terminal run without a reported outcome (or no run at all)
  and restores the action with an explicit "did not report an outcome" message.
  This is not reported as a successful or failed import.
- **Ambiguous dispatch outcome:** if the Actions dispatch write times out or
  returns a transport failure, the outcome may be unknown. The worker marks the
  import `unknown`, queues a delayed reconciliation, and matches a recent
  `workflow_dispatch` run by its `(check <id>) attempt <owner>` display title. If
  no run appears and the bounded attempts are exhausted, it restores the action
  with an explicit "outcome unknown" message rather than importing twice.
- **Genuinely running or approval-waiting workflow:** a timeout never unlocks
  the check by itself. Reconciliation only restores the action when the attempt's
  run is terminal without a report or absent entirely. The watch is bounded
  (`MAX_DISPATCH_ATTEMPTS`); after the last scheduled check an active or
  approval-waiting run is left alone and recorded as `unknown`, and no further
  watch is scheduled. Canceling that run afterwards does not restore the action,
  and another click is refused while the check still shows the import in progress.
  The supported recovery is the manual `Import Forge evidence into open PR`
  workflow with this PR number and report comment ID: it is unpinned, needs no
  attestation, and does not rewrite the stuck check. If it pushes an import
  commit, the synchronize publisher creates a fresh check for the new head; if it
  proves a no-op, the old check simply stays, which is harmless because the check
  is never a required merge gate. If action restoration itself keeps failing, the
  import stays in `recovering` under its owner and the manual workflow remains the
  fallback; repair the App Checks permission so normal recovery can resume.
- **Permanent dispatch rejection:** a 4xx from the dispatch API restores the
  action button and records `failed`. It does not leave the check stuck in
  progress.
- **Concurrent imports for one PR:** the workflow concurrency group
  `forge-open-pr-<number>` serializes them; the existing importer also writes
  nothing when the selected evidence already matches.
- **PR closed or head transferred:** no import is dispatched. Fork heads are
  not checked at all because the base repository cannot create a check run for
  them.
- **Publish races on the check:** repeated publishes reuse a check with the
  same pinned selection (ignoring the current attempt owner) and supersede older
  completed checks for the head. An in-progress import is never clobbered by a
  refresh.

## Attestation contract

The webhook service signs this claim set for each dispatch:

```json
{
  "version": 1,
  "repository": "OWNER/REPO",
  "pr_number": 123,
  "comment_id": 456,
  "run_id": "32 lowercase hex characters",
  "workspace": "forge-sandbox",
  "head_sha": "40 lowercase hex characters",
  "check_run_id": 789,
  "attempt_id": "16 lowercase hex characters",
  "requester": "github-login",
  "dispatcher": "app-slug[bot]",
  "delivery": "X-GitHub-Delivery value",
  "issued_at": 1760000000,
  "expires_at": 1760000900
}
```

The token is `base64url(JSON).hex(HMAC-SHA256(secret, base64url(JSON)))` with
`FORGE_IMPORT_DISPATCH_SECRET`. Claims are exact: unknown or missing keys,
signature mismatches, lifetime over 15 minutes, expired tokens, a requester
that is not a plain login, or any mismatch with the dispatched inputs are
rejected. The report step additionally requires the live check's external ID to
carry the same `attempt_id`, so a superseded run cannot report on a newer
attempt. A dispatch without an attestation is treated as the existing manual
maintainer path, which is authorized by the workflow actor and does not own the
check.

## External setup

The approval-gated AWS deployment, App changes, secret population, sequencing,
verification gates, and rollback are in
[Forge import webhook on AWS](forge-import-webhook-aws.md). Deployment is only
through the main-only GitHub OIDC workflow
`.github/workflows/deploy-forge-import-webhook.yml`; there is no supported local
stack deployment. In summary, the
evidence App (`psap-playbooks-evidence`, not the `psap-forge-bot` report bot)
needs:

- repository permissions: Checks write and Actions write, in addition to the
  Contents/Pull requests/Issues permissions already used by evidence workflows;
- a **check_run** event subscription and a webhook URL served by the receiver;
- a webhook secret that matches the deployed `WebhookSecret`;
- an approved installation covering this repository.

The same `FORGE_IMPORT_DISPATCH_SECRET` must exist in the service and in the
protected `forge-evidence` environment. `FORGE_INGEST_APP_SLUG` is
`psap-playbooks-evidence`.

A custom host may instead wrap the CLI handler:

```sh
GH_TOKEN="***REDACTED_SECRET_ASSIGNMENT***" \
FORGE_INGEST_APP_SLUG=psap-playbooks-evidence \
FORGE_IMPORT_WEBHOOK_SECRET=... \
FORGE_IMPORT_DISPATCH_SECRET=... \
MLFLOW_TRACKING_URI=... MLFLOW_WORKSPACE=... \
python3 tools/forge_import_check.py handle-event \
  --payload - --signature "$X_HUB_SIGNATURE_256" --delivery "$X_GITHUB_DELIVERY"
```

The wrapper must pass the exact raw request body on stdin for `--payload -`;
do not re-serialize or reformat the JSON, because the signature covers the
original bytes.

A custom host must set `GH_TOKEN`, reject any event other than `check_run`,
return the tool's `http_status`, avoid logging webhook bodies, and verify the
signature over the exact raw body. The provided AWS worker additionally adds
durable deduplication, leases, attempt ownership, and bounded dispatch
reconciliation. The CLI handler has no durable store: if it crashes or its
confirmation GET fails after the check is marked `in_progress`, a webhook
redelivery cannot recover the check, so an operator must reset that check run
through the App Checks API (or use the AWS worker) before the action can be
retried.

## Deliberate limitations

- Fork PRs publish no check because the check API can only create runs for
  commits in the repository that owns the check suite. Fork imports remain
  available through the existing manual dispatch and patch delivery.
- GitHub does not document a way to remove an action button from an already
  completed check run. Superseded checks may keep a visible button; clicking it
  revalidates live state, refreshes the latest check, and refuses to import a
  different execution. The current check is the one to use.
- The check never launches benchmarks, imports a run older than the latest
  trusted success, or promotes maturity.
- Recovery is bounded, not an unlimited poll. A dispatch that fails transiently
  is reconciled at `RECONCILE_DELAY_SECONDS`, doubling up to
  `MAX_DISPATCH_ATTEMPTS`, and a run still active or waiting for approval at the
  last check is left alone and recorded as `unknown`. A canceled run after that
  bound, or a check whose action cannot be restored, needs a maintainer to
  inspect the PR's Actions runs and retry. The service never claims an outcome it
  could not confirm.
- The action is optional and not a required status check. Adding it to branch
  protection would make a neutral evidence state block merges unrelated to
  evidence, which this design intentionally avoids.

## Verification

```sh
python3 -m pytest tests/test_forge_import_webhook.py \
  tests/test_forge_import_check.py tests/test_open_pr_evidence.py -q
```

The tests cover check payloads and action limits, state mapping, no-fallback
selection, imported-evidence detection, supersession, in-progress protection,
raw and base64 webhook signature verification, event validation, server-side
permission checks, stale head and stale selection races, duplicate reports and
deliveries, conditional DynamoDB claims, attempt-owner fencing, abandoned claim
and canceled-run recovery, active/approval-waiting run retention, partial SQS
batch failures, ambiguous dispatch reconciliation, App JWT/token minting,
attestation binding and expiry, outcome reporting, workflow trust contracts, and
the template's no-VPC,
no-provisioned-concurrency, retention, and least-privilege constraints.
The live App installation, webhook delivery, environment secrets, and an actual
button click remain unverified until the [AWS runbook](forge-import-webhook-aws.md)
is approved and completed.
