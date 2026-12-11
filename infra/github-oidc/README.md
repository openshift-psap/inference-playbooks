# GitHub OIDC identity bootstrap

This directory defines the account identity prerequisite for
`.github/workflows/deploy-forge-import-webhook.yml`. It is deliberately outside
`infra/forge-import-webhook/` so an identity change does not trigger an
application deployment.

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
- Apply this template once through the organization's approved GitHub OIDC
  bootstrap/identity pipeline, not through a local stack deployment. If no such
  pipeline or existing organizational role exists, that is a separate approved
  account-administrator prerequisite.

See `docs/forge-import-webhook-aws.md` for the full runbook and inputs.
