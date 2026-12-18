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
| `publish --repository R --pr-number N` | Resolve live PR state and publish an immutable App-owned check run with or without the action. An exact completed publication is a no-op; any other state creates a fresh check run. |
| `handle-event --payload F --signature S --delivery D` | Standalone legacy handler. It has no durable PR owner and cannot admit a run to the production workflow. |
| `verify-dispatch --attestation T ...` | Verify the dispatch attestation, obtain durable admission for the Actions run, and export the authenticated requester and pinned selection as bounded step outputs. |
| `report --repository R --pr-number N --check-run-id I ...` | Report the import outcome only to the live check whose signed identity matches the attested repository, PR, head, run, and workspace. |

`publish` uses only the App token. The handler uses an App token with Checks
write, Actions write, and read access to Contents, Issues, and Pull requests.
Nothing in the handler executes PR code or contributor-provided scripts.

### `tools/forge_import_webhook/`

AWS Lambda handlers used by the reference deployment:

| Module | Purpose |
| --- | --- |
| `receiver.py` | Verify the raw App webhook HMAC and enqueue validated clicks and new PR recovery commands. |
| `worker.py` | Revalidate live GitHub state, own a PR execution, dispatch, admit the Actions run, watch for a terminal outcome, and publish a fresh check when the execution settles. |
| `store.py` | Expiring delivery claims and one durable, non-expiring execution record per repository and PR. |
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

The existing maintainer import workflow accepts optional `check_run_id`,
`attempt_id`, and `import_attestation` inputs. A manual `workflow_dispatch` without App inputs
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
   `--expected-workspace`, never taken from raw workflow inputs. The trusted
   workflow must also reserve its actual numeric Actions run ID with the webhook
   service before outputs are exported. The App path cannot be re-run in
   Actions; a retry requires a fresh button click.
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
and the outcome report are gated on successful attestation verification and admission and use
only the verified step outputs, never raw inputs. `report` re-reads the live
check, requires App and name ownership, and matches its external ID to the
attested repository, PR, head, run, and workspace even when preparation failed
and no plan exists. It does not compare the current PR head, so a later
compatible commit does not prevent reporting a failure to the execution check. A
failed import is therefore reported to the separately created execution check, while a
forged or missing attestation produces zero check writes.

The click is a pin, not a subscription: if a newer successful report arrives
while the dispatched run is in flight, the run still imports the execution the
maintainer clicked. It never silently substitutes an older or different run.

## Check states

The check is never a required merge gate. Its conclusion reflects evidence
availability, not recipe validity. GitHub controls the native icons from status
and conclusion; the publisher cannot supply custom check icons. `success` shows
the green check, `action_required` the attention indicator, and `neutral` /
`skipped` GitHub's neutral / skipped indicators.

| State | Conclusion | Action | Meaning |
| --- | --- | --- | --- |
| `available` | `action_required` | **Import latest data** | The latest trusted success is importable. Importing it revalidates the source and makes no commit when the evidence already matches. |
| `available`, button disabled | `neutral` | none | Data is available; use the manual import workflow. |
| `imported` | `success` | **Import latest data**, when enabled | This head already contains normalized results for the selected run. It stays green even when the button is disabled. An intentional reimport (for example a metadata update) remains possible; preparation still proves a no-op before any commit. |
| `unavailable` | `neutral` | none | No trusted successful Forge report exists on the PR. |
| `not_applicable` | `skipped` | none | The complete live PR file list identifies no recipe-specific benchmark target. This is not a claim that shared changes need no benchmark testing. |
| `invalid` | `neutral` | none | The latest successful report is malformed, untrusted, or has an unapproved workspace. There is no older fallback. |
| consumed action | `neutral` | none | The clicked action has been claimed; a separate execution check records progress. |
| `in_progress` | in progress | none | An execution check was created; dispatch requires durable binding and confirmation. |
| outcome | `success`, `failure`, or `neutral` | none | Publication, no-op, patch delivery, or failure result. |

A trusted report takes precedence over changed-file classification, including on
evidence-only PRs. Without a report, model/recipe edits (including raw intake,
configuration and results) and hardware-profile changes conservatively stay
`unavailable`. Shared CI/tooling/docs-only changes can be `not_applicable` only
after paginating the live changed files and checking their count and unchanged
PR head. Missing, incomplete, duplicate or capped (3000-file) listings cannot
establish that classification.

GitHub permits actions on completed successful checks, but GET responses omit
the actions field. An enabled imported publication therefore uses the exact
title `Latest Forge run already imported — re-import available`; a disabled one
uses `Latest Forge run already imported`. The shared readiness predicate requires
the imported identity, successful conclusion and enabled title together, with no
attempt ID. A successful execution outcome is never a clickable publication;
neither is a consumed neutral check. Ownership, live selection, permission,
readiness and durable admission checks still apply. Readiness changes publish a
fresh immutable check even though both imported variants are green.

The action is opt-in. `forge-import-check.yml` publishes it only when the
repository variable `FORGE_IMPORT_BUTTON_ENABLED` is `true`; otherwise the check
still reports the selected execution but directs maintainers to the manual
dispatch. Successor checks use worker readiness captured at deployment through
`ImportButtonEnabled`. When the deployment override `FORGE_IMPORT_BUTTON_ENABLED`
is unset, the deployment workflow explicitly applies the reviewed template default
(`true`). Leaving the publisher's repository variable unset still hides the button
and does not disable the deployed worker. Keep publisher and worker readiness
aligned through the [approved runbook](forge-import-webhook-aws.md#sequencing).
Older checks can retain visible buttons, but cannot dispatch once superseded.

Check identity is
`forge-import/v1:<repo>:<pr>:<tag>:<head>`, where `<tag>` is
`<run-id>.<workspace>` for an actionable check, `imported.<run-id>.<workspace>`
for already-imported evidence, and `none` when nothing is actionable. A claim
preserves the clicked action's identity and creates a separate `in_progress`
execution check carrying `:<attempt-id>`. Completed checks cannot be reopened
by PATCHing `status: in_progress`; no request sends `conclusion: null`.
A successor adds
`:ready-<previous-attempt-id>` to its own check, so a retried publication can
find a creation whose response was lost. This suffix identifies the creation,
not the authority to dispatch. Regular refresh and click validation both pick
the greatest check ID for the pinned selection, even if a delayed successor
POST from an earlier settlement created it. The durable ownership and release
fences still apply. The workflow reports only on the bound execution check,
which the successor links to (or the original action if creation never bound).

Selection uses `forge_report_selection.selected_run`: only
`psap-forge-bot[bot]` reports count, only an explicit success counts, the latest
by `created_at` and ID wins, the MLflow link origin/path and workspace must be
approved, and a malformed latest report blocks the check instead of falling
back to an older run. Repeated reports for the same parent run are the same
execution; the check pins the run ID, not the comment ID, and the newest
comment for that run supplies the report link. A button-disabled check also
uses that comment ID for the manual workflow instructions, so a different
selected comment creates a fresh check without changing the execution pin.

## Execution ownership and recovery

- The worker revalidates the open PR, current head and selected run, sender
  permission, and the newest App-owned action before starting an import. The
  normal readiness-gated publisher handles PR and Forge report changes.
- One conditional DynamoDB write consumes the clicked check and reserves the
  entire PR, across check IDs and head changes. The row retains `action_check_id`
  for original-click redelivery and recovery. The worker marks that action
  completed/neutral with no actions, then creates an execution check exactly once.
  Only the reserved owner can bind its returned ID into `check_id`, comparing
  attempt, phase, previous check ID, and admission. A separate conditional write
  authorizes the dispatch POST. No delivery retry repeats that POST for the same
  owner. Only delivery records have TTL. An active execution has no lease that
  can expire and release it.
- The worker asks GitHub for the dispatched run ID. Following a lost response,
  it uses the admitted ID, if any, or follows all pages of a listing scoped to
  this workflow and matches the exact attempt title, event, branch and workflow.
  Incomplete reads fail closed. A bounded watch observes terminal reported
  runs; a lost queue handoff retries only the watch. If a run finishes after the
  last watch, refresh the check with the **Forge evidence check** workflow. An
  authorized click on the current action can then settle the old owner once
  GitHub confirms both its terminal run and the outcome on its original check.
  This click only settles the old owner; click the new action to import again.
- Once an attempt is closed, the worker creates or finds a fresh check before
  releasing the PR. It records the successor's ID and release time so older
  checks and clicks already queued before release cannot start an import.
  Publication always uses the current head and latest trusted report. A new
  maintainer click deliberately reimports; identical evidence still makes no
  commit. The original check is never rewritten by recovery or the publisher,
  including when the workflow report PATCH was accepted but its step failed.
  If the PR closes before replacement publication, or the button is enabled
  and no importable report remains, admission stays closed and the owner is
  retained. Once the PR is open with an eligible report, a fresh recovery
  comment for the original check can finish publication and release it.
- Returning to an earlier head or report can reveal a button older than the
  PR's release fence. A fresh authorized click on that selection's newest
  action refreshes the check without dispatching. Click the replacement to
  start another import.

### Recover an abandoned action

On the PR, post a new comment containing `/recover-forge-import <check-id>`,
where `<check-id>` is either the clicked action's numeric ID or the bound
execution check ID (the `(check <id>)` value in its Actions run title).
Before execution creation is confirmed, use the clicked action ID.
Use an ID belonging to that attempt, even if the PR head has moved. The App receives the signed
`issue_comment` event and checks the authenticated author's current `write`,
`maintain`, or `admin` permission and the exact check's durable ownership.
Edited comments are ignored. The command does not cancel a run or dispatch
an import.

Recovery can close a claim that never reserved its dispatch, including execution
creation or confirmation with a lost response; it can also close a positively terminal run even
if the run never reported. An active or approval-waiting run remains owned:
allow it to finish or cancel it and submit a new recovery comment once Actions
shows it completed. Late approval cannot renew an expired attestation.

An uncertain execution-check creation is never replayed or adopted from a
listing. No workflow dispatch occurs until the returned ID is durably bound
and its live identity is confirmed. If GitHub returns 404 for that immediate
confirmation GET, the worker retries the same read twice. The worker logs the
GitHub request IDs for check creation and confirmation. A persistent 404
leaves the attempt in `claiming`: no workflow dispatch was reserved or sent.
The execution check alone is not proof that Actions started; match the check
ID and attempt in the workflow run title. Recovery racing creation/binding revokes
that authority. A timeout, crash, or losing CAS can leave an orphan
`in_progress` check; recovery leaves it intact and publishes a fresh action.
Legacy `claiming` rows without `action_check_id` remain recoverable using their
existing `check_id`, including rows whose old PATCH already wrote the attempt.

For orphan cleanup, first recover the durable owner using the action ID and
verify it is released. Identify the orphan by App, repository/PR, head,
selection, and attempt, and verify that ID was never admitted or dispatched.
With separate operator approval, complete only that orphan as neutral with
no actions; never replay creation, dispatch, or an old attestation. If its
creation arrived after the recovery successor, refresh the current action
after cleanup, then require a fresh click. Never rewrite an unrelated or
terminal outcome check or directly reset the ownership row.

If the dispatch response was lost and no matching run is visible in a complete
listing, wait out the 15-minute authorization and submit a fresh recovery
comment. The conditional close revokes the old run's admission; it does not
assume GitHub never accepted the dispatch. A run that already obtained
admission, or whose ID GitHub returned, must be reconciled against that run;
missing or unreadable run data cannot release it. After recovery, use the
**Import latest data** button on the fresh check, if readiness is enabled.
If delivery to the service failed during an outage, retry with a new comment
after the service recovers.

### Use the manual fallback

Manual dispatch uses the same per-PR Actions concurrency group as button
imports. If the original run is active or waiting for approval, let it finish
or cancel it before starting the manual fallback. The manual workflow does not
update the original check or release an abandoned App execution. A manual
no-op makes no commit and leaves the old check and unavailable action as they
were. Use the recovery comment above to get a fresh action for an abandoned
AWS-owned attempt. The check is not a required merge gate.

The legacy CLI handler leaves no AWS execution record. Switching to the AWS
worker or posting a recovery comment cannot recover a check stranded by the
CLI. If a CLI-dispatched run is active or may still be awaiting approval, do
not reset the check. Confirm the run's state first; once no such run is active,
the manual workflow is available without modifying the legacy check.
The CLI also creates a separate execution check instead of reopening the
action, but this does not add durable concurrency or recovery to that path
(tracked separately in #245).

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
- **check_run** and **issue_comment** subscriptions and the receiver's webhook URL;
- a webhook secret that matches the deployed `WebhookSecret`;
- an approved installation covering this repository.

The same `FORGE_IMPORT_DISPATCH_SECRET` must exist in the service and in the
protected `forge-evidence` environment, which also needs the deployed
`FORGE_IMPORT_ADMISSION_URL`. `FORGE_INGEST_APP_SLUG` is
`psap-playbooks-evidence`.

## Deliberate limitations

- Fork PRs publish no check because the check API can only create runs for
  commits in the repository that owns the check suite. Fork imports remain
  available through the existing manual dispatch and patch delivery.
- The consumed action is marked completed/neutral with `actions: []`.
  Older unconsumed publications may keep a visible button; clicking one is
  refused when a newer actionable check exists for the pinned selection. Use the
  current check.
- The check never launches benchmarks, imports a run older than the latest
  trusted success, or promotes maturity.
- The watch makes at most `MAX_DISPATCH_ATTEMPTS` observations. A known run
  deleted before settlement remains locked if the API cannot confirm its
  terminal state. The manual import workflow is available in that case.
- GitHub does not offer idempotency keys for creating checks. A lost creation
  response followed by a stale listing, or overlapping settlements, can leave
  duplicate successor checks. Only the current action can claim the PR and the
  claim is atomic.
- The action is optional and not a required status check. Adding it to branch
  protection would make a neutral evidence state block merges unrelated to
  evidence, which this design intentionally avoids.

## Verification

```sh
python3 -m pytest tests/test_forge_import_webhook.py \
  tests/test_forge_import_check.py tests/test_open_pr_evidence.py -q
```

The tests cover check payloads and action limits, state mapping, no-fallback
selection, imported-evidence detection, immutable publication and deliberate
reimport, action on/off toggles, newest-check gating, in-progress protection,
raw and base64 webhook signature verification, event validation, server-side
permission checks, stale head and stale selection races, duplicate reports and
deliveries, conditional DynamoDB claims and expression contracts, attempt-owner
fencing, durable watch-handoff retry without a second dispatch, active run
retention, signed recovery, terminal-state and expired-admission recovery,
late reports after the final watch, successor creation racing a later
settlement, actions below the release fence on a restored head,
closed-PR recovery and reopening, recovery interrupted by report changes,
recovery racing a stale outcome read, partial SQS batch failures,
App JWT/token minting, attestation binding and expiry, outcome reporting,
workflow trust contracts, and the template's no-VPC, no-provisioned-concurrency,
retention, and least-privilege constraints.
The live App installation, webhook delivery, environment secrets, and an actual
button click remain unverified until the [AWS runbook](forge-import-webhook-aws.md)
is approved and completed.
