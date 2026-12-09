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
GitHub App check_run webhook
        |
        v
API Gateway HTTP API  POST /github/webhook      GET /health
        |                                       (public HTTPS, no VPC)
        v
Receiver Lambda  (256 MB, 10 s)
  - verify X-Hub-Signature-256 over the raw body (or decoded base64)
  - bound body size to 200 KB (below the 256 KB SQS message limit), event
    type, action, repository, and check identity
  - enqueue {delivery, received_at, event, payload}; never log the payload
        |
        v
SQS import queue  (visibility 360 s, 4-day retention, 5 receives -> DLQ)
        |
        v
Worker Lambda  (512 MB, 60 s, unreserved; SQS max concurrency 5,
                partial batch failures)
  - DynamoDB delivery claim (duplicate/retry control)
  - live PR head, current selected run, requester permission, live check
  - DynamoDB per-check import lease (one dispatch per pinned click; the 300 s
    lease is shorter than the 360 s SQS visibility so a crashed invocation can
    be reclaimed)
  - PATCH check to in_progress, then dispatch benchmark-import-pr.yml
    with the short-lived HMAC attestation
  - ambiguous transport outcome: mark unknown, queue one delayed
    reconciliation, match the workflow run by display title, then re-dispatch
  - permanent rejection: restore the action button and record the failure
        |
        v
Trusted Actions workflow on refs/heads/main
  - re-verifies the attestation, dispatcher identity, live requester permission,
    pinned comment, and exact prepared head
  - imports evidence, commits or returns a patch, and reports on the check
```

The worker reuses the same pure-Python primitives as
`tools/forge_import_check.py` and `tools/forge_report_selection.py`; it does not
shell out to `gh`. `boto3` comes from the Python 3.12 Lambda runtime.
`cryptography` is vendored from pinned manylinux wheels for the App JWT.

## Resources created by the service stack

| Resource | Purpose | Bound |
| --- | --- | --- |
| API Gateway HTTP API + `$default` stage | Public HTTPS receiver | 5 rps / 20 burst on the webhook route |
| Receiver Lambda + log group | HMAC verification and enqueue | 256 MB, 10 s, reserved concurrency 4, 14-day logs |
| Worker Lambda + log group | Validation, dispatch, reconciliation | 512 MB, 60 s, unreserved, 14-day logs |
| SQS queue + DLQ | Durable delivery and retry visibility | 4-day retention, 5 receives, SQS-managed encryption |
| DynamoDB table | Delivery dedup, import leases, TTL audit | on-demand, `pk` partition key, TTL |
| Secrets Manager: webhook | GitHub webhook HMAC | generated, retained |
| Secrets Manager: dispatch | Attestation HMAC | generated, retained |
| IAM roles | Least privilege per function | no wildcard actions, no VPC |
| 4 CloudWatch alarms | Receiver errors, worker errors, queue age, DLQ depth | optional SNS actions |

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
tools/forge_import_webhook/
  receiver.py               # API Gateway handler
  worker.py                 # SQS handler
  envelope.py               # raw/base64 HMAC and click validation
  github_app.py             # App JWT, cached installation token, REST client
  store.py                  # DynamoDB delivery claims and import leases
  queue.py                  # SQS producer and embedded metrics
  settings.py               # bounded environment parsing
  runtime.py                # container-cached dependency wiring
tests/test_forge_import_webhook.py
```

## Deployer prerequisites

- AWS CLI v2 with credentials for account `194365112018` (or the approved
  target account) and permission to create the resources above, including IAM
  roles, API Gateway, Lambda, SQS, DynamoDB, Secrets Manager, CloudWatch, and S3.
- Network access to install pinned wheels and upload the package.
- A pre-created secret in the same region, containing the evidence App
  credentials: `{"client_id": "...", "private_key": "-----BEGIN PRIVATE KEY-----\n..."}`.
  The private key cannot be generated by this stack.
- An approved MLflow tracking URI and default workspace.
- The trusted workflows already merged to `main` (see [sequencing](#sequencing)).
- An approved test PR number, selected explicitly by the repository owner.

This host has the AWS CLI, `boto3`, `cryptography`, and `zip`. It does not have
`cfn-lint` or `sam`; both templates pass
`aws cloudformation validate-template`. Run the tests in a normal Python 3.12+
environment.

## Deployment commands

All commands assume the repository root and an approved region. Proposed names:

```sh
export AWS_REGION=us-east-1
export SERVICE_STACK=forge-import-webhook
export ARTIFACT_STACK=forge-import-webhook-artifacts
export APP_SECRET=forge-import-webhook/app-credentials
export REPOSITORY=openshift-psap/inference-playbooks
export APP_SLUG=psap-playbooks-evidence
export APP_CLIENT_ID=Iv23liEeSW68ef8lG6H8
export INSTALLATION_ID=173516576
export MLFLOW_TRACKING_URI=https://<approved-mlflow-host>
export MLFLOW_WORKSPACE=forge-sandbox
```

### 1. Artifact bucket (first and once per account/region)

```sh
aws cloudformation deploy \
  --region "$AWS_REGION" \
  --stack-name "$ARTIFACT_STACK" \
  --template-file infra/forge-import-webhook/bootstrap-template.yaml \
  --no-fail-on-empty-changeset

export ARTIFACT_BUCKET=$(aws cloudformation describe-stacks \
  --region "$AWS_REGION" --stack-name "$ARTIFACT_STACK" \
  --query "Stacks[0].Outputs[?OutputKey=='ArtifactBucketName'].OutputValue" \
  --output text)
```

The bucket blocks public access, enforces TLS, enables versioning, and expires
noncurrent versions after 30 days. It is retained on stack deletion.

### 2. Build and upload the Lambda package

```sh
python3 infra/forge-import-webhook/build.py
```

The output is JSON with `artifact`, `sha256`, and `bytes`. The build installs
only prebuilt manylinux wheels for `python3.12` x86_64, copies the first-party
modules, strips caches, and writes fixed timestamps. Two runs over the same
inputs produce the same SHA-256.

```sh
export CODE_SHA=$(python3 infra/forge-import-webhook/build.py | \
  python3 -c 'import json,sys; print(json.load(sys.stdin)["sha256"])')
export CODE_KEY="forge-import-webhook/$CODE_SHA.zip"
aws s3 cp .build/forge-import-webhook/forge-import-webhook.zip \
  "s3://$ARTIFACT_BUCKET/$CODE_KEY" --sse AES256
```

### 3. Create the App credentials secret without printing the key

Create the secret with only the client ID, then populate the private key from a
local file that is deleted afterward. Do not paste the key into a shell command,
terminal transcript, issue, PR, or log.

```sh
aws secretsmanager create-secret \
  --region "$AWS_REGION" --name "$APP_SECRET" \
  --description "Evidence App credentials for the Forge import webhook" \
  --secret-string '{"client_id":"'"$APP_CLIENT_ID"'}'
```

Prepare a JSON file in a private local directory, for example with an editor:

```json
{"client_id": "Iv23liEeSW68ef8lG6H8", "private_key": "-----BEGIN PRIVATE KEY-----\n...\n-----END PRIVATE KEY-----\n"}
```

```sh
aws secretsmanager put-secret-value \
  --region "$AWS_REGION" --secret-id "$APP_SECRET" \
  --secret-string file:///secure/path/app-credentials.json
rm -f /secure/path/app-credentials.json
```

Never run `get-secret-value` without `--query`/redirection, and never print the
result. The template accepts the secret ARN, not the key material.

### 4. Service stack

```sh
export APP_SECRET_ARN=$(aws secretsmanager describe-secret \
  --region "$AWS_REGION" --secret-id "$APP_SECRET" --query ARN --output text)

aws cloudformation deploy \
  --region "$AWS_REGION" \
  --stack-name "$SERVICE_STACK" \
  --template-file infra/forge-import-webhook/template.yaml \
  --capabilities CAPABILITY_IAM \
  --no-fail-on-empty-changeset \
  --parameter-overrides \
    RepositoryFullName="$REPOSITORY" \
    GitHubAppSlug="$APP_SLUG" \
    GitHubAppClientId="$APP_CLIENT_ID" \
    GitHubInstallationId="$INSTALLATION_ID" \
    AppCredentialsSecretArn="$APP_SECRET_ARN" \
    MlflowTrackingUri="$MLFLOW_TRACKING_URI" \
    MlflowWorkspace="$MLFLOW_WORKSPACE" \
    LambdaCodeBucket="$ARTIFACT_BUCKET" \
    LambdaCodeKey="$CODE_KEY" \
    ServiceVersion="$CODE_SHA"
```

`AlarmTopicArn` is optional; without it the alarms exist but do not notify
anyone. Supply an approved SNS topic before relying on them.

Collect the outputs:

```sh
aws cloudformation describe-stacks \
  --region "$AWS_REGION" --stack-name "$SERVICE_STACK" \
  --query 'Stacks[0].Outputs' --output table
```

### 5. Configure the GitHub App (approval required)

In the App settings for `psap-playbooks-evidence`:

1. Add **repository permissions**: Checks write and Actions write. Existing
   Contents, Issues, and Pull requests permissions stay as they are for the
   evidence workflows; the worker's installation token is downscoped to
   Actions write, Checks write, and read-only Contents/Issues/Pull requests.
2. Subscribe to **check_run** events.
3. Set the webhook URL to the `WebhookUrl` output and the webhook secret to the
   value in `WebhookSecretArn`. Read it in the Secrets Manager console and
   paste it directly into the App settings; do not print it.
4. Save, then approve the updated installation for `openshift-psap` if GitHub
   requests it. Verify the installation includes this repository.

GitHub sends a `ping` delivery after saving. The receiver verifies its signature
and returns `204` for non-`check_run` events; confirm it appears as a successful
recent delivery.

### 6. Workflow secret and variables (approval required)

Set the attestation secret in the protected environment without echoing it:

```sh
export DISPATCH_SECRET_ARN=$(aws cloudformation describe-stacks \
  --region "$AWS_REGION" --stack-name "$SERVICE_STACK" \
  --query "Stacks[0].Outputs[?OutputKey=='DispatchSecretArn'].OutputValue" \
  --output text)

aws secretsmanager get-secret-value \
  --region "$AWS_REGION" --secret-id "$DISPATCH_SECRET_ARN" \
  --query SecretString --output text | \
  gh secret set FORGE_IMPORT_DISPATCH_SECRET \
    --repo "$REPOSITORY" --env forge-evidence
```

Confirm these are already present for the evidence workflows:

- variable `FORGE_INGEST_APP_SLUG=psap-playbooks-evidence`
- variable `FORGE_INGEST_APP_CLIENT_ID`
- secret `FORGE_INGEST_APP_PRIVATE_KEY`
- variables `MLFLOW_TRACKING_URI`, `MLFLOW_WORKSPACE`
- secrets `MLFLOW_USERNAME`, `MLFLOW_PASSWORD`

Keep the `forge-evidence` environment restricted to `main`. The publisher job
uses the same environment; if required reviewers are enabled, the check button
appears only after approval. Do not weaken the import job's protection to avoid
that. If reviewers are required for the import job, approve the run within the
15-minute attestation lifetime; a later start fails attestation verification and
reports a failure on the check, and the maintainer can click again.

## Sequencing

1. Merge the trusted workflow changes and this service to `main` through the
   normal PR process. The dispatch ref is `main`; an older
   `benchmark-import-pr.yml` rejects the attestation inputs.
2. Deploy the artifact bucket, package, and service stack.
3. Create and populate the App credentials secret.
4. Update the App permissions, event subscription, webhook URL, and secret;
   approve the installation change.
5. Set the environment dispatch secret.
6. Publish a check by triggering `forge-import-check.yml` on an approved open
   PR, or wait for a normal PR event.
7. Run the live verification below on the explicitly selected test PR.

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
- A non-maintainer click imports nothing and refreshes the check.
- Replaying the same delivery or clicking twice creates at most one dispatch.
- Advancing the PR head after publish refuses the stale click and refreshes.
- Logs contain delivery IDs and check IDs, not webhook bodies, tokens, or keys.
- SQS has no stuck messages; the DLQ is empty; alarms are `OK`.
- Inspect the DynamoDB table for `completed`/`skipped` delivery items and the
  per-check import lease. Do not edit items by hand.

## Rollback

Order matters: stop creating and receiving clicks before removing resources.

1. Disable the button path first:
   - disable `forge-import-check.yml` on `main` so no new action checks are
     published; and
   - set the App webhook to inactive (or remove the `check_run` subscription)
     so existing buttons cannot reach the service.
2. Remove `FORGE_IMPORT_DISPATCH_SECRET` from `forge-evidence` and revert the
   App permission, event, and webhook changes.
3. Delete the service stack:

   ```sh
   aws cloudformation delete-stack --region "$AWS_REGION" --stack-name "$SERVICE_STACK"
   aws cloudformation wait stack-delete-complete \
     --region "$AWS_REGION" --stack-name "$SERVICE_STACK"
   ```

   The two generated secrets, the DynamoDB table, and the artifact bucket are
   retained by policy (`DeletionPolicy: Retain`). Review or export the audit
   data before deleting them. Do not delete retained secrets or tables silently.
4. Delete retained resources only with explicit approval, using normal (not
   force) deletion:

   ```sh
   aws secretsmanager delete-secret --region "$AWS_REGION" \
     --secret-id "$SERVICE_STACK-webhook" --recovery-window-in-days 30
   aws secretsmanager delete-secret --region "$AWS_REGION" \
     --secret-id "$SERVICE_STACK-dispatch" --recovery-window-in-days 30
   aws dynamodb delete-table --region "$AWS_REGION" \
     --table-name "$SERVICE_STACK-idempotency"
   ```

   Empty the versioned artifact bucket before deleting it, or retain it for
   future packaging.
5. The manual `benchmark-import-pr.yml` dispatch path remains available and is
   unaffected.

## Remaining gaps

- No live deployment, App change, secret creation, or button click has been
  performed.
- `cfn-lint` and `sam` are not installed on this host; template validation used
  `aws cloudformation validate-template` and repository tests.
- The reconciliation path relies on the workflow's run display title containing
  `(check <check_run_id>)`. That title is set by `run-name` in
  `benchmark-import-pr.yml`; the workflow-run API is queried by creation time and
  matched on the title, not on dispatch inputs.
- CloudWatch alarms have no actions until an approved SNS topic is supplied.
- Cost figures are estimates for low volume, not a billing guarantee.
