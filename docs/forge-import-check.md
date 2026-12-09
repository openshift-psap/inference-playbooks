# Forge import check action

**Status: implementation is in review. The GitHub App webhook handler described
below is not hosted by this repository, and the live App, environment, and
end-to-end click have not been exercised. Treat this page as the deployment
contract, not as proof that the button works on the live repository.**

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

No webhook service is deployed by this repository. See
[external setup](#external-setup) for the required contract.

## Components

### `tools/forge_import_check.py`

| Command | Purpose |
| --- | --- |
| `publish --repository R --pr-number N` | Resolve live PR state, create/update/supersede the App-owned check run, and attach or omit the action. |
| `handle-event --payload F --signature S --delivery D` | Verify the webhook HMAC, revalidate the click against live GitHub state, mark the check in progress, then dispatch the import workflow. |
| `verify-dispatch --attestation T ...` | Required check-side verification of the dispatch attestation; prints the authorized requester login. |
| `report --repository R --check-run-id I ...` | Report the import outcome on the check that was clicked. |

`publish` uses only the App token. The handler uses an App token with Checks
write, Actions write, and read access to Contents, Issues, and Pull requests.
Nothing in the handler executes PR code or contributor-provided scripts.

### `.github/workflows/forge-import-check.yml`

Runs on `pull_request_target` (`opened`, `reopened`, `synchronize`,
`ready_for_review`), on Forge bot comments, and by manual dispatch. It checks
out the default branch only, never a PR head, and never runs contributor
tooling. It mints a repository-scoped App token with:

- Checks write (to create and update its own check runs);
- Contents, Issues, and Pull requests read (live PR, comment, and tree data).

### `.github/workflows/benchmark-import-pr.yml`

The existing maintainer import workflow now accepts optional `check_run_id` and
`import_attestation` inputs. The manual `workflow_dispatch` path is unchanged.

The attested path adds three guards before `prepare`:

1. `verify-dispatch` recomputes the HMAC-SHA256 attestation and requires the
   repository, PR number, report comment ID, run ID, workspace, head SHA, check
   run ID, requester, dispatcher, and expiry to match the dispatched inputs.
   The workflow must be dispatched by the App identity (`<slug>[bot]`); a human
   dispatcher cannot reuse an attestation.
2. The requester's live repository permission is re-read with
   `repos/{repo}/collaborators/{login}/permission` and must still be `write`,
   `maintain`, or `admin`. The webhook service checked the same permission, but
   the workflow does not trust a stale claim.
3. The existing `prepare --actor` path revalidates maintainership itself, so
   both paths retain the importer's own authorization check.

The job still runs only on `refs/heads/main`, in the protected
`forge-evidence` environment, with the existing concurrency group. The evidence
App token for publication is minted only after `prepare` succeeds and is
limited to Contents and Pull requests write. A separate Checks-write token is
minted to report the outcome even when an earlier step failed, so a failed
import does not leave the check stuck in progress.

The click is a pin, not a subscription: if a newer successful report arrives
while the dispatched run is in flight, the run still imports the execution the
maintainer clicked. It never silently substitutes an older or different run.

## Check states

The check is never a required merge gate. Its conclusion reflects evidence
availability, not recipe validity.

| State | Conclusion | Action | Meaning |
| --- | --- | --- | --- |
| `available` | `action_required` | **Import latest data** | The latest trusted success is importable and not yet in this head. |
| `imported` | `neutral` | none | This head already contains result directories for the selected run. |
| `unavailable` | `neutral` | none | No trusted successful Forge report exists on the PR. |
| `invalid` | `neutral` | none | The latest successful report is malformed, untrusted, or has an unapproved workspace. There is no older fallback. |
| `in_progress` | in progress | none | An import was claimed and dispatched. |
| outcome | `success`, `failure`, or `neutral` | none | Publication, no-op, patch delivery, or failure result. |

Check identity is
`forge-import/v1:<repo>:<pr>:<tag>:<head>`, where `<tag>` is
`<run-id>.<workspace>` for an actionable check, `imported.<run-id>.<workspace>`
for already-imported evidence, and `none` when nothing is actionable. The
reported outcome replaces the body of the check that was clicked, so it always
describes the execution that was actually selected.

Selection uses `ingest_forge.selected_run` unchanged: only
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
- **Duplicate webhook deliveries:** the handler PATCHes the check to
  `in_progress` and re-reads it before dispatching. A concurrent or repeated
  delivery sees `in_progress` and returns `202` without dispatching again.
- **Concurrent imports for one PR:** the workflow concurrency group
  `forge-open-pr-<number>` serializes them; the existing importer also writes
  nothing when the selected evidence already matches.
- **PR closed or head transferred:** no import is dispatched. Fork heads are
  not checked at all because the base repository cannot create a check run for
  them.
- **Publish races on the check:** repeated publishes reuse a check with the
  same external ID and supersede older completed checks for the head. An
  in-progress import is never clobbered by a refresh.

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
rejected. A dispatch without an attestation is treated as the existing manual
maintainer path, which is authorized by the workflow actor.

## External setup

These steps are **not performed by this repository and are not verified**:

1. Register or extend the evidence GitHub App (`psap-forge-bot`) with:
   - repository permissions: Checks write, Actions write, Contents write,
     Pull requests write, Issues read, Metadata read;
   - **Subscribe to events:** `check_run`;
   - a webhook URL owned by a service with network access to the GitHub API;
   - a webhook secret stored at the service as `FORGE_IMPORT_WEBHOOK_SECRET`
     and used to verify `X-Hub-Signature-256` over the raw body.
2. In the repository or `forge-evidence` environment, set:
   - variable `FORGE_INGEST_APP_SLUG` (for example `psap-forge-bot`);
   - variable `FORGE_INGEST_APP_CLIENT_ID` and secret
     `FORGE_INGEST_APP_PRIVATE_KEY` (already used by the evidence workflows);
   - variables `MLFLOW_TRACKING_URI` and `MLFLOW_WORKSPACE`;
   - secrets `MLFLOW_USERNAME`, `MLFLOW_PASSWORD`;
   - secret `FORGE_IMPORT_DISPATCH_SECRET` in both the webhook service and the
     protected `forge-evidence` environment.
3. Keep the `forge-evidence` environment's deployment branch policy restricted
   to `main`, and make sure the webhook service can dispatch
   `benchmark-import-pr.yml` on `refs/heads/main` (the App needs Actions write
   or a separate installation token with that scope).
4. The publisher job also uses `forge-evidence` because that is where the App
   private key lives. If the environment has required reviewers, every publish
   waits for approval and the button appears late. Either exempt this workflow
   from the manual-review rule or move only the check-publishing App credential
   to a repository-level secret with Checks write. Do not weaken the import
   job's environment protection.
5. Cover the service with `X-GitHub-Delivery` deduplication as a second line of
   defense. The check state guard already makes a repeated dispatch a no-op,
   but delivery IDs make retries cheap and observable.

The webhook service is a thin wrapper around:

```sh
GH_TOKEN=<installation token> \
FORGE_INGEST_APP_SLUG=psap-forge-bot \
FORGE_IMPORT_WEBHOOK_SECRET=... \
FORGE_IMPORT_DISPATCH_SECRET=... \
MLFLOW_TRACKING_URI=... MLFLOW_WORKSPACE=... \
python3 tools/forge_import_check.py handle-event \
  --payload - --signature "$X_HUB_SIGNATURE_256" --delivery "$X_GITHUB_DELIVERY"
```

It must set `GH_TOKEN` (or otherwise authenticate `gh`) with the App
installation token, reject any event other than `check_run`, and return the
`http_status` from the tool's JSON result. It must not expose credentials to
the PR branch, log webhook bodies wholesale, or accept a webhook without a valid
signature.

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
- The action is optional and not a required status check. Adding it to branch
  protection would make a neutral evidence state block merges unrelated to
  evidence, which this design intentionally avoids.

## Verification

```sh
python3 -m pytest tests/test_forge_import_check.py tests/test_open_pr_evidence.py -q
```

The tests cover check payloads and action limits, state mapping, no-fallback
selection, imported-evidence detection, supersession, in-progress protection,
webhook signature verification, event validation, server-side permission
checks, stale head and stale selection races, duplicate reports/deliveries,
attestation binding and expiry, outcome reporting, and workflow trust contracts.
The live App installation, webhook delivery, environment secrets, and an actual
button click remain unverified until the external setup above is completed.
