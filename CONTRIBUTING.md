# Contributing

This guide covers all contribution paths for Inference Playbooks.

## Issue triage

New issues automatically receive `triage/needs-triage`, including issues opened
without a template or through the GitHub API. Existing labels are preserved.
After reviewing an issue, a maintainer records its workstream, priority and next
action (or closes it with a disposition), then removes `triage/needs-triage`.
Reopening or editing an issue does not automatically reapply the label.

## Quick path: submit raw manifests

If you have a working deployment but not the bandwidth for a full v4 recipe,
submit your manifests directly. A maintainer will convert the submission to
a v4 recipe before merge.

### What to submit

Create a directory under the target model and open a PR:

```text
models/<model-id>/recipes/<recipe-id>/
  raw-manifest/
    deployment.yaml          # your working K8s manifest(s)
    README.md                # optional notes
```

Use the same `<recipe-id>` convention as full recipes (e.g.,
`h200-x8-tp8-aggregated-8k1k`). If unsure, use a descriptive name and
a maintainer will adjust it.

Do not submit Kubernetes `Service` objects. Use operator-managed networking;
Services created by controllers at runtime are not submitted artifacts. This
policy applies to raw intake (including preserved submissions), `config/`,
pinned manifests, and generated `manifests/`, including multi-document bundles
and Kubernetes `List.items`, regardless of filename. Typed `ServiceList`
documents are also prohibited, including empty lists.

### Required information

Include the following in your PR description or in
`raw-manifest/README.md`:

- **Model**: HuggingFace model ID or name
- **Stack and version**: which serving stack and version (e.g., vLLM v0.24.0,
  RHOAI 3.5, llm-d 0.8)
- **Hardware**: GPU type, count, and any topology details
  (e.g., 8x H200 SXM, NVLink)
- **Workload**: which benchmark workload this targets, if any
  (e.g., `guidellm-8k1k`, `aiperf-agentx-128k`)
- **Deployment pattern**: parallelism mode (TP, PP, TP+PP, DP) and node
  scope (single-node or multi-node)
- **Container image**: fully qualified image reference; explicitly identify custom
  images and include a note explaining their use
- **Known prerequisites**: secrets, PVCs, operators, or cluster
  configuration needed to deploy

Mark anything uncertain with "needs review" — maintainers will verify
during conversion.

### What CI checks

CI validates raw-manifest submissions for:

- YAML/JSON syntax (no parse errors)
- No duplicate keys in YAML documents
- No author-supplied `Service` objects (YAML, YML, or JSON)
- Directory is under `models/<model-id>/recipes/<recipe-id>/raw-manifest/`

Local `python3 tools/validate.py --current` permits raw-only intake after these
syntax and layout checks. CI uses `--require-converted-raw`, so a raw-only PR
cannot pass the merge checks until a maintainer adds a sibling `recipe.yaml`
and full recipe validation passes. Contributors may open the raw-only PR first;
conversion happens in the same PR before merge.

### Example PR description

```
## Raw manifest submission

**Model**: RedHatAI/GLM-5.2-FP8-dynamic
**Stack**: vLLM v0.23.0
**Hardware**: 8x NVIDIA H200 SXM (IBMCloud gx3d-160x1792x8h200)
**Workload**: aiperf-agentx-128k
**Deployment**: PP2+TP8, multi-node (LeaderWorkerSet)
**Image**: docker.io/vllm/vllm-openai:v0.23.0

### Prerequisites
- `hf-token` Secret with HuggingFace token
- PVC with model weights mounted at /mnt/models
- 2 nodes with 8 GPUs each

### Notes
- Startup takes ~12 min for cold model load
- Needs `--trust-remote-code` for model loading
```

### What happens next

1. A maintainer converts the raw manifest to a v4 `recipe.yaml` with
   `serving` block and `platforms` entry in the same PR.
2. CI runs full schema validation and template rendering.
3. The raw manifest is retained in `raw-manifest/` for reference.
4. After conversion, `recipe.yaml` and `manifests/` are authoritative.

## Full recipe contribution (v4)

Recipe v4 separates the serving configuration from deployment manifests.
Contributors define what to serve; templates generate Kubernetes YAML.

### 1. Choose the recipe identity

Create a directory:

```text
models/<model-id>/recipes/<recipe-id>/recipe.yaml
```

`<recipe-id>` encodes hardware and deployment context (e.g.,
`h200-x8-pp2-tp8-agentx-128k`). Stack, version, hardware, and workload
are fields in `recipe.yaml`, not path segments.

Choose one of the current workloads: `guidellm-8k1k`,
`aiperf-agentx-128k`, or `aiperf-agentx-unlimited-context`. Adding a
new workload profile requires a schema change to
`schema/recipe.schema.json`.

Set `optimization_intent` separately; `latency`, `throughput`, and a
concise custom description are allowed. Set `deployment.scope` to
`single-node` or `multi-node`.

### 2. Check model metadata

Every model needs `models/<model-id>/model.yaml` with `schema_version: 2`.
Required fields: `huggingface_id`, `model_type`, `architectures`, `source`.

For public models, run `tools/resolve-model.py` to populate from HuggingFace:

```bash
python3 tools/resolve-model.py google/gemma-4-26B-A4B-it --update models/gemma-4/model.yaml
```

For gated models (`source: manual`), fill `model_type` and `architectures`
from your local copy of the model's `config.json`.

### 3. Write `recipe.yaml`

Set `schema_version: 4` and fill the `serving` block:

```yaml
schema_version: 4
recipe_id: gemma-4-tp1-tool-calling
model_id: gemma-4
platforms:
  - stack: vllm
    version: v0.24.0
    overrides: platforms/vllm-v0.24.0.yaml
hardware_profile: hardware-profiles/nvidia-h200-sxm-8x-nvlink-r1.yaml
workload_profile: guidellm-8k1k
deployment_mode: tp1-tool-calling

serving:
  image: docker.io/vllm/vllm-openai:v0.24.0
  model: RedHatAI/gemma-4-26B-A4B-it-FP8-dynamic
  parallelism:
    mode: tp
    tp: 1
  args:
    - flag: --enable-auto-tool-choice
      required: true
      why: Enables tool calling detection in chat completions.
    - flag: --max-model-len
      value: "16384"
      required: true
      why: Memory-bound on single GPU at FP8.

maturity: day-zero
optimization_intent: single-GPU agentic serving
deployment:
  scope: single-node
```

Each platform entry references an override file under `platforms/`.
Create `platforms/vllm-v0.24.0.yaml` (empty `{}` if no overrides needed).
Override merge: image/resources/router replace, env appends, args merge
by flag.

New recipe/platform images must declare `serving.image_usage` (or platform
override `image_usage`) as `default` or `custom`. A custom image requires a
non-empty `note` and an image-bound `engine` version declaration. A default
RHOAI runtime declares its variant (`cuda`, `rocm`, or `cpu`) and uses the exact
release mapping from `engine-versions/index.yaml`. Other default variants and
standalone vLLM stacks need an explicit engine declaration. Recipe image tags
are accepted; a digest is not required for this resolution. Replacing an image
in an override requires fresh identification and, for a custom image, a fresh
note and engine declaration. See [engine-version metadata](docs/engine-versions.md)
for examples and provenance requirements. Benchmark digest requirements are
unchanged.

No `config/` directory needed. Templates handle Kubernetes boilerplate
(security context, probes, labels, GPU resources, shared memory).

For multi-node or P/D disaggregated deployments, add role blocks:

```yaml
serving:
  decode:
    leader_args:
      - flag: --rank
        value: "0"
        required: true
        why: Leader rank assignment.
    exclude:
      - flag: --enable-prefix-caching
        reason: Prefix cache lives on prefill pods only.
  prefill:
    args:
      - flag: --enable-chunked-prefill
        required: true
        why: Optimized prefill throughput.
```

### 4. Override path (optional)

When templates do not cover a requirement (custom sidecars, init containers,
non-standard volumes), add `config/` with a `kustomization.yaml` for
Kustomize patches over the generated base. Set `config_overrides: true`.

### 5. Validate and render

```bash
python3 -m pip install -r tools/requirements.txt
python3 tools/validate.py --current
python3 tools/render.py models/.../recipe.yaml --dry-run
```

The validator checks schema, flag constraints, role block consistency, and
layout. The renderer generates manifests from the serving block.

### 6. Add benchmark evidence when available

Directly submitting benchmark result files in a PR is discouraged. For new
contributor-run benchmarks on supported workloads, use the
[portable contributor runner and maintainer import workflow](docs/contributor-benchmarks.md).
See the [Gemma/GuideLLM execution example](docs/contributor-benchmarks.md#contributor-benchmark-execution-example)
for package preparation, execution, monitoring, and the evidence handoff.
Contributors return the evidence archive and checksum; maintainers review/import
the bundle and handle any storage uploads. Import alone never promotes recipe
maturity.

Check the runner's supported-input contract before preparing a bundle. For
historical results or unsupported workloads, coordinate with a maintainer on
the intake path; native AIPerf exports may use the reviewed
[manual AIPerf intake](docs/local-aiperf-evidence.md). Do not hand-author
normalized `result.json` files.

For new recipes, record the original author's GitHub login and originating PR in
`authorship: {author: LOGIN, pr: NUMBER}`. The catalog derives exact-platform
validation from qualifying committed Forge evidence. See
[recipe origin and benchmark validation](docs/recipe-maturity.md).
Historical recipes are migrated only after individual originating-PR review.

Use `maturity: day-zero` for initial configs with minimal confidence, or
`maturity: contributed` for reviewed recipes provided by other Red Hat
engineers that have not been independently tested on our infrastructure.
`validated` and `production` require `benchmark_runs` and a top-level
`image` lifecycle block.

Benchmark artifacts can be stored locally (`path`) or externally
(`uri` with `sha256:` checksum). Supported external protocols: `s3://`,
`gs://`, `mlflow://`, `https://`.

### 7. Open a PR

Do not push directly to `main`. CI validates and computes affected recipes.

`main` lands through a [merge queue](docs/merge-queue.md): promote the pull
request with the **Merge when ready** button or `gh pr merge <number>` and the
queue builds a group from the current `main`. There is no need to update the
branch first — staleness does not affect mergeability, and a conflicting pull
request is refused at promotion instead of after a CI run.

## Migrating v3 recipes

The v3 schema (`schema_version: 3`, `deployment.components`) is no longer
supported and will not pass validation. To migrate a v3 recipe:

1. Change `schema_version` from `3` to `4`.
2. Replace `platform: {stack: x, version: y}` with
   `platforms: [{stack: x, version: y, overrides: platforms/x-y.yaml}]`.
3. Create a `platforms/` directory with override files for each platform.
4. Add a `serving` block with `image`, `model`, `parallelism`, and `args`.
5. Remove `deployment.components` and `deployment.auxiliary_sources`.
6. Run `python3 tools/validate.py --current` to verify.

See [schema/CHANGELOG.md](schema/CHANGELOG.md) for the full list of v4
schema changes.

## Repository rules

[AGENTS.md](AGENTS.md) documents repository conventions enforced by CI
and tooling: layout structure, file ownership, hardware profile
immutability, benchmark evidence requirements, and validation rules.
These apply to all contributions regardless of author.
## Custom recipe labels

Optionally declare recipe-wide characteristics alongside `optimization_intent`:

```yaml
custom_labels:
  - kv-cache-maximized
```

Use lowercase ASCII kebab-case (letters/digits separated by single hyphens),
1–48 characters per label and at most 12 labels. Duplicate labels, null, whitespace,
uppercase and other spellings are rejected, never silently normalized.
`throughput-oriented` and `latency-oriented` are reserved for automatic labels.
Future reservations require an audit of existing labels.

Omission and `[]` both mean no labels. Labels apply to every platform, including
blocked entries; platform overrides cannot redefine them. They appear as
**Contributor labels — Declared characteristics; not verified performance claims**.
They do not change maturity, evidence validation, manifests or Kubernetes labels.
Keep free-form `optimization_intent` and serving-argument-checked `features`
separate. The catalog supports one exact label filter or All, combined with other
filters; changing models resets filters.

Before choosing a label, consult the [global contributor label index](docs/custom-label-index.yaml).
After adding, removing or renaming labels (or their recipes), regenerate it with
`python3 tools/custom_labels.py` and include the updated document in the PR.
CI checks freshness and presents labels for changed recipes in the maintained PR
comment, including additions/removals and reuse versus new names relative to the
comparison base. The index counts distinct recipes, not platform projections.
The generated YAML has `schema_version: 1` and a `labels` mapping from each
label to a sorted list of repository-relative recipe paths, including blocked
recipes. An empty catalog of labels produces `labels: {}`. Recipe metadata is
the source of truth; this index is programmatically readable, not a registry
that contributors edit independently.
Dashboard-wide label discovery/search is tracked in [#173](https://github.com/openshift-psap/inference-playbooks/issues/173).
