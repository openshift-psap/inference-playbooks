# GitHub OIDC identity bootstrap

This directory defines the account identity prerequisite for the importer
webhook. A change to `forge-import-webhook-deploy-role.yaml` on `main` triggers
the protected deployment workflow; the workflow does not apply IAM changes.
Such a change also supersedes any older pending importer deployment. An
unrelated merge leaves the approved, pinned deployment revision eligible.

- `forge-import-webhook-deploy-role.yaml` creates the GitHub OIDC deploy role
  and its CloudFormation execution role.
- The GitHub role can upload a package, manage only the two named stacks, and
  pass only the execution role. It cannot create IAM roles or change trust.
- The OIDC subject is the immutable repository prefix
  `repo:openshift-psap@55542927/inference-playbooks@1331212773` plus
  `:environment:forge-import-webhook-production`, which has no ref claim.
  The numeric owner and repository IDs mean a rename or transfer cannot
  re-point the trust; the `GitHubOidcSubjectPrefix` parameter carries the
  prefix and its pattern rejects wildcards. The protected environment must
  restrict deployments to `main`.
- Apply the reviewed identity changes through the approved IAM process before
  approving the deployment workflow. With `ForgeApiId` empty, the execution
  role can create the named, tagged API and authorize tag-on-create against
  the encoded `/v2/apis/*` target in the deployment region. Bind the exact API
  ID after bootstrap to remove both pre-binding tag wildcards.

See the [importer AWS runbook](../../docs/forge-import-webhook-aws.md) for the
approval sequence, recovery procedure, and inputs.
