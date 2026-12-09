# Recipe origin and benchmark validation

Recipes with reviewed `authorship` use this policy:

```yaml
authorship:
  author: thameem-abbas  # original recipe author, not importer or last editor
  pr: 210               # originating recipe PR
maturity: day-zero      # declared baseline; catalog validation is derived
```

Adding authorship is the migration boundary. Review historical recipes one
originating PR at a time; do not bulk-enable this field. New recipes should
declare it at intake. Maintainer conversion of a contributor's raw manifest
preserves the contributor as author. Author identities are reviewed metadata,
not inferred from the current Git committer or evidence-import bot.

| Origin | Without qualifying evidence | With qualifying evidence |
| --- | --- | --- |
| Original author in root `OWNERS` approvers/reviewers | day-zero | validated |
| Other original author | contributed | contributed + validated |

The catalog retains `declared_maturity`, exposes effective per-platform
`maturity`, and renders the additive `maturity_labels` array. Explicit production
designation is retained only while its platform has qualifying evidence.
The `authorship` record is immutable attribution in normal maintenance; OWNERS
membership is evaluated at build time.

## Automatic validation

At least one committed run must satisfy every condition:

1. Hosted Forge execution succeeded, established by a committed positive
   `forge-import.json` receipt binding the run, results and raw KPI blobs.
2. The recorded workload is exactly `IP-8k/1k` (GuideLLM),
   `aiperf-agentx-128k`, or `aiperf-agentx-1m` (AIPerf).
3. Coverage is `partial` or `full-sweep`. Smoke alone never qualifies.
4. The exact recipe/platform stack and version were tested.
5. Current serving inputs match the receipt's configuration fingerprint.

Forge success is the acceptance gate: there is no additional request-failure
threshold. Error counts and coverage remain visible. Engine resolution and
model-quality/production claims are separate; an unknown engine does not block
the benchmark-validation label. Tested runtime metadata remains unchanged.

Reviewed manual AIPerf and contributor-run evidence do not grant validation.
Source eligibility is centralized in `tools/recipe_maturity.py`. Future sources
such as Crucible require a positive admission verifier and an explicit policy
change; merely adding a source name or caller-supplied success flag is insufficient.
Non-Forge evidence does not change the original author's owner/contributor status.

## Configuration continuity

Version 2 Forge receipts add `configuration_sha256` and `tested_model` to each
output. The fingerprint covers serving recipe fields, the selected platform, canonical model identity,
hardware profile, selected platform overrides/manifests, declared deployment
manifests and shared configuration inputs. Rendering changes therefore also
invalidate evidence when their resulting artifacts change. Other platforms'
override/generated files are not included unless explicitly shared.

Evidence references, authorship, maturity, notes, labels, optimization intent,
image lifecycle prose and deployment verification prose are excluded. Editing
guides does not invalidate validation. Serving input changes in the same PR or
later PRs do. Old measurements remain visible, but no longer validate the changed
configuration. Reverting to matching inputs restores applicability.
Model YAML comments, presentation and unrelated checkpoint variants are excluded.
The receipt retains the tested serving model and canonical declaration so old
KPI measurements replay against their original identity after a checkpoint change.

Site builds need no network or historical tested Git objects to check a v2
receipt. Dirty evidence/receipts cannot grant validation in previews. A valid
receipt is reviewed repository evidence, not cryptographic execution attestation.

## Historical migration

Version 1 receipts remain valid for ingestion but cannot automatically grant the
new label. Re-importing the same run preserves its receipt without silently
upgrading it.

For each approved originating PR:

1. Verify the original author, successful Forge report, approved workload,
   non-smoke coverage, platform, and committed receipt.
2. Compare the serving inputs against the receipt's actual `tested_revision`
   (`fetch_forge_evidence.tested_inputs`); never relabel the tested SHA.
3. In the recipe-specific migration PR, add authorship and upgrade that receipt
   to version 2, adding the digest returned by
   `recipe_inputs.configuration_digest(repo, recipe_path, run["platform"])`
    for each output, plus `tested_model` from
    `forge_model_identity.tested_model_identity(recipe, model)` after the tested
    input comparison. Keep existing blob identities and run/result files intact.
4. Reconcile stale deployment/guide wording with the tested facts. Preserve
   unknown runtime information and claims the benchmark did not establish.
5. Confirm the intended platform is validated and other historical recipes'
   effective labels are unchanged.

Recipes pending migration retain the legacy catalog behavior. For migrated
recipes, the model coverage tracker uses exact-platform benchmark validation
rather than the legacy resolved/same-engine gate.
