# Forge import webhook on AWS

**Status (2026-12-13): full-service deployment is verified; readiness enablement
is prepared in source, not yet live.** The parent verification recorded
[run 48910677552](https://github.com/openshift-psap/inference-playbooks/actions/runs/48910677552)
at `474c3d150bfabfe0c811f28a5db0aeb1a1ad004c`, `forge-import-webhook`
`UPDATE_COMPLETE` with 27 resources on API `7zohb6zkd9`, and health HTTP `200`.
Source retains phase `service` and changes the `ImportButtonEnabled` default to
`'true'`; the worker becomes ready only after the protected deployment applies
that value and it is verified. Keep publisher `FORGE_IMPORT_BUTTON_ENABLED`
unset until that verification, then enable it separately following
[Sequencing](#sequencing). No automatic import is enabled by this patch.
PR #236 has a fresh successful report and a disabled check; a live import
requires separate authorization, which has not been given. PR #210 remains
read-only. End-to-end click acceptance remains unverified. See
[current recovery status](importer-service-recovery.md#current-status-full-service-verified-readiness-deployment-pending).
Earlier provisioning snapshots below are historical.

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
  - mark the clicked action completed/neutral with no actions; create a separate
    in_progress execution check and bind its ID under owner/phase/check CAS
  - reserve dispatch of benchmark-import-pr.yml with a short-lived HMAC
    attestation bound to the execution check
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

## Resources created by the bootstrap and service stacks

| Resource | Purpose | Bound |
| --- | --- | --- |
| HTTP API (bootstrap stack); `$default` stage, routes, integrations (service stack) | Webhook receiver and signed run admission | 5 rps on each POST route; 20 webhook / 10 admission burst |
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
  bootstrap-template.yaml   # retained private artifact bucket and HTTP API
  template.yaml             # service stack
  verify-api-binding.py    # compares deployed and reviewed policy scopes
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
artifact/API bootstrap stack and the service stack are created and updated only by
`.github/workflows/deploy-forge-import-webhook.yml` after a reviewed merge to
`main`. The workflow assumes an AWS role with GitHub OIDC; it never stores AWS
access keys.

### Trigger scope

The workflow runs only for a `push` to `main` that changes one of these paths:

- `infra/forge-import-webhook/**` — service and bootstrap templates, packaging,
  pinned runtime requirements;
- `tools/forge_import_webhook/**` — Lambda handlers and runtime modules;
- `tools/forge_import_check.py` — shared check/dispatch/attestation runtime;
- `tools/forge_report_selection.py` — shared trusted report selection;
- `infra/github-oidc/forge-import-webhook-deploy-role.yaml` — the OIDC
  identity template;
- `.github/workflows/deploy-forge-import-webhook.yml` — the deployment workflow
  itself.

The identity template and the workflow file are the non-runtime paths. A
change to deployment mechanics must be exercised by the same reviewed gate.
An identity-template change retriggers the workflow, but the workflow never
applies the identity; that remains the separate approved administrator
process described below. There is no `schedule`, no unfiltered push, and no
`workflow_dispatch`; recovery is a reviewed revert or a separate explicitly
approved change, not a manual deploy.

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

1. Assumes `FORGE_WEBHOOK_DEPLOY_ROLE_ARN` with OIDC and reads the reviewed
   settings in `infra/forge-import-webhook/template.yaml`.
2. Deploys `forge-import-webhook-artifacts` with the CloudFormation execution
   role and reads its `ArtifactBucketName` and `ApiId` outputs. An empty
   `Metadata.ForgeImportDeployment.ApiId` makes this a successful bootstrap-only
   run. The deploy disables rollback and a nonzero deploy exits the run
   without an in-run retry. A still-failed stack after a successful deploy is
   the permissions-only case — an unchanged template makes the changeset empty
   and `--no-fail-on-empty-changeset` exits 0 — so the step retries once with
   a rollback-disabled `update-stack --use-previous-template` under the same
   approved execution role, then requires `CREATE_COMPLETE` or
   `UPDATE_COMPLETE` before any output is resolved. A failed or no-op retry
   exits nonzero.
3. For a nonempty reviewed API ID, requires it to match the stack output and
   compares every API Gateway statement in the live `service-stack-resources`
   inline policy with the bound policy in the reviewed identity template. A
   missing, different, or additional API Gateway grant blocks the service steps.
   This IAM read verifies the named policy; identity reviewers also check the
   role for other attached grants.
4. Validates the service inputs, including the App credentials secret ARN's
   account, region, partition, and name prefix; uploads the content-addressed
   zip to the retained bucket.
5. Deploys or updates `forge-import-webhook`, passing the verified `ForgeApiId`
   and the package SHA in `LambdaCodeKey` and `ServiceVersion`.

The environment approval is a deployment authorization, not a manual CLI
deployment. No AWS access key or long-lived credential is stored in GitHub.
Before assuming the AWS role, the job fetches one snapshot of `main` and
checks that the approved SHA is its ancestor and that no watched deployment
input changed on the intervening mainline, including changes later reverted.
The workflow reads the path filters from the approved revision. Unrelated merge-queue
commits can land while approval is pending; the job still deploys the pinned
SHA. A deployment-input change requires approval of the newer relevant
main-push run.

### Identity prerequisite and API binding

AWS cannot trust GitHub OIDC without an existing account identity, and this
repository cannot bootstrap that trust unauthenticated. The reviewed definition
is `infra/github-oidc/forge-import-webhook-deploy-role.yaml`. An account
administrator applied the baseline through the IAM API. The source now requires
an approved bootstrap policy update before the first deployment and a separate
API ID binding after bootstrap. Use that same administrative process; the
application deployment workflow does not update either identity role.

The applied identity uses the deployment account and region and consists of:

- an existing `token.actions.githubusercontent.com` OIDC provider, reused
  unchanged (client ID `sts.amazonaws.com`);
- `forge-import-identity-github-deploy`, trusted for exactly
  `repo:openshift-psap@55542927/inference-playbooks@1331212773:environment:forge-import-webhook-production`
  with audience `sts.amazonaws.com`. The subject pins the owner and repository
  names to their immutable numeric GitHub IDs, so a rename or transfer cannot
  re-point the trust. The approved live role was already updated to this
  subject on 2026-12-11; only `sub` changed and the provider and audience
  were retained;
- `forge-import-identity-cfn-execution`, trusted only by
  `cloudformation.amazonaws.com`;
- `forge-import-identity-lambda-boundary`, a customer managed policy attached
  as the permissions boundary of the generated Lambda roles.

The trusted subject prefix comes from the `GitHubOidcSubjectPrefix`
parameter, whose default is that immutable prefix. Its pattern accepts only
the `repo:<owner>@<owner-id>/<repo>@<repo-id>` shape and rejects wildcards
and name-only subjects. Before changing or re-applying the identity,
read the repository's authoritative OIDC configuration:

```sh
gh api --hostname github.com repos/openshift-psap/inference-playbooks/actions/oidc/customization/sub
```

Pass `--hostname github.com` explicitly: `gh api` otherwise follows your
default host configuration, and a custom or enterprise default would resolve
configuration from the wrong host. Confirm `use_default: true` and copy
`sub_claim_prefix`; do not infer the emitted subject from repository IDs alone.
If a custom subject template is enabled, inspect its claims before updating
trust: appending the environment suffix to this prefix is only the default
subject contract used here.

The GitHub role may upload under `forge-import-webhook/`, manage only
`forge-import-webhook-artifacts` and `forge-import-webhook`, read the template
summary and the exact execution role's inline policy, and pass only the
execution role. It cannot create IAM roles, change role trust, or pass any
other role. The execution role manages only resources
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
- During bootstrap, `POST /apis` still requires the name
  `forge-import-webhook-webhook` and `aws:RequestTag/forge-import-managed=true`.
  The [V2 CreateApi request][create-api] carries tags inline, but the first
  [importer bootstrap run][bootstrap-tagging-run] showed that AWS also
  authorizes `apigateway:POST` on an encoded tag-endpoint ARN ending in
  `%2Fv2%2Fapis%2F*` before an API ID exists. The bootstrap role grants that
  specific action and resource in the deployment region. The [V2 IAM
  reference][gateway-iam] documents request tags on the API collection;
  it does not establish that the secondary tag-endpoint authorization
  receives the name or request-tag condition keys. The tag POST grant
  therefore checks only the region. Its wildcard can cover other V2 API
  tag targets before binding. This is a temporary tagging-write exception,
  not just read access: adding the managed tag to another API could also
  make that API readable through the tag-conditioned root read. Approve
  this scope explicitly and remove it through exact-ID binding after bootstrap.
  The root API read still requires the managed resource tag. The separate
  region-only `GET` on the encoded V2 API tag prefix remains temporary
  because a narrower condition or the absence of a separate provider tag
  read has not been confirmed.
  After binding, both tag wildcards and collection creation are removed.
  API updates, routes, integrations, stage, deployments, and tag operations
  are scoped to the exact `ApiId`. The `/v2` segment is inside the encoded
  tag target; [ordinary API management ARNs][gateway-arns] still use `/apis`.
  The bootstrap API is retained on removal or replacement.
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

Identity template inputs (keep the stack names aligned with the deployment
workflow):

| Parameter | Default / value |
| --- | --- |
| `GitHubOidcProviderArn` | Existing provider for `token.actions.githubusercontent.com` |
| `GitHubOidcSubjectPrefix` | `repo:openshift-psap@55542927/inference-playbooks@1331212773` |
| `EnvironmentName` | `forge-import-webhook-production` |
| `IdentityRolePrefix` | `forge-import-identity` |
| `ArtifactStackName` | `forge-import-webhook-artifacts` |
| `ServiceStackName` | `forge-import-webhook` |
| `ArtifactPrefix` | `forge-import-webhook/` |
| `ForgeApiId` | Empty for bootstrap; exact `ApiId` output afterward |

Discover an existing provider without changing it:

```sh
aws iam list-open-id-connect-providers \
  --query "OpenIDConnectProviderList[?contains(Arn, 'token.actions.githubusercontent.com')].Arn" \
  --output text
```

Do not create a second provider or a local deployment path for it. If the
identity must be recreated in another account, use the reviewed template through
the approved administrative process and re-run the policy validation below.

[create-api]: https://docs.aws.amazon.com/apigatewayv2/latest/api-reference/apis.html#apispost
[provider-schema]: https://schema.cloudformation.us-east-1.amazonaws.com/CloudformationSchema.zip
[gateway-iam]: https://docs.aws.amazon.com/service-authorization/latest/reference/list_amazonapigatewaymanagementv2.html
[gateway-arns]: https://docs.aws.amazon.com/apigateway/latest/developerguide/arn-format-reference.html#apigateway-v2-arns
[bootstrap-tagging-run]: https://github.com/openshift-psap/inference-playbooks/actions/runs/48824154933

The previously applied baseline identity was checked with
`aws cloudformation validate-template`, `aws accessanalyzer validate-policy`
(no errors), and IAM policy simulation for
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

The exact-ID binding followed the same day. The bootstrap stack
`forge-import-webhook-artifacts` reached `UPDATE_COMPLETE` in `us-east-1`,
creating and retaining the API `7zohb6zkd9` alongside the retained bucket
`forge-import-webhook-artifacts-194365112018-us-east-1`. An account
administrator then applied the bound identity from the reviewed source
rendered at `891ce9a`: the execution role's `service-stack-resources` policy
now carries only `ApiGatewayApiLifecycle`, `ApiGatewayNestedLifecycle`, and
`ApiGatewayTagEndpoints` scoped to that exact ID, and the bootstrap
collection create and both tag wildcards are removed. Access Analyzer
returned zero findings; IAM policy simulation allowed the exact target API
and denied an unrelated API. The reviewed follow-up PR set
`Metadata.ForgeImportDeployment.ApiId` to `7zohb6zkd9` in
`infra/forge-import-webhook/template.yaml`. This did not deploy the service.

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

Bootstrap requires only the deploy role, execution role, and region variables.
The remaining required rows must be supplied before the service deployment can
pass its preflight. They are configuration, not secrets. Do not put App private
keys or webhook secrets in variables; the App credentials secret and the
generated dispatch secret stay in Secrets Manager and the protected
`forge-evidence` environment.

The App credentials secret must already exist in the deployment account and
region and must be named with the `forge-import-webhook-` prefix so the Lambda
permissions boundary covers it. The stack parameter pattern enforces the ARN
shape and that prefix, and the deployment workflow compares the ARN's
account, region, and partition with the assumed deployment identity before it
deploys the service stack. A correctly named secret passes these checks without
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

1. **Prepare the bootstrap identity.** With separate IAM approval, render the
   reviewed identity definition for the deployment account and region with
   `ForgeApiId` empty. Replace the execution role's `service-stack-resources`
   inline policy to remove the previous regional mutation grants; apply the
   scoped `iam:GetRolePolicy` read on the deploy role as defined in the
   identity source. Verify the applied policies before approving the workflow.
2. **Create the bootstrap stack.** Merge the reviewed workflow, runtime, and
   templates to `main` with `Metadata.ForgeImportDeployment.ApiId` empty.
   Approve the path-filtered workflow. It creates or updates
   `forge-import-webhook-artifacts` and reports success without creating the
   application. It creates no routes, Lambda functions, or service secrets.
   Take the non-secret `ApiId` from the job log or the stack output:

   ```sh
   aws cloudformation describe-stacks --region "$AWS_REGION" \
     --stack-name forge-import-webhook-artifacts \
     --query "Stacks[0].Outputs[?OutputKey=='ApiId'].OutputValue" --output text
   ```

   In [run `48824154933`][bootstrap-tagging-run], the bucket and TLS policy
   reached `CREATE_COMPLETE`, then API creation was denied on the encoded
   tag target. The `CREATE_FAILED` stack preserved the bucket and policy
   with rollback disabled. Recover by updating that same stack.

   If the bootstrap fails, apply the missing IAM permission through the
   separately approved identity process first, then recover with a future
   approved run. Re-run the failed main-push workflow only if its pinned
   revision is still an ancestor of `main` and no watched deployment input
   changed since that revision. If a watched input changed, use the newer
   relevant main-push run after approval. Never dispatch the workflow,
   deploy the stack locally, or delete or reset the stack to recover.

3. **Bind the identity.** Obtain separate IAM approval for that exact `ApiId`.
   Render the same identity source with `ForgeApiId` set to the output and
   replace `service-stack-resources` on `forge-import-identity-cfn-execution`
   through the approved IAM process. Read it back. Confirm that the bound
   policy omits `POST /apis` and allows root, child-resource and tagging
   mutations only for that ID. Verify an unrelated API's resources are denied.
   The [V2 IAM reference][gateway-iam] authorizes tagging with HTTP-verb
   actions, and those are the actions granted. The [CloudFormation stage
   provider schema][provider-schema] disagrees about the literal action names,
   and an [AWS re:Post report][stage-tagging] describes a stage-creation
   authorization error involving one of them. Verify `$default` stage creation
   in the first approved service deployment. If AWS rejects it despite the
   documented exact-ID permissions, stop before App configuration and obtain a
   supported authorization path from AWS.
4. **Deploy the service.** Prepare the App credentials secret and all required
   environment variables. Merge a reviewed follow-up PR setting
   `Metadata.ForgeImportDeployment.ApiId` in
   `infra/forge-import-webhook/template.yaml` to the exact approved ID.
   That functional change is on a watched path and triggers a new main-only
   deployment. Approve the workflow. It verifies the stack output and
   execution policy before uploading and deploying the package. Keep
   `ImportButtonEnabled` disabled initially.
5. **Record the endpoints.** Read `WebhookUrl`, `HealthUrl`, `AdmissionUrl`,
   and the secret ARNs from the service outputs. The bootstrap stack still
   owns the API and its stable ID. The service owns `$default`, the routes,
   integrations, and Lambda invocation permissions for those three routes.
   This is a first deployment; there is no existing API to migrate.

**Historical snapshot before run 48859781044 (superseded by the
[recovery record](importer-service-recovery.md)).** Steps 1–3 are complete and the step 4 API ID
change is prepared in `infra/forge-import-webhook/template.yaml`, but the
service deployment remains gated. The five required service variables in the
table above (`FORGE_WEBHOOK_APP_SECRET_ARN`, `FORGE_WEBHOOK_APP_CLIENT_ID`,
`FORGE_WEBHOOK_INSTALLATION_ID`, `FORGE_WEBHOOK_MLFLOW_TRACKING_URI`,
`FORGE_WEBHOOK_MLFLOW_WORKSPACE`) are unset, and a read-only prefix listing
of Secrets Manager confirmed the `forge-import-webhook-` App credentials
secret is not provisioned. The App installation has Checks write plus
Contents/Issues/Pull requests write but still lacks the Actions repository
permission needed for later dispatch. Hold the service deployment approval
and keep readiness `false` until those are filled through the approved
processes; merging the API ID change before then triggers a main-only
deployment that fails closed at the missing-settings check. The App private
key is not copied into AWS or GitHub configuration, and no live App or
credential state is claimed beyond the records above.

No local `aws cloudformation deploy`, SAM deploy, or equivalent is a supported
path for this stack.

[stage-tagging]: https://repost.aws/questions/QUMw9zvPe8RQ6SiE7YDEKmRQ/http-api-createstage-denies-tagresource-but-iam-access-analyzer-says-the-action-is-invalid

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

1. Follow [First deployment](#first-deployment): apply the bootstrap identity
   after approval, deploy the bootstrap stack through the protected workflow,
   obtain separate approval to bind the returned API ID, and merge the
   reviewed API ID change to trigger service deployment. The trusted
   `benchmark-import-pr.yml` must be on `main` before enabling clicks.
2. Update the App permissions, event subscription, webhook URL, and secret;
   approve the installation change.
3. Set the environment dispatch secret and `FORGE_IMPORT_ADMISSION_URL`.
4. Obtain explicit readiness enablement approval only after the
   [pre-enablement prerequisites](#pre-enablement-prerequisites) pass,
   and keep the two readers of the setting distinct. Changing
   `FORGE_IMPORT_BUTTON_ENABLED` alone deploys nothing: the deployment
   workflow has no `workflow_dispatch` and runs only on a `main` push to the
   watched paths above. Before merging any readiness change, the deployment
   job's value is already visible: every deployment passes
   `ImportButtonEnabled` explicitly — the `FORGE_IMPORT_BUTTON_ENABLED`
   GitHub configuration variable visible to `forge-import-webhook-production`
   when it is set and valid (`true` or `false`), otherwise the reviewed `ImportButtonEnabled`
   default read from the watched template itself. An invalid value fails the
   deployment, and CloudFormation keeps the previous stack parameter when one
   is omitted on an existing stack, so the explicit value is what makes a
   reviewed default change apply. A `false` override wins over the reviewed
   default: a stale `false` variable keeps deployments disabled even after
   the default turns `true`. Clear it before merging — remove
   `FORGE_IMPORT_BUTTON_ENABLED` from the deployment environment and clear any
   repository or organization value inherited by that job. Removing only the
   environment override can expose a repository-level `false`. Confirm the
   effective value is unset so deployment uses the reviewed default. Do not set the
   variable to `true` before then: the publisher reads the same variable
   and would show the button while the worker still rejects clicks. Then,
   in order:
   1. Merge the reviewed enablement — the stack's `ImportButtonEnabled`
      default in `infra/forge-import-webhook/template.yaml` (a watched path)
      from `false` to `true` — to `main` like any other change; that merge is
      the deployment trigger, and the approved main-only deployment applies
      the enabled value for accepting clicks and publishing successor
      checks.
   2. Verify the applied stack parameter is `true` before turning the button
      on — for example, `aws cloudformation describe-stacks` for
      `forge-import-webhook` filtered to the `ImportButtonEnabled` parameter.
      Until then the worker's disabled gate still rejects clicks.
   3. Set the repository variable `FORGE_IMPORT_BUTTON_ENABLED=true`. The publisher workflow
      `forge-import-check.yml` reads the variable directly and publishes the
      action only when it is exactly `true`; setting it earlier would show a
      button while the worker still rejects clicks. Keep it consistent with
      the reviewed template value.
   After that approved readiness flip and deployment, publish a fresh check
   on an explicitly selected test PR through `forge-import-check.yml` or a
   normal PR event. A live click requires separate authorization for that target.
5. Run the [post-enablement verification](#post-enablement-verification) only
   after that authorization. PR #210 remains read-only, not an authorized test
   target. Do not claim the importer is operational until all gates pass. On
   failure, disable the button and settle accepted work through [Rollback](#rollback).

## Live verification gates

### Pre-enablement prerequisites

- The full-service stack is `CREATE_COMPLETE` or `UPDATE_COMPLETE`, with all
  service resources present; stage-only proof is insufficient.
- `curl -fsS "$HEALTH_URL"` returns `{"status":"ok",...}`.
- Approved App permissions, installation, subscriptions, webhook URL, and secret
  are configured; recent deliveries show a signed `ping` accepted with `204`.
- The protected workflow's dispatch secret matches the service's generated
  secret, and `FORGE_IMPORT_ADMISSION_URL` matches the stack's `AdmissionUrl`;
  all required workflow credentials and variables are configured.
- With worker readiness disabled and publisher readiness false/unset, verify
  a published `Forge evidence` check has no **Import latest data** action.

### Post-enablement verification

These gates require the approved readiness flip/deployment and publisher
enablement in [Sequencing](#sequencing), plus separate authorization for live
clicks and test mutations on the explicitly selected PR. They are operational
acceptance gates, not prerequisites to the readiness flip.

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
     Keep the `issue_comment` subscription and the webhook credentials in
     place until step 3 has released every execution record — not merely
     until the queue looks empty — because a closed-but-unreleased owner is
     settled only through a recovery comment.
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
   watch handoffs to settle. Do not treat a zero queue depth as a settled
   shutdown: the owner is the execution record in the DynamoDB idempotency
   table, which outlives queue consumption. Confirm all three with
   read-only queries: the import queue depth is zero with no in-flight
   queued retries, consistent reads of the execution records show no PR row
   still in `claiming`, `sending`, `dispatched`, `uncertain`, or `closed`,
   and every dispatched workflow run is terminal. A row still in `closed`
   is an unsettled owner: a closed execution that published no successor
   keeps the PR owned until a maintainer recovery comment releases it, so
   shutdown is not complete while any such row exists. A run that cannot be
   settled is closed with the maintainer recovery comment while the webhook
   is still active from step 1. Draining active workflows alone is not
   enough, and neither a visibility-timeout wait nor a queue purge unlocks
   an owned PR.
4. Remove the workflow credentials last. Only after steps 2 and 3 are
   complete — every execution record `released`, including rows that were
   `closed` without a successor — remove `FORGE_IMPORT_DISPATCH_SECRET` and
   `FORGE_IMPORT_ADMISSION_URL` from `forge-evidence` and revert the App
   permission, event, and webhook changes. Keep these credentials in place
   until then: an in-flight run needs them to verify its attestation and to
   admit, and removing them early leaves a dispatched run unable to report
   while its PR remains owned.
5. Revert the offending application change through a reviewed PR. Because the
   deployment workflow triggers on the same paths, the revert republishes the
   prior package and updates the stack through the same environment gate. Keep
   the reviewed API ID and bootstrap ownership in place when rolling back
   application changes so the existing endpoint stays attached.
6. Decommissioning the stacks is a separate, explicitly approved administrative
   operation, not part of the deployment workflow. The two generated secrets,
   the DynamoDB table, the HTTP API, and the artifact bucket are retained by policy
   (`DeletionPolicy: Retain`). Review or export the audit data before deleting
   any retained resource. Do not delete retained secrets or tables silently.
7. The manual `benchmark-import-pr.yml` dispatch path remains available and is
   unaffected.

## Remaining gaps

The provisioning bullets below describe the earlier pre-service snapshot.
For the failed service attempt and resources now present, use the
[current recovery record](importer-service-recovery.md); do not recreate
fixed-name retained resources from this older checklist.

- The bootstrap stack reached `UPDATE_COMPLETE`: the artifact bucket, TLS
  policy, and API `7zohb6zkd9` are created and retained (the first attempt
  had preserved the bucket and TLS policy after API creation failed). No
  application stack deployment, service secret creation, dispatch secret or
  admission URL configuration, webhook configuration, or button click has
  been performed. The App installation has Checks write plus
  Contents/Issues/Pull requests write, but lacks the Actions repository
  permission needed for later dispatch.
- The OIDC provider, deploy role, execution role, and Lambda boundary are
  applied in the deployment account. The reviewed template remains the source
  of truth; later changes require the same administrative review.
- The bound API policy has been applied and verified; the live bound policy
  no longer carries the bootstrap tag exceptions. `logs:DescribeLogGroups`,
  `secretsmanager:GetRandomPassword`, `lambda:CreateEventSourceMapping`, and
  `cloudformation:GetTemplateSummary` remain account-scoped where AWS provides
  no resource type; the event-source mapping is narrowed by a function ARN
  condition.
- The bootstrap tag-endpoint read was a region-scoped exception until the
  exact-ID binding, which is applied; the denial confirmed a tag POST
  authorization, not the request context or whether the provider also needs a
  separate tag GET.
- The Lambda boundary covers the `forge-import-webhook-` secret prefix because
  the pre-created App credentials secret ARN is not known at identity bootstrap
  time. Name that secret with the prefix.
- The protected environment has one required reviewer and administrator bypass
  disabled, but `prevent_self_review` is off. Enable it and add a second
  reviewer if the repository wants a strict independent four-eyes gate.
- Only the deploy role, execution role, region, and boundary variables are set.
  The App secret ARN, App client ID, installation ID, and MLflow variables are
  absent and are required at the service stage. No
  App private key or webhook secret is stored as a variable.
- Local template lint and tests cover both policy phases. The stage-tagging
  discrepancy above still requires the first approved live deployment to
  confirm behavior in the deployment region.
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
