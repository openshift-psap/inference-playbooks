# Forge import webhook on AWS

**Status: deployable assets are in review. Nothing in this document has been
deployed, and the live App webhook, secrets, and end-to-end click are not yet
verified. Do not apply the mutating steps below until the repository owner
approves the deployment runbook.**

This directory is the reference hosting for the GitHub App webhook behind the
**Import latest data** check action. The check contract is
[Forge import check action](forge-import-check.md).

## Why a service is required

GitHub delivers `check_run.requested_action` only to the GitHub App that created
the check run. GitHub Actions suppresses `check_run` workflows for heads that
already have Actions check suites, so the button handler cannot be a workflow.
The trusted workflow publishes the App-owned check; this service receives the
click and dispatches the trusted import workflow.

## Architecture

```text
GitHub App check_run and issue_comment webhooks
        |
        v
API Gateway HTTP API  POST /github/webhook      GET /health
        |                                       (public HTTPS, no VPC)
        v
Receiver Lambda  (256 MB, 10 s)
  - verify X-Hub-Signature-256 over the raw body (or decoded base64)
  - bound body size to 200 KB (below the 256 KB SQS message limit), event
    type, action, repository, and click or recovery identity
  - enqueue {delivery, received_at, event, stage, payload}; never log the payload
        |
        v
SQS import queue  (visibility 360 s, 4-day retention, 5 receives -> DLQ)
        |
        v
Worker Lambda  (512 MB, 60 s, unreserved; SQS max concurrency 5,
                partial batch failures)
  - DynamoDB delivery claim (duplicate/retry control)
  - live PR head, current selected run, requester permission, live check
  - one non-expiring DynamoDB execution owner per repository and PR
  - PATCH only the clicked check to in_progress, then reserve dispatch
    of benchmark-import-pr.yml with a short-lived HMAC attestation
  - persist the returned Actions run ID, or reconcile an ambiguous response
    using a bounded watch and paginated, exact attempt lookup
  - accept a signed run admission at POST /github/forge-import-admission
  - reconcile a maintainer's recovery comment, create a successor check,
    and release ownership without updating the original check
        |
        v
Trusted Actions workflow on refs/heads/main
  - verifies the attestation and dispatcher, reserves its numeric run ID,
    then checks live requester permission, pinned comment and exact prepared head
  - imports evidence, commits or returns a patch, and reports on the check
```

The worker reuses the same pure-Python primitives as
`tools/forge_import_check.py` and `tools/forge_report_selection.py`; it does not
shell out to `gh`. `boto3` comes from the Python 3.12 Lambda runtime.
`cryptography` is vendored from pinned manylinux wheels for the App JWT.

## Resources created by the service stack

| Resource | Purpose | Bound |
| --- | --- | --- |
| API Gateway HTTP API + `$default` stage | Webhook receiver and signed run admission | 5 rps on each POST route; 20 webhook / 10 admission burst |
| Receiver Lambda + log group | HMAC verification and enqueue | 256 MB, 10 s, reserved concurrency 4, 14-day logs |
| Worker Lambda + log group | Validation, dispatch, reconciliation | 512 MB, 60 s, unreserved, 14-day logs |
| SQS queue + DLQ | Durable delivery and retry visibility | 4-day retention, 5 receives, SQS-managed encryption |
| DynamoDB table | Delivery dedup and PR execution ownership | on-demand, `pk` partition key, delivery TTL only |
| Secrets Manager: webhook | GitHub webhook HMAC | generated, retained |
| Secrets Manager: dispatch | Attestation HMAC | generated, retained |
| IAM roles | Least privilege per function | no wildcard actions, no VPC |
| 6 CloudWatch alarms | Receiver and worker errors, webhook failures, worker retries, queue age, DLQ depth | optional SNS actions |

The stack does **not** create a VPC, NAT gateway, KMS key, provisioned
concurrency, or an internet-facing load balancer. Lambda reaches GitHub and
Secrets Manager through the public AWS service endpoints.

### Concurrency model

Only the synchronous receiver reserves concurrency (`ReceiverReservedConcurrency`,
default 4). GitHub expects a webhook acknowledgement within roughly 10 seconds;
the reservation bounds burst handling, but it does not guarantee capacity or
latency, and the receiver does no GitHub work — it verifies the HMAC and
enqueues.

The worker is asynchronous and unreserved. `ImportQueueMaximumConcurrency`
(default 5, minimum 2 to match the Lambda SQS event-source API) caps how many
SQS pollers invoke it; that is event-source scaling, not allocated function
capacity. Imports may therefore queue and start later than the click. Nothing
uses warm pools or provisioned concurrency, so a cold start is normal and
acceptable on both functions.

### Cost

At two imports per PR and low webhook volume, the estimate is **about $2–$5 per
month** in `us-east-1`, excluding free-tier assumptions:

- Secrets Manager: three secrets (webhook, dispatch, App credentials) at about
  $0.40 each per month: ~$1.20.
- CloudWatch alarms: four standard alarms at about $0.10–$0.30 each: ~$0.40–$1.20.
- Lambda, API Gateway, SQS, DynamoDB, S3, and logs: normally well under $1 at
  this volume.
- No NAT gateway or VPC interface endpoint hourly charges.

Secrets Manager and alarms dominate the bill. Review current regional pricing
before approval.

## Repository assets

```text
infra/forge-import-webhook/
  bootstrap-template.yaml   # retained private artifact bucket (deploy first)
  template.yaml             # service stack
  build.py                  # deterministic Lambda zip builder
  requirements.txt          # pinned vendored dependencies
infra/github-oidc/
  forge-import-webhook-deploy-role.yaml  # OIDC identity bootstrap (separate approval)
.github/workflows/
  deploy-forge-import-webhook.yml        # the only deployment path
tools/forge_import_webhook/
  receiver.py               # API Gateway handler
  worker.py                 # SQS handler
  envelope.py               # raw/base64 HMAC and click validation
  github_app.py             # App JWT, cached installation token, REST client
  store.py                  # DynamoDB delivery claims and PR execution ownership
  queue.py                  # SQS producer and embedded metrics
  settings.py               # bounded environment parsing
  runtime.py                # container-cached dependency wiring
tests/test_forge_import_webhook.py
```

## Deployment path: GitHub Actions OIDC only

There is no supported local deployment command for this service. Both the
artifact bucket stack and the service stack are created and updated only by
`.github/workflows/deploy-forge-import-webhook.yml` after a reviewed merge to
`main`. The workflow assumes an AWS role with GitHub OIDC; it never stores AWS
access keys.

### Trigger scope

The workflow runs only for a `push` to `main` that changes one of these paths:

- `infra/forge-import-webhook/**` — service and artifact templates, packaging,
  pinned runtime requirements;
- `tools/forge_import_webhook/**` — Lambda handlers and runtime modules;
- `tools/forge_import_check.py` — shared check/dispatch/attestation runtime;
- `tools/forge_report_selection.py` — shared trusted report selection;
- `.github/workflows/deploy-forge-import-webhook.yml` — the deployment workflow
  itself.

The last entry is the only non-runtime path. A change to deployment mechanics
must be exercised by the same reviewed gate. There is no `schedule`, no
unfiltered push, and no `workflow_dispatch`; recovery is a reviewed revert or a
separate explicitly approved change, not a manual deploy.

The path list matches the package and stack inputs. `build.py` bundles
`tools/forge_import_webhook/`, `tools/forge_import_check.py`, and
`tools/forge_report_selection.py`; the stack reads
`infra/forge-import-webhook/template.yaml`, `bootstrap-template.yaml`, and
`requirements.txt`. Other tools such as `tools/ingest_forge.py` are not in the
deployment artifact. A contract test fails if a bundled first-party input is not
covered by the path list.

### Workflow jobs and gate

`package` checks out the pushed SHA, builds the deterministic zip with Python
3.12, and uploads it as a short-lived workflow artifact. It has no AWS
credentials and only `contents: read`.

`deploy` has `contents: read` and `id-token: write` at job scope. It runs in the
protected `forge-import-webhook-production` environment, which requires a
reviewer and allows deployment only from `main`. After approval it:

1. assumes `FORGE_WEBHOOK_DEPLOY_ROLE_ARN` with OIDC;
2. refuses an App credentials secret whose account, region, partition, or
   name prefix does not match the assumed deployment identity;
3. deploys `forge-import-webhook-artifacts` with the CloudFormation execution
   role;
4. uploads the content-addressed zip to the retained artifact bucket;
5. deploys or updates `forge-import-webhook`, passing the package SHA as both
   `LambdaCodeKey` and `ServiceVersion`.

The environment approval is a deployment authorization, not a manual CLI
deployment. No AWS access key or long-lived credential is stored in GitHub.

### Identity prerequisite (applied once)

AWS cannot trust GitHub OIDC without an existing account identity, and this
repository cannot bootstrap that trust unauthenticated. The reviewed definition
is `infra/github-oidc/forge-import-webhook-deploy-role.yaml`. An account
administrator applied it once through the IAM API, not by deploying an identity
stack from a workstation and not by the application deployment workflow. The
template remains the source of truth for later reviewed changes.

The applied identity uses the deployment account and region and consists of:

- an existing `token.actions.githubusercontent.com` OIDC provider, reused
  unchanged (client ID `sts.amazonaws.com`);
- `forge-import-identity-github-deploy`, trusted for exactly
  `repo:openshift-psap/inference-playbooks:environment:forge-import-webhook-production`
  with audience `sts.amazonaws.com`;
- `forge-import-identity-cfn-execution`, trusted only by
  `cloudformation.amazonaws.com`;
- `forge-import-identity-lambda-boundary`, a customer managed policy attached
  as the permissions boundary of the generated Lambda roles.

The GitHub role may upload under `forge-import-webhook/`, manage only
`forge-import-webhook-artifacts` and `forge-import-webhook`, read the template
summary, and pass only the execution role. It cannot create IAM roles, change
role trust, or pass any other role. The execution role manages only resources
named for `forge-import-webhook` and cannot modify the identity roles: the
`forge-import-identity` namespace is distinct from the service stack name.

The generated receiver and worker roles carry the boundary, and the execution
role may create or update them only when the request includes that boundary and
the `forge-import-managed=true` tag. It cannot remove a boundary from a role. Even if an inline function policy were
changed, the boundary limits runtime access to the functions' log groups, the
`forge-import-webhook-` secret prefix, the idempotency table, and the import
queue. The secret prefix covers both generated secrets and the pre-created App
credentials secret, which is a deployment input and therefore not known when the
boundary is created; name that secret with the `forge-import-webhook-` prefix.

This is not a blanket least-privilege claim. Some actions are account-scoped
because the APIs do not support resource-level scoping, or because of an AWS
limitation:

- `logs:DescribeLogGroups` and `secretsmanager:GetRandomPassword` have no
  resource type.
- `lambda:CreateEventSourceMapping` is account-scoped but limited by an
  `ArnLike` condition on `lambda:FunctionArn` to the worker function.
- `cloudformation:GetTemplateSummary` has no resource type; it is a separate
  read-only statement in the deploy role, region-conditioned.
- API Gateway v2 creation is limited by `apigateway:Request/ApiName` and API
  update/delete by `apigateway:Resource/ApiName` to
  `forge-import-webhook-webhook`. Route, integration, stage, and deployment
  mutations are limited to the region and the matching subresource path, but
  the nested resource ARNs do not expose an API-name condition key, so the
  execution role could target another HTTP API's nested resources. Treat that
  as a residual broadening, not least privilege.
- Artifact-bucket management is limited to the exact retained bucket. The
  deploy role can upload only under the artifact prefix; the execution role
  has direct identity-policy permissions to read packaged objects under that
  prefix for the Lambda code URL, but no direct object-write grant. The
  execution role can manage the bucket policy with `s3:PutBucketPolicy`, which
  can grant object-write access subject to external policy restrictions.

Because the OIDC subject is environment-scoped and contains no `ref`, the
`forge-import-webhook-production` environment branch policy is what makes the
trust main-only. The environment is configured with **Selected branches** and
only `main`, required reviewer `thameem-abbas`, and administrator bypass
disabled. `prevent_self_review` is left off so a solo maintainer can still
approve; enable it and add a second reviewer if an independent four-eyes gate is
required.

Identity template inputs (defaults apply unless the organization uses different
stack names):

| Parameter | Default / value |
| --- | --- |
| `GitHubOidcProviderArn` | Existing provider for `token.actions.githubusercontent.com` |
| `GitHubRepository` | `openshift-psap/inference-playbooks` |
| `EnvironmentName` | `forge-import-webhook-production` |
| `IdentityRolePrefix` | `forge-import-identity` |
| `ArtifactStackName` | `forge-import-webhook-artifacts` |
| `ServiceStackName` | `forge-import-webhook` |
| `ArtifactPrefix` | `forge-import-webhook/` |

Discover an existing provider without changing it:

```sh
aws iam list-open-id-connect-providers \
  --query "OpenIDConnectProviderList[?contains(Arn, 'token.actions.githubusercontent.com')].Arn" \
  --output text
```

Do not create a second provider or a local deployment path for it. If the
identity must be recreated in another account, use the reviewed template through
the approved administrative process and re-run the policy validation below.

The identity was checked with `aws cloudformation validate-template`,
`aws accessanalyzer validate-policy` (no errors), and IAM policy simulation for
positive and negative cases: own stack versus another stack, exact execution
role versus another role, exact function/queue/table/bucket/API names versus
other names, and role creation with versus without the required boundary.
`tests/test_forge_deploy_workflow.py` keeps these contracts in CI.

The execution policy includes the exact
`forge-import-webhook-receiver-webhook-failed` and
`forge-import-webhook-worker-record-retry` alarm ARNs. On 2026-12-11, the approved
identity update was applied through the IAM API in account `194365112018`
(`us-east-1`): both alarm ARNs and artifact-prefix `s3:GetObject` were added,
and `iam:DeleteRolePermissionsBoundary` was removed. Both inline policies
were read back and matched the reviewed source. Access Analyzer returned no
findings; IAM simulations allowed the intended artifact/alarm resources and
denied unrelated resources and boundary removal. This did not deploy the service.

Do not grant the runtime Lambda roles deployment permissions. The deploy roles
are separate from the execution roles created by the service stack.

### Required environment settings

The protected `forge-import-webhook-production` environment now has required
reviewer `thameem-abbas`, a `main`-only deployment branch policy, and
administrator bypass disabled. These non-secret variables are set:

| Variable | Purpose | Set now |
| --- | --- | --- |
| `FORGE_WEBHOOK_DEPLOY_ROLE_ARN` | OIDC deploy role | yes |
| `FORGE_WEBHOOK_CFN_ROLE_ARN` | CloudFormation execution role | yes |
| `FORGE_WEBHOOK_AWS_REGION` | Deployment region (`us-east-1`) | yes |
| `FORGE_WEBHOOK_LAMBDA_BOUNDARY_ARN` | Lambda permissions boundary | yes |
| `FORGE_WEBHOOK_APP_SECRET_ARN` | Pre-created App credentials secret ARN | no |
| `FORGE_WEBHOOK_APP_CLIENT_ID` | Evidence App client ID | no |
| `FORGE_WEBHOOK_INSTALLATION_ID` | App installation ID | no |
| `FORGE_WEBHOOK_MLFLOW_TRACKING_URI` | Approved MLflow tracking URI | no |
| `FORGE_WEBHOOK_MLFLOW_WORKSPACE` | Approved default workspace | no |
| `FORGE_WEBHOOK_ALARM_TOPIC_ARN` | Optional approved SNS topic ARN | no |

The deploy job refuses to start if any required variable is empty, so the
remaining rows must be supplied before the first deployment can pass its
preflight. They are configuration, not secrets. Do not put App private keys or
webhook secrets in variables; the App credentials secret and the generated
dispatch secret stay in Secrets Manager and the protected `forge-evidence`
environment.

The App credentials secret must already exist in the deployment account and
region and must be named with the `forge-import-webhook-` prefix so the Lambda
permissions boundary covers it. The stack parameter pattern enforces the ARN
shape and that prefix, and the deployment workflow compares the ARN's
account, region, and partition with the assumed deployment identity before it
deploys any stack. A correctly named secret passes these checks without
granting the deployment role access to its value. It is secret material, not
a stack deployment;
create and populate it through the approved secret-management process, never
by printing the key. The workflow receives only its ARN. An approved operator
or secret pipeline prepares:

```json
{"client_id": "<client id>", "private_key": "-----BEGIN PRIVATE KEY-----\n...\n-----END PRIVATE KEY-----\n"}
```

Do not paste the key into a workflow, issue, PR, terminal transcript, or shell
command that is logged.

### First deployment

After the identity prerequisite exists, the App credentials secret is present,
and all required environment variables are set:

1. Merge the reviewed workflow, runtime, and stack changes to `main`.
2. The path-filtered workflow builds the package, waits for environment
   approval, deploys the artifact stack, uploads the zip, and deploys the
   service stack.
3. Read `WebhookUrl`, `AdmissionUrl` and the secret ARNs from the stack outputs
   (not secret values). The admission route adds a route-scoped API Gateway
   invoke permission on the worker; the existing deployment policy covers
   that permission and the new route/integration. Lambda IAM actions and
   secret access are unchanged.

No local `aws cloudformation deploy`, SAM deploy, or equivalent is a supported
path for this stack.

### Configure the GitHub App (approval required)

In the App settings for `psap-playbooks-evidence`:

1. Add **repository permissions**: Checks write and Actions write. Existing
   Contents, Issues, and Pull requests permissions stay as they are for the
   evidence workflows; the worker's installation token is downscoped to
   Actions write, Checks write, and read-only Contents/Issues/Pull requests.
2. Subscribe to **check_run** and **issue_comment** events. `issue_comment`
   uses the existing Issues read permission.
3. Set the webhook URL to the `WebhookUrl` output and the webhook secret to the
   value in `WebhookSecretArn`. Read it in the Secrets Manager console and
   paste it directly into the App settings; do not print it.
4. Save, then approve the updated installation for `openshift-psap` if GitHub
   requests it. Verify the installation includes this repository.

GitHub sends a `ping` delivery after saving. The receiver verifies its signature
and returns `204`; confirm it appears as a successful recent delivery.

### Workflow secret and variables (approval required)

The dispatch secret is generated by the service stack. Use the approved region
for these read-only queries, then copy the secret into the protected
environment without printing it:

```sh
export AWS_REGION=<approved-region>
export DISPATCH_SECRET_ARN=$(aws cloudformation describe-stacks \
  --region "$AWS_REGION" --stack-name forge-import-webhook \
  --query "Stacks[0].Outputs[?OutputKey=='DispatchSecretArn'].OutputValue" \
  --output text)

aws secretsmanager get-secret-value \
  --region "$AWS_REGION" --secret-id "$DISPATCH_SECRET_ARN" \
  --query SecretString --output text | \
  gh secret set FORGE_IMPORT_DISPATCH_SECRET \
    --repo openshift-psap/inference-playbooks --env forge-evidence
```

These are read-only stack queries plus a GitHub secret write, not stack
deployments. Confirm these are already present for the evidence workflows:

- variable `FORGE_INGEST_APP_SLUG=psap-playbooks-evidence`
- variable `FORGE_INGEST_APP_CLIENT_ID`
- variable `FORGE_IMPORT_ADMISSION_URL` set to the stack's `AdmissionUrl`
- secret `FORGE_INGEST_APP_PRIVATE_KEY`
- variables `MLFLOW_TRACKING_URI`, `MLFLOW_WORKSPACE`
- secrets `MLFLOW_USERNAME`, `MLFLOW_PASSWORD`

Keep the `forge-evidence` environment restricted to `main`. The publisher job
uses the same environment; if required reviewers are enabled, the check button
appears only after approval. Do not weaken the import job's protection to avoid
that. If reviewers are required for the import job, approve the run within the
15-minute attestation lifetime. A later approval starts the workflow, but the
expired attestation cannot admit it or mint a reporting token. After the run
terminates, use the [maintainer recovery comment](forge-import-check.md#recover-an-abandoned-action)
and click the fresh check. The command never approves or renews an old run.

## Sequencing

1. **Identity prerequisite:** the existing
   `token.actions.githubusercontent.com` OIDC provider is reused, and the
   baseline identity roles and the reviewed artifact/alarm/boundary update
   above are applied. Future identity changes require the approved
   administrative process before service deployment.
2. **App credentials secret:** create and populate the App credentials secret
   through the approved secret-management process in the deployment account
   and region, named with the `forge-import-webhook-` prefix, and record its
   ARN. Never print the key. The deployment preflight requires this ARN, so
   the secret exists before the merge, not after the first deployment.
3. **Environment:** configure the protected `forge-import-webhook-production`
   environment with required reviewers, a `main`-only deployment branch
   policy, and every required variable from the table above — including the
   App secret ARN, the App client ID, the installation ID, and the MLflow
   values. The deploy job refuses to start while any required variable is
   empty, so all of them are supplied before the first deployment.
4. Merge the trusted workflow changes and this service to `main` through the
   normal PR process. The dispatch ref for the import is `main`; an older
   `benchmark-import-pr.yml` rejects the attestation inputs.
5. The path-filtered deployment workflow builds the package, waits for
   environment approval, deploys the artifact bucket, uploads the zip, and
   deploys the service stack.
6. Update the App permissions, event subscription, webhook URL, and secret;
   approve the installation change.
7. Set the environment dispatch secret and `FORGE_IMPORT_ADMISSION_URL`.
8. Enable readiness only after the service and admission URL are configured.
   Changing `FORGE_IMPORT_BUTTON_ENABLED` alone deploys nothing: the
   deployment workflow has no `workflow_dispatch` and runs only on a `main`
   push to the watched paths above. The approved enablement is a reviewed
   change to the stack's `ImportButtonEnabled` default in
   `infra/forge-import-webhook/template.yaml` (a watched path) from `false`
   to `true`, merged to `main` like any other change; that merge is the
   deployment trigger, and the approved main-only deployment applies the
   enabled value for accepting clicks and publishing successor checks. Every
   deployment passes `ImportButtonEnabled` explicitly: the variable when it
   is set and valid, otherwise the reviewed template default read from the
   watched template itself — CloudFormation keeps the previous stack
   parameter when one is omitted on an existing stack, so an explicit value
   is what makes a reviewed default change apply. Setting
   `FORGE_IMPORT_BUTTON_ENABLED` is an explicit override of that default, and
   the publisher reads the variable directly to decide whether to show the
   button: set it to `true` only after the enabled deployment has completed,
   so the button cannot appear while the worker still rejects clicks, and
   keep it consistent with the reviewed template value. To test a click,
   trigger `forge-import-check.yml` on an approved open PR, or wait for a
   normal PR event.
9. Run the live verification below on the explicitly selected test PR.

## Live verification gates

- `curl -fsS "$HEALTH_URL"` returns `{"status":"ok",...}`.
- The App's recent webhook deliveries show a signed `ping` accepted with `204`.
- An eligible PR shows one `Forge evidence` check with **Import latest data**.
- A maintainer click:
  - returns a successful webhook delivery (`202`),
  - moves the check to `in_progress`,
  - creates exactly one `benchmark-import-pr.yml` run from `main`,
  - reports success, no-op, or patch delivery on the same check,
  - does not rerun a benchmark or change maturity.
- A non-maintainer click or recovery comment imports nothing and changes no check.
- Replaying a delivery or clicking a different check while the PR is owned does
  not dispatch a second run.
- Advancing the PR head after publish refuses the stale click.
- Cancel an approved test attempt before it can report. A maintainer's recovery
  comment on the PR publishes a fresh action while preserving the original
  check. The command dispatches nothing; the fresh button is usable only after
  the worker releases ownership.
- Logs contain delivery IDs and check IDs, not webhook bodies, tokens, or keys.
- SQS has no stuck messages; the DLQ is empty; alarms are `OK`.
- Inspect the DynamoDB table for delivery items and the `execution#<repo>#<pr>`
  row. Only delivery items expire. Do not edit execution items by hand.

## Rollback

Order matters: stop creating and receiving clicks, stop and drain queued
dispatches, and let every accepted execution settle before changing
credentials or resources.

1. Stop new clicks first:
   - disable `forge-import-check.yml` on `main` so no new action checks are
     published; and
   - remove the App webhook's `check_run` event subscription so existing
     buttons cannot reach the service, while keeping the webhook itself and
     its `issue_comment` subscription active. Step 3 settles owned PRs with
     maintainer recovery comments, which arrive through that subscription;
     deactivating the webhook entirely would strand them until it is
     re-enabled, so only remove the subscription that carries new clicks.
2. Stop queued dispatches. A click accepted before step 1 can still sit in
   the import queue or be retrying, and the worker dispatches queued records
   when it processes them, even when no workflow is currently active. If
   readiness is enabled, merge the reviewed readiness-off change — the
   `ImportButtonEnabled` default in `infra/forge-import-webhook/template.yaml`
   back to `false`, with `FORGE_IMPORT_BUTTON_ENABLED` set to `false` or left
   unset so it does not override the reviewed default — to `main`. The
   watched-path push redeploys the stack and the worker's disabled gate then
   consumes queued dispatch records without dispatching them, so the queue
   drains on its own; do not purge or reset it. Clicks dispatched before that
   redeploy lands are in-flight work for step 3.
3. Drain and settle in-flight work. Wait for active and approval-waiting
   `benchmark-import-pr.yml` runs to finish or be cancelled, and for bounded
   watch handoffs to settle. A zero queue depth alone does not prove no PR
   remains owned: the owner is the execution record in the DynamoDB
   idempotency table, which outlives queue consumption. Confirm all three
   with read-only queries: the import queue depth is zero with no in-flight
   queued retries, consistent reads of the execution records show no PR row
   still in `claiming`, `sending`, `dispatched`, or `uncertain`, and every
   dispatched workflow run is terminal. A run that cannot be settled is
   closed with the maintainer recovery comment while the webhook is still
   active from step 1. Draining active workflows alone is not enough, and
   neither a visibility-timeout wait nor a queue purge unlocks an owned PR.
4. Remove the workflow credentials last. Only after steps 2 and 3 are
   complete, remove `FORGE_IMPORT_DISPATCH_SECRET` and
   `FORGE_IMPORT_ADMISSION_URL` from `forge-evidence` and revert the App
   permission, event, and webhook changes. Keep these credentials in place
   until then: an in-flight run needs them to verify its attestation and to
   admit, and removing them early leaves a dispatched run unable to report
   while its PR remains owned.
5. Revert the offending application change through a reviewed PR. Because the
   deployment workflow triggers on the same paths, the revert republishes the
   prior package and updates the stack through the same environment gate. A
   template revert is a stack update, not a delete.
6. Decommissioning the stacks is a separate, explicitly approved administrative
   operation, not part of the deployment workflow. The two generated secrets,
   the DynamoDB table, and the artifact bucket are retained by policy
   (`DeletionPolicy: Retain`). Review or export the audit data before deleting
   any retained resource. Do not delete retained secrets or tables silently.
7. The manual `benchmark-import-pr.yml` dispatch path remains available and is
   unaffected.

## Remaining gaps

- No live deployment, App change, secret creation, or button click has been
  performed.
- The OIDC provider, deploy role, execution role, and Lambda boundary are
  applied in the deployment account. The reviewed template remains the source
  of truth; later changes require the same administrative review.
- The identity is not a blanket least-privilege claim. API Gateway v2 nested
  route/integration/stage/deployment mutations cannot be conditioned on the API
  name, so the execution role could target another HTTP API's nested resources
  in the same region. `logs:DescribeLogGroups`,
  `secretsmanager:GetRandomPassword`, `lambda:CreateEventSourceMapping`, and
  `cloudformation:GetTemplateSummary` remain account-scoped where AWS provides
  no resource type; the event-source mapping is narrowed by a function ARN
  condition.
- The Lambda boundary covers the `forge-import-webhook-` secret prefix because
  the pre-created App credentials secret ARN is not known at identity bootstrap
  time. Name that secret with the prefix.
- The protected environment has one required reviewer and administrator bypass
  disabled, but `prevent_self_review` is off. Enable it and add a second
  reviewer if the repository wants a strict independent four-eyes gate.
- Only the deploy role, execution role, region, and boundary variables are set.
  The App secret ARN, App client ID, installation ID, and MLflow variables are
  absent, so the deploy preflight will refuse a run until they are supplied. No
  App private key or webhook secret is stored as a variable.
- `cfn-lint` and `sam` are not installed on this host; template validation used
  `aws cloudformation validate-template` and repository tests.
- The watch is bounded by `MAX_DISPATCH_ATTEMPTS`/`RECONCILE_DELAY_SECONDS`.
  After that, use the maintainer recovery comment to settle an abandoned
  attempt. A run with a known numeric ID remains locked if its state cannot be
  confirmed. The manual workflow remains available.
- This is the first proposed production deployment. If upgrading a separate
  installation that used the earlier per-check design, pause the button path
  and drain its queue and App-dispatched runs before switching workflows and
  workers. Legacy queue reconcilers cannot own new PR rows. Legacy run
  workflows already queued against an old revision do not have admission.
- CloudWatch alarms have no actions until an approved SNS topic is supplied.
- Cost figures are estimates for low volume, not a billing guarantee.
