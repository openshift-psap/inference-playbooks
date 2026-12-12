# Share one Forge import processor between the Lambda worker and the CLI

Status: proposed
Tracking issue: #231
Implementation PR: none yet

This plan lands as its own follow-up PR, based on the `plans/` convention
introduced in #244. It does not implement the refactor and does not authorize a
deployment.

## Scope

Both Forge import entry points currently implement the same check-and-dispatch
sequence:

- The SQS worker in `tools/forge_import_webhook/worker.py` (`_dispatch`,
  `_dispatch_claimed`, `_ambiguous`, `_reconcile`, `find_dispatch_run`) with
  DynamoDB claims, lease ownership, reconciliation, and requester-permission
  checks.
- The CLI `handle-event` path in `tools/forge_import_check.py`, which repeats
  live PR, pinned-selection, permission, check-identity, in-progress, and
  dispatch-confirmation checks synchronously, with no durable claim across
  deliveries.

This plan extracts a single import request processor and makes both entry
points thin adapters around it. The processor owns:

- Envelope validation and the pinned-selection, live-head, requester
  permission, check-run identity, and workspace checks.
- The per-delivery claim and the per-import claim, including lease ownership,
  status transitions, retry, and reconciliation bounds.
- Check state transitions, dispatch, and dispatch confirmation.
- Missing-configuration refusal before any claim or dispatch.

Dependencies are injected into the processor rather than reached through
module state: a GitHub client, a claim/state store, a queue, a secrets reader,
a clock, and the import settings. The current `forge_import_check.github = ...`
module patch is replaced by that injected client.

Adapters keep only transport concerns:

- **Lambda SQS adapter**: decodes each record, validates the message body and
  envelope, invokes the processor, and maps retryable failures to
  `batchItemFailures` while acknowledging permanent and validation failures.
- **CLI adapter**: verifies the raw webhook HMAC (`X-Hub-Signature-256`) over
  the exact request body before parsing, builds the same request envelope, and
  invokes the same processor.

The manual Actions import path (`.github/workflows/benchmark-import-pr.yml`)
stays available and unchanged as an operational fallback.

## Non-goals

- Changing the check UI, action label, or user-facing state names.
- Changing manual-importer authorization, artifact validation, evidence
  selection, or publication semantics.
- Adding, resizing, or redesigning AWS resources; changing IAM; deploying the
  Lambda, API Gateway, table, or queue.
- Introducing a new authentication mechanism. A login supplied in a payload is
  never proof of authorization.
- Implementing the refactor, or fixing #234 issues, in this plan PR.

## Design

### One request envelope

Define a versioned import request envelope shared by both adapters: repository,
pull request number, head SHA, check-run ID, pinned run ID, workspace, report
comment ID, requester login, delivery ID, source (`lambda` or `cli`), and the
dispatch or reconcile stage with its attempt number. Envelope validation is
part of the processor, so an adapter cannot smuggle in an unchecked field.

### Processor and ports

The processor is a pure orchestration unit over injected ports:

- `github` — the App-authenticated API client (method, endpoint, payload), with
  pagination support.
- `store` — the durable claim/state store with the existing conditional-write
  claim, lease, and status operations.
- `queue` — the producer for reconcile messages.
- `secrets` — the dispatch-secret reader.
- `clock` — the single time source.
- `settings` and `metrics` — repository, workflow, dispatch ref, retry and
  lease bounds, and outcome emission.

The Lambda runtime composes these from its settings as it does today. The CLI
composes them from configuration for the same table and queue. No global module
mutation is used to bind the GitHub client.

### Claims, ownership, and concurrency

Both adapters use the same keys and the same conditional writes:

- A delivery claim keyed by the webhook delivery ID.
- An import claim keyed by repository, pull request, head SHA, and check-run ID.

Because both entry points write the same DynamoDB item, a CLI delivery and a
Lambda delivery that describe the same request race to one conditional claim;
exactly one proceeds and the other reports a duplicate/skip outcome. Lease
ownership remains explicit: only the claim owner patches the check, dispatches,
and records the outcome, and an expired lease can be reclaimed by reconciliation
under the existing bounds.

Retryable transport failures keep their current meaning. Ambiguous dispatch —
where the workflow-dispatch write may or may not have landed — is enqueued on
the **same** reconcile queue with the same message shape and delayed retry,
regardless of which adapter observed it. Reconciliation revalidates the live
head and pinned selection, resolves to the existing workflow run when one is
found, and fails closed when the limit is reached or the PR moved.

### Authentication and authorization

The processor always resolves the requester through the repository permission
API and requires `admin`, `maintain`, or `write`. The requester login is carried
as data for audit and outcome reporting; it never authorizes by itself. The CLI
adapter must not trust a payload `sender` beyond what the processor revalidates,
and must reject unknown or `ghost` logins before dispatch.

### CLI durability requirement

The CLI path requires the configured durable DynamoDB claim store and SQS queue,
plus the dispatch secret. If any of them is missing, the processor fails before
claiming or dispatching, with an actionable error. There is no in-memory,
check-status-only, or single-process fallback: those are weaker than the Lambda
path and would reintroduce duplicate dispatch under concurrent deliveries.

### Packaging and deployment wiring

The shared processor becomes part of the Lambda package dependency closure.
`infra/forge-import-webhook/build.py` (and its requirements/closure test) must
include the new module, and the main-only path filters in
`.github/workflows/deploy-forge-import-webhook.yml` must include it so a change
to the processor triggers a package build. This is packaging and filter wiring
only; no deployment is performed by the refactor PR.

## Dependencies

- **#234** (open, draft) — introduces the check publisher, webhook receiver,
  SQS worker, DynamoDB delivery/import claims, queue, packaging, and deployment
  workflow that this plan refactors. The refactor targets the code that lands
  there.
- **#234 prerequisites that must not be deferred into the refactor:** fixes for
  the authenticated outcome target and for stuck-import recovery. The
  refactor preserves their behavior and tests rather than absorbing unfinished
  fixes.
- **Pinned selection guard** is already present at `4daa063` ("Pin the attested
  import selection before preparation"). The refactor must keep pin
  revalidation and the atomic expected-head publication guard intact.
- **Live infrastructure**: the same DynamoDB table and SQS queue must be
  configured for the CLI path. Provisioning stays with #234's approval process;
  this plan assumes it, it does not create it.
- **Tracking**: #231. A separate tracking issue is not needed; this plan and
  the implementation PR link #231 and #234.

## Acceptance

- One processor owns the import request flow; neither adapter re-implements
  selection, permission, claim, confirmation, or reconciliation.
- Adapter equivalence: the same logical request produces the same envelope and
  the same outcome through the CLI and the SQS adapter.
- Duplicate and concurrent requests — including one CLI and one Lambda delivery
  for the same check — produce exactly one claim and one dispatch; the loser
  reports a duplicate/skip outcome without mutating the check or dispatching.
- Tests cover:
  - non-maintainer, unknown, and `ghost` requesters refused;
  - stale head and stale/changed pinned selection refused and refreshed;
  - failed dispatch confirmation restoring the action instead of leaving the
    check in progress;
  - recovery after an ambiguous dispatch through the shared reconcile queue;
  - missing table, queue, or dispatch-secret configuration failing before any
    dispatch;
  - the existing preparation pin and atomic publication tests, unchanged.
- The manual Actions import path still works and its tests pass.
- The Lambda package closure contains the shared processor, and the deployment
  path-filter test covers it.
- No IAM, resource, or environment setting changes are required to merge the
  refactor.

## Decisions

- **Extract one processor rather than keep two implementations.** The CLI
  duplicate is already drifting from the worker; one owner is the only way to
  keep claim, retry, and reconciliation semantics identical.
- **CLI must use the same durable infrastructure.** Rejected an in-memory or
  check-status-only claim: it does not deduplicate across hosts or concurrent
  deliveries and would make the CLI path weaker than the Lambda path.
- **Ambiguous dispatch reuses the queue.** Rejected synchronous retry in the
  CLI: it has no durable reconciliation and can double-dispatch.
- **Authorization is always a server-side permission lookup.** Rejected
  treating the payload login, the App identity, or the dispatching actor as
  proof of the requester's permission.
- **No infrastructure redesign as part of the refactor.** Rejected folding new
  tables, IAM, or deployment changes into this work; they would obscure the
  behavioral equivalence the acceptance tests are meant to prove.
- **Open:** whether the CLI path runs as a maintainer workstation tool or a
  hosted webhook endpoint in the long term. Either deployment keeps the same
  configuration contract above; the refactor does not choose between them.
