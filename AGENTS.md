# Inference Playbooks repository guide

This repository stores reproducible inference playbooks. A playbook is more
than a manifest: it is a deployable configuration with auditable benchmark
evidence and a concise generated reader view.

## Main-branch changes

Do not push directly to `main`. Changes must be reviewed and merged through a
pull request. A direct push is permitted only as a break-glass response with
explicit approval from a repository owner; record the approval and reason in
the resulting commit or incident record.

CI verifies the GitHub signature of every commit in a PR, not only its head or
eventual squash commit. A `Signed-off-by` trailer is not a signature. Use
`tools/verify_pr_signatures.py --repository OWNER/REPO --pr-number N` to check
published history; see the [signature workflow and remediation guide](docs/forge-benchmark-ingestion.md#verification-tool-contract).

## Recipe PR titles

When adding or changing a recipe definition, platform override, serving
configuration, manifest or raw submission, use this title format:

`<model> | <hardware type> x<count> | <source> | <remarks>`

An existing documented prefix may precede the model identifier. Include the
accelerator type and count. Use exactly one lowercase submission source:
`crucible`, `forge` or `user` (manual). Put all custom details last. If there
are no remarks, omit the final separator. CodeRabbit checks this convention
before merge. Evidence-only imports and documentation-only PRs are exempt.

- `Qwen3-32B | H100 x2 | crucible | validated, FP8, TP2`
- `Qwen3-32B | B200 x1 | forge`
- `Qwen3-32B | H100 x2 | user | update context length to 32k`

## Container images

### Private pre-release images

Declare `image_visibility: private` and `image_env: RHOAI_36_RC_IMAGE` directly
under `serving` or in the selected platform override. Commit only the variable
name; there is no shared registry. Private bindings prohibit literal `image`;
public bindings require `image` and prohibit `image_env`. Omitted visibility is
public. An override replaces the whole binding and discards inherited engine
and usage metadata when that binding changes. Private engine declarations bind
through `engine.image_env` and must cite a public-safe source, never a private
image URL. They do not inherit a GA engine mapping.

Public rendering, validation, previews and package preparation must never resolve
the environment variable. They use a non-deployable `private.invalid` placeholder.
Resolve only at execution, after checking the committed submission and before
deployment. Hosted Forge PR #322 resolves the name from its hub-mounted image
vault; never put the value in hosted job environment variables. Keep the actual reference, tag, registry,
repository and observed digest in restricted diagnostics. Never publish them in
Git, PRs, logs, CI artifacts, import receipts or generated pages. Construct approved
runtime and typed metric records before export; omit arbitrary diagnostics rather
than scrubbing them. Check the complete selected payload, paths and envelope for
private reference, registry/repository and digest identifiers; fail export if any
remain. Bare tags must not collide with public protocol text such as `apps/v1`.
Failed runs publish no fallback archive. Never invent a replacement digest.

Each benchmark snapshots `environment.image_visibility: private`. Public replay
checks the sanitized configuration and measurements, not the withheld image
identity; contributor evidence remains contributor-controlled. Display the
pre-release qualification beside results. RC measurements may appear under the
intended GA platform without exact-image reconciliation or a mandatory GA rerun.
Switching to a public GA deployment image must not relabel old measurements or
reveal their private identifiers. Other evidence applicability checks still apply.

Use the updated contributor runner or the matching Forge PR #322 implementation.
Hosted private imports require contract v3, a binding matching the tested recipe,
placeholder submissions and sanitized runtime image IDs. Legacy hosted contracts
cannot admit private evidence. See [private image workflow](docs/private-images.md).

### Public image metadata

Template-rendered RHOAI recipes may instead declare `image_selection: controller`
to omit the serving image and use the installed LLMInferenceService runtime.
This binding prohibits explicit image/visibility/usage/engine metadata and uses
the release index for the catalog engine. It is not supported for standalone or pinned
manifests. Benchmark runtime provenance and privacy requirements still apply.

Use fully qualified container image references; never use a short image name.
Prefer a maintained upstream image appropriate for the workload; identify and
explain custom runtime choices.

New recipes/platforms and changed effective images require `image_usage`
(`default` or `custom`) and resolvable engine metadata. Default RHOAI runtimes
declare a variant and use the exact release mapping in `engine-versions/index.yaml`.
Standalone vLLM and defaults without a mapping need an explicit image-bound
`engine` declaration. Custom images require a non-empty `image_usage.note` and
an explicit declaration; they never inherit a default-runtime engine mapping.

An explicit `engine.image` must equal the effective image reference. Declaration
binding with reviewer verification of the supporting source is the accepted
contract; automatic container inspection is not required. Do not infer an engine
version from an image tag. Tags are accepted for recipe engine resolution;
benchmark evidence retains its separate digest/provenance requirements.

Notify the user when changing an image reference in a platform override: a
different reference discards inherited `image_usage` and `engine`. This includes
tag-to-digest changes; the tools do not establish that different strings identify
identical contents. Identify the replacement in the override, including a fresh
note and image-bound declaration for a custom image. If supporting information
is unavailable, report what is missing rather than inventing it. Base metadata
may be inherited only when the effective image reference is exactly unchanged.
See [engine-version metadata](docs/engine-versions.md) for examples and provenance.

## Repository layout

Use this hierarchy for new model playbooks:

```text
schema/
  recipe.schema.json
  platform-overrides.schema.json
  model.schema.json
  CHANGELOG.md
hardware-profiles/
  <hardware-profile>.yaml
engine-versions/
  index.yaml
infra/
  forge-import-webhook/  # Forge import webhook infrastructure
models/<model-id>/
  model.yaml
  recipes/<recipe-id>/
    recipe.yaml
    platforms/
      <stack>-<version>.yaml   # per-platform override files
    raw-manifest/              # initial-release intake, when used
    config/
    manifests/
      <stack>-<version>/       # generated per platform
    guides/
    benchmarks/
    results/
benchmarks/                     # shared workloads and contributor runner
docs/
site/                           # authored catalog UI
.build/site/                    # ignored generated site/catalog bundle
tools/
.github/workflows/
```

`<recipe-id>` encodes hardware and deployment context as a prefix, such as
`h200-x8-pp2-tp8-agentx-128k` or `h200-x8-mtp-single-gpu-8k1k`. Stack,
version, hardware, and workload are no longer path segments — they are fields
in `recipe.yaml`.

Each `recipe.yaml` declares a `platforms` array with one or more entries.
Each platform entry specifies `stack`, `version`, and `overrides` (path to a
file under `platforms/`). Override files are validated against
`platform-overrides.schema.json`. A platform with no customizations uses an
empty override file.

Each `recipe.yaml` must explicitly reference the matching root-level
`hardware-profiles/<hardware-profile>.yaml`.

Recipe v4 requires `deployment.scope` to be either `single-node` or
`multi-node`.

Each recipe declares `optimization_intent` as a concise catalog label.
`latency` and `throughput` are the standard values, but a recipe creator may
use a more specific free-form intent. This is not a directory level or a claim
inferred from the path. Multiple recipes for the same workload may have the
same intent.

Each recipe declares `maturity` with one of four levels:

For recipes with reviewed `authorship`, the catalog derives effective maturity
per platform using [the benchmark validation policy](docs/recipe-maturity.md).
Original authors in `OWNERS` have no contributed label; other authors retain it
alongside validated. Successful committed Forge evidence for `IP-8k/1k`,
`aiperf-agentx-128k`, or `aiperf-agentx-1m` qualifies at partial/full coverage,
including runs with request errors. Smoke and non-Forge evidence do not qualify.
The tested serving inputs and exact platform must match. Engine resolution is
independent. Historical migrations require individual originating-PR review;
adding authorship and a reviewed v2 receipt enables the new policy.
The following declared baseline and legacy rules remain for unmigrated recipes:

- `day-zero` — initial config with minimal confidence.
- `contributed` — provided by other Red Hat engineers, reviewed but not
  independently tested on our infrastructure.
- `validated` — tested on our silicon with benchmark evidence against ground
  truth. Schema requires `benchmark_runs` and `image`.
- `production` — validated and hardened for production use. Same schema
  enforcement as `validated`.

Use `day-zero` for brand-new or raw-intake recipes. Use `contributed` when
a recipe comes from a trusted internal source but has not been independently
tested on our infrastructure. Do not set `validated` or `production` without
committed benchmark evidence.

## Ownership and source of truth

For the initial release only, a contributor may open a PR containing raw YAML
or JSON manifests under a leaf's `raw-manifest/` without creating
`recipe.yaml`. The PR should identify the model, stack/version, hardware,
workload, deployment pattern, and known prerequisites; uncertain details may
be called out for review. Thibrahi or Saketh converts the submission in the
same PR before merge. CI checks raw syntax and duplicate keys on submission,
then requires a sibling `recipe.yaml` and full validation before merge. Do not
require raw-only contributors to author notes, benchmark results, or generated
files. This exception ends after the initial release.

Do not submit Kubernetes `Service` or `ServiceList` objects. This includes raw
intake and preserved submissions, `config/`, pinned manifests, generated outputs,
multi-document bundles, and `List.items`, regardless of filename. Services
created by controllers at runtime are not submitted artifacts. See
[raw submission rules](CONTRIBUTING.md#what-to-submit).

- `models/<model-id>/model.yaml` owns model identity and model-wide metadata:
  family, parameter count, Hugging Face identifier, license/access
  requirements, and available quantizations.
- `hardware-profiles/<hardware-profile>.yaml` owns hardware and
  applicable network/interconnect facts. Keep GPU model/count/memory,
  topology, host requirements, and any RDMA/RoCE/DRA/SR-IOV configuration
  together.
- `recipe.yaml` owns the workload-specific serving configuration via the
  `serving` block (image, model, parallelism, args, env, resources, port),
  multi-platform targeting via `platforms`, and references to
  manifests/benchmark runs.
- `platforms/` contains per-platform override files referenced by
  `platforms[].overrides`. Override merge: image/resources/router replace,
  env appends, args merge by flag. Templates derive the K8s component kind
  from `(platform.stack, parallelism.mode)`.
- `config/` contains optional Kustomize overlay patches when
  `serving.config_overrides` is true.
- `raw-manifest/` preserves the initial submitted inputs for maintainer
  conversion. It may contain multi-document YAML or JSON and an optional
  README. After conversion, `config/` and `recipe.yaml` are authoritative.
- `manifests/` contains renderer-owned outputs and explicitly declared hand-authored
  inputs. Do not hand-edit renderer-owned outputs; change `recipe.yaml`,
  `platforms/`, or `config/` and run the renderer. A declared `pinned_manifest`
  (with `pinned_reason`) or `deployment.manifests[]` entry with `generated: false`
  identifies a hand-authored exception. Do not add exceptions merely to hide drift.
- `benchmarks/` contains reproducible harness inputs, workload definitions, and
  trace references. `results/` contains sanitized raw run artifacts and their
  parser-generated normalized results.
- `guides/` contains explanatory prose. It may embed generated tables, but it
  must link to the underlying recipe, manifest, and evidence rather than copy
  mutable values. Optional `guides/notes.yaml` holds catalog presentation,
  decision rationale, intentional omissions, image-choice status, feature
  claims, quickstart steps, insights, known issues, and sizing pointers. Recipe
  `notes` references it. Display specs point to source fields rather than copy
  mutable values. A manifest import may leave rationale fields empty; do not
  invent explanations or evidence.
- `site/` owns the catalog UI. `tools/build-site.py` generates the ignored
  `.build/site/` bundle, including `catalog.json` and build provenance. Do not
  hand-edit or commit that output, or recreate the obsolete `catalog/catalog.json`.

## Immutable hardware profiles

Hardware-profile files are stable but corrigible. Each profile contains a
`profile_revision` and a correction log. Corrections may fix factual errors or
add missing stable detail, but must increment `profile_revision` and explain
the change. A different accelerator type or count requires a new profile file
because it changes the `accelerator_key`.

Every benchmark run records the referenced profile path and the profile revision
known when it ran. Git history preserves the prior profile contents when later
corrections add missing facts.

Network configuration remains part of the hardware profile until the project
has enough independently validated network variants to justify a separate
profile type. Do not infer hardware or network properties from directory names,
hostnames, or log text.

Dependency direction is one-way: recipes and benchmark runs reference a
hardware profile; hardware profiles must not reference recipes, result runs,
or their documentation. This prevents circular evidence dependencies.

Every hardware profile provides an `accelerator_key` derived only from
accelerator vendor, type, and count (for example `nvidia-h200-x8`). Catalogs
use this key to compare/select runs that use the same accelerators but differ
in CPU, memory, provider, storage, or network configuration. Do not use the
host-specific profile ID for that comparison.

## Catalog claims and publication

Catalog entries describe actual recipe/platform combinations. Final generated,
pinned, or overlaid artifacts remain deployment truth; do not invent equivalent
standalone commands. HF organization/model links derive from canonical model
identity. Quickstart notes may include `commands` and `expected`; these are inert
display text. Source prerequisites explicitly rather than guessing storage or
model-download requirements from deployment scope.

Declared maturity is separate from evidence completeness and engine compatibility.
Legacy validation badges require applicable benchmark/configuration proof and a resolved
engine; migrated recipes use the Forge-success policy above. Preserve the original
tested platform and engine attribution, including earlier-engine qualifications.
Filter/display measurements by the recorded per-harness workload and platform,
not by relabelling them to match the recipe's intended workload. See the
[catalog contract](docs/catalog-contract.md) and [evidence ingestion](docs/forge-benchmark-ingestion.md).

Local catalog/site builds do not publish. PR checks produce unprivileged preview
artifacts. The main-branch Pages workflow builds a combined production/staging
bundle, sourcing staging from `staging/all-pr-manifests`; it does not promote PR
preview artifacts. Keep build provenance and source revisions intact. Workflow
definitions are not proof that live environment permissions or protection are
configured; see `.github/workflows/pages.yml` for publication gates.

## Model coverage ownership

One tracking issue per model owns the planned recipe/platform targets. Catalog
inputs own implementation, maturity, and evidence status; do not maintain a
parallel status table. Each target must meet its own completion criterion.
`validated` completion requires applicable evidence tested on that
exact stack/version (same-engine for legacy entries); a different-platform badge does not
satisfy it. Passing CI or closing an issue does not establish completion, and
closing a tracking issue does not retire its plan.

Use the model-coverage issue form, `tools/model_coverage.py` evaluator, and
dry-run-default `tools/model_coverage_sync.py`. Dashboard writes are explicit
opt-in operations; the trusted sync workflow uses a protected environment and
short-lived GitHub App tokens. See [model tracker](docs/model-tracker.md) for
target definitions, current authentication, and reviewed sync instructions.

## Benchmark evidence

### Choose the evidence workflow

Direct submission of benchmark result files in a PR is discouraged. Direct new
contributor-run benchmarks to the
[contributor bundle workflow](docs/contributor-benchmarks.md), after checking its
supported-input contract. Contributors return the evidence archive and checksum
for maintainer review/import rather than hand-authoring normalized results.
For historical results or unsupported workloads, coordinate the intake path with
a maintainer; the reviewed manual AIPerf workflow below remains available for
eligible native exports.

- **Manual native AIPerf exports:** stage sanitized exports and a run record, then
  use `tools/import_local_aiperf.py` (dry-run default; `--apply --reviewed` after
  review). Local validation replays `local-aiperf` records from checksummed native
  exports. Preserve tested runtime attribution and unknown provenance; this does
  not promote maturity. See [manual AIPerf intake](docs/local-aiperf-evidence.md).

- **Forge, after merge:** `benchmark-ingest.yml` selects the latest trusted
  successful report, routes it to the approved report workspace, and opens or
  updates a separate evidence PR. Post-merge imports are additive; publication
  preserves existing import-branch history. See [Forge ingestion](docs/forge-benchmark-ingestion.md).
- **Forge, open recipe PR:** an eligible PR shows an App-owned `Forge evidence`
  check with an **Import latest data** action pinned to the latest trusted
  successful run; an authorized maintainer click dispatches
  `benchmark-import-pr.yml` with a short-lived signed attestation. The same
  workflow remains available by explicit maintainer dispatch with the PR number
  and successful report comment ID. Same-repository branches receive a signed
  evidence-only commit guarded by the exact prepared head; forks or oversized
  imports receive a patch. For affected recipes, the selected execution replaces
  previous evidence in the current tree, retaining all its harnesses.
  Re-selecting it revalidates the source and makes no commit when evidence
  matches. The click handler is a deployable AWS App webhook service under
  `infra/forge-import-webhook`, not an Actions workflow. It is deployed only by
  the main-only GitHub OIDC workflow
  `.github/workflows/deploy-forge-import-webhook.yml`; local stack deployment is
  not a supported path. See
  [open-PR import](tests/forge/README.md#maintainer-workflow-open-pr), the
  [import check contract](docs/forge-import-check.md), and the
  [AWS deployment runbook](docs/forge-import-webhook-aws.md).
- **Contributor-run benchmarks:** use `tools/prepare_contributor.py`, the packaged
  `run.sh` and monitor, then `tools/import_contributor.py` for maintainer intake.
  Prepare committed inputs and a fresh package/run ID and output directory for
  each attempt. After privacy review, return only the evidence archive and
  checksum; keep progress files and private diagnostics local. Import is
  read-only by default. After human privacy/provenance review, use
  `--apply --reviewed`, inspect the diff, and open an evidence PR. The importer
  does not commit, push, open a PR, or change maturity. See
  [contributor benchmarks](docs/contributor-benchmarks.md).

The contributor runner currently supports one serving object on one platform:
Deployment, LeaderWorkerSet, or PVC-backed LLMInferenceService. Supported
workloads are `guidellm-8k1k`, `guidellm-smoke`, and `aiperf-smoke`; AgentX is not
supported. Check the guide's supported-input contract before preparation rather
than adapting unsupported workloads or resource bundles silently.
`contributor-forge` records contributor-controlled execution, not independent
validation. An archive checksum establishes integrity, not execution attestation.

Explicit maintainer-requested evidence publication is an authorized workflow;
it does not permit ordinary regeneration to silently commit to a contributor's
branch. Report import outcomes, failures, and patch delivery to the user.

### Preserve attribution and completeness

Preserve the actual tested recipe SHA; never replace it with a later PR head,
merge SHA, or Forge code SHA. Historical tested revisions must satisfy the
importer's ancestry and matching-input checks. If deployment inputs changed,
rerun the benchmark rather than relabel old evidence. Keep recipe revision,
declared model revision, checkpoint/load path, API alias, and runtime image digest
distinct. Do not invent immutable model resolution or missing optional harness
labels to make an import pass.

Current Forge parent imports verify execution and bundle records even when
attribution tags exist. Bundle v1 permits absent-namespace placement; v2 also
permits the specifically recorded Deployment CI node-selector transformation.
Do not apply arbitrary serving repairs. Retain the importer-generated provenance
and expectation snapshots for offline replay. `smoke`, `partial`, and `full-sweep`
come from normalization against recorded workload expectations, not just the
observed concurrency points. A smoke run does not promote maturity. For migrated
recipes, qualifying Forge imports derive per-platform validation; other imports
do not promote it or prove the recipe's nominal workload was benchmarked. See
[the ingestion contract](docs/forge-benchmark-ingestion.md).

### Evidence records

Every published benchmark metric must be traceable to a committed result run.
A result run records:

- harness configuration and exact command;
- workload definition and sanitized trace/prompt provenance;
- model revision and image digest;
- stack, driver, CUDA, storage, and relevant environment details;
- raw harness output, checksums, and a parser-generated normalized result.

Each run record points to its normalized `result.json`; the result points back
to exactly one run ID. Validation rejects duplicate run IDs, unreferenced
results, and references that escape a recipe or run directory.

Raw output is authoritative. Parsers/normalizers must be standalone local tools
that run in pre-commit and CI; README/catalog summaries are generated from the
normalized result and must never be hand-copied. Preserve explicit units and
missing values. Do not fabricate a metric from a log or silently drop an
unknown field.

Do not commit credentials, private prompts, hostnames/IPs, model weights, or
large sensitive logs. For essential large artifacts, commit their provenance
and immutable checksum plus a durable external location.

## Tooling

- `tools/validate.py` — validates JSON schemas (draft 2020-12) with a shared
  `referencing.Registry` across the schema files, cross-file references, profile
  revisions, recipe layout, per-platform constraint checking, and benchmark
  provenance. `--current` is a baseline-free check; use staged/diff validation
  before submission as described below.
- `tools/render.py` — renders Kubernetes manifests from v4 recipes. Iterates
  each platform entry, merges overrides, evaluates flag constraints, selects
  a Jinja2 template from `(platform.stack, parallelism.mode)`, and writes to
  `manifests/<stack>-<version>/`. Supports eligible pinned manifests (verbatim copy),
  Kustomize overlays (`config_overrides: true`), and shell-safe quoting for
  LWS `sh -c` args via `shellquote` filter.
- `tools/constraints.py` — stackable flag constraint engine. Constraints in
  `schema/flag-constraints.yaml` scope by `model_type`, `platform`, and
  `parallelism` to remove or force specific vLLM flags. Evaluated
  per platform entry.
- `tools/resolve-model.py` — populates `model.yaml` from HuggingFace metadata.
  Supports gated models when `HF_TOKEN` is set.
- `tools/recipe_evidence.py` — shared YAML loading with duplicate-key detection.
- `tools/check_manifests.py` — checks generated manifest drift using isolated
  rendering; it does not rewrite contributor files.
- `tools/engine_versions.py` — resolves effective image/engine identification
  after overrides against declarations and the maintained release index.
- `tools/catalog.py` / `tools/build-site.py` — generate a catalog preview / the
  complete site bundle. Local builds do not publish the site.

## Schema files

```text
schema/
  recipe.schema.json              # v4 recipe with serving block, platforms array
  platform-overrides.schema.json  # per-platform override files
  model.schema.json               # model.yaml (schema_version: 2)
  hardware-profile.schema.json    # accelerator, topology, networking
  engine-index.schema.json        # maintained default-runtime release mappings
  engine-version.schema.json      # image-bound engine declaration
  flag-constraints.schema.json    # stackable flag constraint rules
  benchmark-run.schema.json       # benchmark run provenance
  benchmark-result.schema.json    # normalized benchmark results
  recipe-notes.schema.json        # guides/notes.yaml structure
  container-runtime.schema.json   # container spec definitions
  deployment.schema.json          # deployment component refs
  llmisvc.schema.json             # LLMInferenceService component
  leaderworkerset.schema.json     # LeaderWorkerSet component
  llmd-router.schema.json         # llm-d router component
  flag-constraints.yaml           # constraint rules (data, not schema)
```

## Template rendering

Templates live in `templates/<stack>/`. Current template map:

| Stack | Mode | Template | K8s Kind |
|-------|------|----------|----------|
| vllm | tp, dp, tp+dp | `vllm/deployment.yaml.j2` | Deployment |
| vllm | pp, tp+pp | `vllm/lws.yaml.j2` | LeaderWorkerSet |
| rhoai | tp | `rhoai/llmisvc.yaml.j2` | LLMInferenceService |
| rhoai | pp, tp+pp | `rhoai/llmisvc-pp.yaml.j2` | LLMInferenceService |

Templates use `shellquote` (not `tojson`) for args in LWS templates where
`command: ["sh", "-c"]` requires shell-safe quoting. PP/TP+PP templates
support separate `leader_args` and `worker_args` via role blocks.

Pinned manifests (`pinned_manifest` in a platform entry, with `pinned_reason`)
bypass template generation and copy a hand-authored manifest verbatim. They do
not bypass manifest policy or earlier renderer checks. Currently, nonempty base
`serving.prefill` or a truthy base `serving.router.strategy` is rejected before
pin handling; notify the user when a requested configuration hits this limit.
A pin already at its output path is authoritative, not independently reproduced
by the drift checker. See [manifest drift](docs/manifest-drift.md).

## Recipe versions

- **v4** (current): flat layout, `serving` block, `platforms` array,
  template-driven rendering, flag constraints, per-platform overrides.
- **v3** (migration required): `schema_version: 3` with
  `deployment.components` referencing hand-authored manifests. No longer
  validates. Must be migrated to v4.

## Validation and generated files

For raw intake, local `tools/validate.py --current` checks syntax and layout
without requiring a recipe. CI uses `--require-converted-raw`, so a raw-only PR
cannot merge until maintainer conversion and normal recipe validation pass.
Raw-only leaves are not rendered; once `recipe.yaml` is added, normal
affected-recipe selection applies.

Use the local tools that back CI and pre-commit. `tools/validate.py` scans the
repository's recipes and evidence; affected-recipe selection scopes the separate
manifest checks, not all validation. Selection rules are:

- changes below one recipe select that recipe;
- model metadata changes select that model's recipes;
- a newly added hardware profile does not fan out to existing recipes;
- a corrected hardware profile selects only recipes that explicitly
  reference that profile;
- tools, templates, schemas, engine index, workflow, or pre-commit changes select
  every recipe;
- a documented hardware-profile correction validates; an identity change fails.

`--current` skips historical profile-correction and additions-only file-flow
checks, and may only warn for unclassified legacy images. Diff validation
requires resolvable image metadata for new recipes/platforms and changed images;
malformed or conflicting declarations still fail without a baseline.

For staged changes, run:

```sh
python3 tools/validate.py --base HEAD --cached --require-converted-raw
python3 tools/check_manifests.py --base HEAD --cached
```

For committed changes, use `--base <base-sha> --head <head-sha>` with both tools.
CI uses `tools/ci_baseline.py` to select the tested PR merge's actual base parent.
The pre-commit validator allows raw-only intake; the conversion-required command
above also checks the CI merge requirement. Install `tools/requirements.txt` and
Kustomize v5.6.0 for overlays; see [manifest checks](docs/manifest-drift.md).

After a hardware-profile correction, regenerate only its referencing recipes'
outputs and inspect their diffs. Publication is a separate full-repository gate:
`python3 tools/build-site.py` validates sources, checks all manifests, and builds
`.build/site/`. For catalog/UI changes, also run the catalog/browser checks in
[the local preview guide](docs/catalog-contract.md#local-preview). For contributor
runner changes, use [its developer verification](docs/contributor-benchmarks.md#developer-verification),
including the applicable image scan and container smoke checks.

File-flow warnings in diff/staged validation and the maintained PR comment are
advisory ownership checks, not validation failures. Explain the warning to the
user and determine whether the file is obsolete, a declared recipe input/output,
or an intentionally shared helper needing agreed validation ownership. Do not
move files simply to silence a warning; a preparation Job does not automatically
need its own serving recipe. See [file-flow remediation](docs/recipe-evidence.md#resolving-a-file-flow-warning).

Generated-file checks must fail on drift; automation should not silently commit
changes to a contributor's branch.
