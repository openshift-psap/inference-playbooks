# Importer service recovery proposal

**2026-12-11 — source review only; no recovery or IAM update authorized here.**
Account `194365112018`, region `us-east-1`. The importer service stack is
`forge-import-webhook`; its infrastructure names are unchanged. Keep deployment
approval off until the cleanup prerequisite below is verified, and importer
readiness off until the pre-enablement prerequisites pass and enablement is
explicitly approved. Operational acceptance requires the subsequent authorized
live verification gates. This record supersedes
the pre-deployment status in the [AWS runbook](forge-import-webhook-aws.md).

## Current status: stage proof verified, full update prepared

PR #261 merged as `7ff6caf02a5e42d3120f1307498945657b95e1f4`.
[Run 48904836076](https://github.com/openshift-psap/inference-playbooks/actions/runs/48904836076)
succeeded. Independent read-only AWS verification confirmed `forge-import-webhook`
is `CREATE_COMPLETE` and owns only `HttpApiStage`: API `7zohb6zkd9`, stage
`$default`, `AutoDeploy: true`. The exact stage-collection literal
`apigateway:TagResource` grant was applied and resolved the runtime denial.
Full-service deployment was skipped; **stage proof is not an operational importer**.

Source metadata now selects `service`, keeping `ImportButtonEnabled: 'false'`
and the same API ID. Before approving this full update, verify separately
authorized cleanup of the retained generated webhook/dispatch secrets and
`forge-import-webhook-idempotency` table; no imports have ever run. Preserve
the IAM roles, bootstrap API/bucket, and separately provisioned App credentials
secret. Cleanup verification is a deployment prerequisite, not established by
this source change.

The full update retains the same stack and `HttpApiStage` logical/physical
identity without replacement, adding routes, per-route settings, and remaining
service resources. The proof template, phase guards, capabilities, and
`--disable-rollback` behavior remain unchanged. Before readiness enablement,
require full-service stack completion, health, approved App webhook configuration
and signed ping, correct dispatch secret/admission URL configuration, and a
disabled publisher check with no import button, as detailed in the runbook's
[pre-enablement prerequisites](forge-import-webhook-aws.md#pre-enablement-prerequisites).
Then obtain explicit readiness approval and follow the
[enablement sequence](forge-import-webhook-aws.md#sequencing): deploy the reviewed
readiness flip, verify the worker's applied setting, then enable the publisher.
Only afterward perform a **separately authorized live click on an explicitly
selected test PR** and all remaining
[live verification gates](forge-import-webhook-aws.md#post-enablement-verification).
PR #210 remains read-only; it is not an authorized test target. Do not claim an
operational importer until all gates pass. If verification fails, disable the
button and settle accepted work through the documented
[rollback path](forge-import-webhook-aws.md#rollback).

## Historical plans — superseded, not execution instructions

**Everything below is historical, including the older preserve/import proposal,
approval sequence, resource inventories, and import/adoption prerequisites. Do
not execute these plans or use their identifiers as a cleanup manifest.** The
current path is separately authorized cleanup of unused retained generated
secrets/table, verification of that cleanup, then a full-service update of the
existing stage-owning stack as described above. Preserve IAM roles, bootstrap
API/bucket, and separately provisioned App credentials. The older proposal to
preserve and import the generated secrets/table is superseded.

## Historical stage-proof plan (before the successful proof)

PR #259 merged as `13ba0f450121de7113a68c8da26dcf2c2fe6c5b8`.
[Run 48869589289](https://github.com/openshift-psap/inference-playbooks/actions/runs/48869589289)
still failed with the same `HttpApiStage` `apigateway:TagResource` denial.
The parent investigation reports the service stack now **`ROLLBACK_COMPLETE`**,
the bootstrap healthy, and API `7zohb6zkd9` with no stages or routes.
The newly retained generated secret suffixes are `webhook-YIM5W1` and
`dispatch-pOPLez`; the table remains `forge-import-webhook-idempotency`.
No imports have ever run. The older inventory below is historical, not a cleanup
manifest. Reconfirm physical IDs before any separately authorized operation.

The region's `AWS::ApiGatewayV2::Stage` provider schema (`describe-type` in
`us-east-1`) lists `apigateway:POST` and literal `apigateway:TagResource` for
create, and `TagResource`/`UntagResource` for tagging. The runtime denial agrees
with that schema even though Access Analyzer reports `INVALID_ACTION`.
A [public tested case](https://repost.aws/questions/QUMw9zvPe8RQ6SiE7YDEKmRQ/http-api-createstage-denies-tagresource-but-iam-access-analyzer-says-the-action-is-invalid)
also supports the literal grant on the stage collection, but tested
`AutoDeploy: false`. Our `AutoDeploy: true` case remains **unproven live**.
The earlier assertion that the literal must never be granted was incorrect.

The candidate adds only `ApiGatewayStageCreateTag`: `apigateway:TagResource`
on `arn:${AWS::Partition}:apigateway:${AWS::Region}::/apis/${ForgeApiId}/stages`,
conditioned on the deployment region, present only after exact API binding.
Existing encoded tag-endpoint verbs, including `PATCH`, stay unchanged.
There is no wildcard action, unbound literal grant, or new role/stack scope.
The live binding validator derives its expected statements from this source,
so a stale policy is rejected before stage proof.

There is no existing CI cfn-lint/Access Analyzer invocation to disable.
For local template lint use `python3 infra/forge-import-webhook/lint-templates.py`
with `cfn-lint` on PATH. It exempts only `W3037` on this exact conditional
statement's `Action`, checking the complete statement and condition; all other
findings fail. Do not suppress the rule globally or discard Access Analyzer
findings. Record this known provider/validator discrepancy during IAM review.

1. Review/apply/read back the exact IAM candidate under separate authorization.
   Preserve the identity roles, bootstrap API/bucket, and App credentials.
2. Separately authorize **normal manual deletion of the `ROLLBACK_COMPLETE`
   service stack record**, preserving retained resources. The workflow performs
   no deletion and fails with recovery instructions if that record still exists.
3. Approve the fresh main-only deployment through the same protected environment.
   Reviewed metadata `ForgeImportDeployment.Phase` at this point was `stage-proof`;
   only `stage-proof` or `service` is accepted. Pinned checkout, freshness, OIDC,
   bootstrap, and exact live binding verification remain mandatory.
4. The minimal versioned `stage-proof-template.yaml` creates only `HttpApiStage`
   in the **same** `forge-import-webhook` stack: `$default`, `AutoDeploy: true`,
   verified `ForgeApiId`, and identical default route settings. It omits only
   the full stage's dependencies and per-route settings, since those routes do
   not yet exist. Tests reject other drift, including parameter/reference drift.
   An existing stack containing other resources cannot be downgraded to proof.
   Service credential checks, Lambda package download/S3 upload, full deployment,
   and public endpoint output are skipped. The unprivileged package job remains.
5. Both proof and full-service deploys use `--disable-rollback`. A failed proof
   stops; later runs fail closed on `CREATE_FAILED`/`UPDATE_FAILED` pending a
   separately reviewed recovery. There is no service previous-template retry,
   automatic teardown, or recovery loop.
6. Record successful stage creation as **stage proof only**, not an operational
   importer. Then separately review and authorize cleanup of the new retained
   generated secrets/table (no imports have run); this patch does not perform
   or automate that cleanup. Preserve IAM roles, bootstrap, and App credentials.
7. Only after proof and cleanup verification, review a follow-up changing Phase
   to `service`. Its update keeps the same stack and `HttpApiStage` ownership,
   adding routes, per-route settings, and remaining service resources. Perform
   the runbook's live verification gates before readiness/App enablement.

## Historical failure and policy candidate (before PR #259 retry)

[Run 48859781044](https://github.com/openshift-psap/inference-playbooks/actions/runs/48859781044),
from PR #258's merge `7c2eac5771f9520002354b6dd7eaf5d2c44dedea`, attempted service
creation. Read-only stack events confirm:

- `HttpApiStage` failed `CreateStage`: denied `apigateway:TagResource` on
  `arn:aws:apigateway:us-east-1::/apis/7zohb6zkd9/stages`.
- Rollback failed reading `WorkerEventSource`: denied
  `lambda:GetEventSourceMapping` on resource `*`.
- Service status is **`ROLLBACK_FAILED`**, not `UPDATE_ROLLBACK_FAILED`.
  The bootstrap stack `forge-import-webhook-artifacts` is `UPDATE_COMPLETE`;
  it still owns API `7zohb6zkd9` and artifact bucket
  `forge-import-webhook-artifacts-194365112018-us-east-1`.

The identity source proposes exactly two changes:

1. Add `apigateway:PATCH` to `ApiGatewayTagEndpoints`, keeping its three
   existing exact-ID resources and region condition. The [V2 service
   authorization reference][gateway-iam] maps the **TagResource operation** to
   `PATCH`, `POST`, and `PUT`; the bound policy already had the latter two.
    Access Analyzer reported `INVALID_ACTION` for `apigateway:TagResource`.
    That validator result was initially treated as authoritative; the provider
    schema and repeated runtime denial now contradict that interpretation.
2. Add a separate `ReadMissingEventSourceMapping` statement for only
   `lambda:GetEventSourceMapping`, `Resource: '*'`, conditioned on
   `aws:RequestedRegion` equal to the deployment region. The [Lambda IAM
   reference][lambda-iam] supports an event-source-mapping ARN and
   `lambda:FunctionArn` for this read. Those were already granted. The incident
   investigation's direct lookup of UUID
   `cecf134e-6389-4086-86c3-e14b64a45136` returned `ResourceNotFoundException`;
   the rollback denial is consistent with a missing-object read that cannot
   resolve a function condition. The exception permits that read without a
   `FunctionArn` condition. **It also allows reading other mappings in the
   account/region when their UUID is known; it cannot be limited to missing
   objects by this policy.** Approve this broader read scope explicitly.
   Create remains worker-function-conditioned; update/delete retain both the
   mapping ARN and worker-function condition. No mapping write is broadened.

The rendered bound `service-stack-resources` candidate was compared with the
incident's saved live policy: only these two statements differ. Access Analyzer
`validate-policy` returned no findings. Focused source contracts cover the added
verb, rejection of a stale live binding without it, and unchanged mapping-write
scope. These checks establish policy syntax and source boundaries, **not that
CreateStage or rollback will succeed**. No live retry has tested this candidate.
An approved IAM update must be read back before any deployment: the workflow
requires the live API grants to equal the reviewed source.

### Encoded stage targets: unresolved provider behavior

The [ARN reference][gateway-arns] documents a normal stage ARN as
`arn:aws:apigateway:us-east-1::/apis/7zohb6zkd9/stages/$default` and a Tags ARN
as `/tags/{url-encoded-resource-arn}`. The [V2 tagging API][tag-api] documents
HTTP `POST /v2/tags/{resource-arn}`. Neither page proves that the embedded target
for a provider's stage creation contains `/v2/apis`, nor that a stage collection
is itself a taggable resource. The [supported tagging resources][tag-resources]
list `Stage`, not the stage collection.

The prior bootstrap denial did explicitly expose an encoded `/v2/apis/*`
target. The existing bound policy consequently uses encoded `/v2/apis/7zohb6zkd9`,
that prefix plus `%2Fstages`, and plus `%2Fstages%2F%24default`. This incident's
stage error instead exposes the ordinary `/apis/.../stages` collection and the
literal action label rejected by the validator. Ordinary nested stage permissions already include
`PATCH`, `POST`, and `PUT`. Thus a missing tag-endpoint `PATCH` is an
evidence-based candidate, **not a demonstrated explanation of the denial**.
The source change preserves the existing encoded targets; it adds no alternate
encodings, wildcards, or speculative stage permissions. If a separately approved
attempt still fails, stop and obtain the actual authorization target or an AWS
support explanation before changing scope.

## Resources to preserve — historical, superseded inventory

After STS confirmed the account, metadata-only reads on 2026-12-11 found:

| Logical ID | Type | Physical name / identifier | Observed state |
| --- | --- | --- | --- |
| `WebhookSecret` | `AWS::SecretsManager::Secret` | `forge-import-webhook-webhook`; ARN suffix `webhook-n5bugY` | Stack `DELETE_SKIPPED`; secret exists, no deletion date |
| `DispatchSecret` | `AWS::SecretsManager::Secret` | `forge-import-webhook-dispatch`; ARN suffix `dispatch-D7rz4Z` | Stack `CREATE_COMPLETE`; secret exists, no deletion date |
| `IdempotencyTable` | `AWS::DynamoDB::Table` | `forge-import-webhook-idempotency` | Stack `CREATE_COMPLETE`; table `ACTIVE` |

The full secret ARNs share prefix
`arn:aws:secretsmanager:us-east-1:194365112018:secret:forge-import-webhook-`
followed by the suffix shown above. All three logical resources have both
`DeletionPolicy: Retain` and `UpdateReplacePolicy: Retain` in the service
template. Retain does **not** automatically adopt them on a new create; their
fixed names would collide.

CloudFormation also records these non-retained resources as `CREATE_COMPLETE`:
`DeadLetterQueue` (`forge-import-webhook-dlq`), `ImportQueue`
(`forge-import-webhook-imports`), `WorkerFunction`
(`forge-import-webhook-worker`), `WorkerLogGroup`
(`/aws/lambda/forge-import-webhook-worker`), and `WorkerRole`
(`forge-import-webhook-worker-role`). `WorkerEventSource` is `DELETE_FAILED`
despite the missing UUID. Reconcile these stack records against service metadata
before approving cleanup; a stack status alone is not physical-existence proof.
The stage and receiver resources are recorded `DELETE_COMPLETE`.

Do not read secret values or Lambda environment variables for this inventory.
The separately provisioned App credentials secret is not one of the two
generated secrets and is outside this recovery's cleanup scope.

## Proposed approval sequence — historical, superseded

1. **Freeze and inventory.** Keep pending deployments unapproved. Reconfirm
   account, region, both stack IDs/statuses, template retention attributes,
   resource physical IDs, and secret/table metadata. Check queue depth and any
   existing importer execution ownership before authorizing removal of queues
   or workers. Preserve the bootstrap API, bucket, and packaged artifacts.
2. **Review identity separately.** Review the two candidate grants and the
   broader mapping-read tradeoff. An authorized administrator may apply them
   only after separate approval, then read back and validate the policy.
   Applying IAM alone does not recover the service stack.
3. **Review a recovery implementation before any destructive step.**
   [CloudFormation's status reference][stack-status] describes `ROLLBACK_FAILED`
   as failed removal after creation and directs deletion or inspection of
   events. [ContinueUpdateRollback][continue-rollback] applies to
   `UPDATE_ROLLBACK_FAILED`; do not use it here. A routine update, the
   bootstrap's previous-template retry, or rerunning the failed service deploy
   is not an established recovery path for this state.
   The proposed path is a separately reviewed, main-only, approval-gated
   recovery workflow: explicit standard deletion of the failed **service**
   stack while preserving its retained resources, explicit import into a
   newly established service stack, then an ordinary service update.
   Confirm all prerequisites below before authorizing the first deletion.
   If the failed stack cannot be removed normally after fixing the read,
   stop for diagnosis/AWS support; do not force-delete or reset resources.
4. **Separate removal authorization from import/deployment authorization.**
   Approval must name the failed stack ID and enumerate removal of its
   non-retained resources, including queues, logs, worker and role. It must
   explicitly preserve both generated secrets and the table. The current
   deploy role intentionally lacks `cloudformation:DeleteStack`; any temporary
   recovery permission needs exact service-stack scoping, its own review, and
   removal afterward. Do not grant deletion of the bootstrap stack.
   No recovery workflow or deletion permission is implemented in this patch.
5. **Import, then update under separate gates.** After approved standard stack
   removal, verify all retained identifiers still exist and are not managed by
   another stack. Review an import-only change set and execute it only after
   approval. Require `IMPORT_COMPLETE`, verify identities/configuration, then
   approve a normal update adding the disposable service resources. Stop on
   any unexpected create, delete, replacement, or failed status. Do not merge
   these phases into an unattended retry loop.
6. **Verify before enabling.** Confirm stage creation, service completion,
   unchanged secret ARNs/table/API ID, health, signed webhook/admission, and the
   [live verification gates](forge-import-webhook-aws.md#live-verification-gates).
   App configuration and readiness are later explicit approvals. A successful
   policy validation or import is not end-to-end service verification.

### Import/adoption prerequisites — historical, superseded proposal

The [supported-resource table][import-types] lists both
`AWS::SecretsManager::Secret` and `AWS::DynamoDB::Table` as importable.
A read-only `get-template-summary` against this service template in `us-east-1`
returned `Id` as the identifier property for both secrets and `TableName` for
the table. Resolve/verify each secret's `Id` against its full existing ARN in
the reviewed import manifest; do not substitute its name for the identifier
key. The table mapping is
`{"TableName":"forge-import-webhook-idempotency"}`.

Per the [manual import requirements][manual-import] and [import procedure][import]:

- Prepare a versioned import-only template containing the retained logical IDs,
  matching their current configuration and retention policies. Use the same
  service stack name so `${AWS::StackName}` still resolves to the fixed names.
  Remove outputs/references to resources not yet present from this intermediate
  template. Do not submit the full service template as an import operation that
  also creates functions, queues, routes, or the stage.
- Confirm resources are no longer owned by the failed stack. Do not attempt an
  in-place import into `ROLLBACK_FAILED` or adopt a resource owned elsewhere.
- Build a reviewed `ResourcesToImport` manifest with the exact logical IDs,
  types and verified identifiers above. Use an explicit `IMPORT` change set;
  ordinary `cloudformation deploy` does not perform this adoption. Import
  cannot be combined with resource creates, deletes, or property updates.
- Review secret generation properties carefully: import must preserve the
  existing secret versions, and the subsequent full-template update must not
  change `GenerateSecretString` or replace either secret. No secret material
  belongs in the import manifest or template. Verify table key schema, billing,
  encryption and TTL metadata without scanning or rewriting its data.
- Review the later full-service change set for zero retained-resource
  replacements and no secret-generation changes. Check drift after import
  through a separately authorized operation before adding the rest of the
  service. Retained data and secret values must survive both phases.
- Extend the protected workflow with explicit state/identity guards,
  change-set review and phase gates; review required import/tag/read permissions
  against the actual provider before execution. Existing tests/workflow do not
  implement or prove these phases. Do not loosen the API binding/freshness gate.

If import cannot meet those constraints, a separately reviewed external-resource
adoption design could pass the existing secret ARNs and table name/ARN into the
service, conditionally omit their creation, and update all `Ref`/`GetAtt`,
runtime IAM and outputs consistently. That needs an explicit ownership decision
and template/workflow tests; the current template has no such adoption mode.
Do not delete retained resources to make an ordinary create succeed. Deleting
secrets/table, rotating credentials, purging queues, or changing the bootstrap
API/bucket requires new, resource-specific authorization and is not this plan.

[gateway-iam]: https://docs.aws.amazon.com/service-authorization/latest/reference/list_amazonapigatewaymanagementv2.html
[gateway-arns]: https://docs.aws.amazon.com/apigateway/latest/developerguide/arn-format-reference.html
[tag-api]: https://docs.aws.amazon.com/apigatewayv2/latest/api-reference/tags-resource-arn.html
[tag-resources]: https://docs.aws.amazon.com/apigateway/latest/developerguide/apigateway-tagging-supported-resources.html
[lambda-iam]: https://docs.aws.amazon.com/service-authorization/latest/reference/list_awslambda.html
[stack-status]: https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/view-stack-events.html#cfn-console-view-stack-data-resources-status-codes
[continue-rollback]: https://docs.aws.amazon.com/AWSCloudFormation/latest/APIReference/API_ContinueUpdateRollback.html
[import-types]: https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/resource-import-supported-resources.html
[manual-import]: https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/import-resources-manually.html
[import]: https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/resource-import-existing-stack.html
