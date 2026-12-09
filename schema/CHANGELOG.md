# Schema changelog

## DSpark speculation

- Recipe v4 accepts `dspark` in `features.speculative_decoding`.

## Controller-selected RHOAI runtime

- Recipe v4 and platform overrides accept `image_selection: controller`.
  This binding omits image/tag/digest and environment-variable requirements;
  it prohibits `image`, `image_env`, `image_visibility`, `image_usage`, and
  image-bound `engine` declarations.
- Only template-rendered RHOAI deployments support this selection. Final serving
  containers must omit `image`, allowing the installed controller to select it.
  Engine metadata remains unknown; this does not grant compatibility or evidence
  badges. Runtime attribution in benchmark evidence remains a separate contract.

## Optional recorded deployment GPU allocation

- Benchmark runs may declare `gpu_allocation` with a positive integer total,
  explicit `deployment` scope and a JSON pointer into a checksummed local artifact.
  Validation replays source integrity and value equality, not execution attestation
  or independent verification of the declared deployment-total semantics.
- Undeclared allocations remain unknown. No hardware inventory or topology-text
  backfill is inferred; the four-run reviewed recipe exception is explicit.
  See "Optional tested GPU allocation" in `docs/comparison-contract.md`
  for review and provenance requirements.

### Configuration-derived tested GPU counts

- Permit `reviewed-recipe` solely for four explicitly allowlisted historical
  manual runs, with maintainer-accepted association, checksummed recipe/manifest
  sources and replayed resource arithmetic. This one-time backfill supplies no
  tested SHA and creates no recipe fallback for future CI/contributor runs.
- Add the optional `gpu_allocation.source.kind: tested-configuration` variant,
  distinct from recorded JSON integer evidence. It binds checksummed historical
  configuration snapshots to the run's tested revision/platform and replays
  bounded replica/role arithmetic. Composite GPU/NIC semantics require an
  explicit maintainer-reviewed declaration and immutable supporting overlay.
- Missing Git history permits declared-provenance snapshot replay; available
  history must match exactly. Counts are not runtime-observed allocation.
- Producer-side capture for future runs is not implemented by this backfill.

## Capped manual AgentX evidence

- Recipes may declare `aiperf-agentx-1m` for the 1,048,576-token capped workload
  recorded in manual AIPerf exports. This names the measured workload accurately;
  it does not add contributor-runner support or grant validation qualification.

## Contributor custom labels

- Recipe v4 adds optional `custom_labels`: up to 12 unique lowercase ASCII
  kebab-case strings of 1–48 characters. Null and noncanonical values are rejected.
  Only `throughput-oriented` and `latency-oriented` are reserved.
- Omitted/empty labels remain supported; labels are recipe-wide declarations,
  independent of serving configuration, evidence, maturity and optimization intent.
  This is an additive v4 change; catalog JSON version 2 adds `custom_labels: []`
  to each entry. See `CONTRIBUTING.md` and `docs/catalog-contract.md`.

## Native local AIPerf replay

- Benchmark-run v2 `local-aiperf` now requires a versioned `local_aiperf`
  normalization contract, tested platform, command, provenance qualification,
  and export-derived workload snapshot. Validation replays checksummed native
  exports. Existing open submissions must migrate via `import_local_aiperf.py`;
  there are no such records on main at introduction. Other evidence sources
  are unchanged. Expected concurrency coverage does not grant validation or
  promote recipe maturity. See `docs/local-aiperf-evidence.md`.

## RHOAI prefill/decode

- `serving.prefill` / `serving.decode` role blocks accept `parallelism` and
  `replicas`. On RHOAI a P/D recipe renders one LLMInferenceService: decode is
  its main template, prefill its `prefill` block. Roles render tensor
  parallelism only; `pp` or `dp` above 1 is refused.
- `serving.router` accepts `scheduler`, `route` and `gateway`, passed as given
  to the LLMInferenceService router (empty means the RHOAI preset).
  `router.values` configures the standalone llm-d router and is refused for an
  LLMInferenceService.

## Contributor Forge evidence

- Benchmark-run v2 accepts `evidence_source: contributor-forge` with explicit
  contributor integrity metadata. The local validator replays checksummed
  request/runtime/KPI inputs against the tested Git snapshot without network
  access. No recipe maturity values or promotion requirements change.

## Actionable reader quickstarts

- Optional `quickstart[].commands` holds a copyable command block and
  `quickstart[].expected` describes the result to check before continuing.
- Existing `step` / `detail` notes remain valid. Reader views display commands
  as inert text; they never execute shell commands or render source HTML.

## Forge base and served model identity

- Results optionally retain explicit `model_name`, `served_model`, and
  `quantization` labels in `model_identity` when the served-model contract is
  present. Fields are nonempty strings; absent labels are not synthesized.
- Intake and offline replay validate the base against `model.yaml`, the served
  checkpoint against `recipe.serving.model` (never a request alias), and any
  quantization against an exact checkpoint/name declaration.
- Historical exact-checkpoint labels retain their normalized result shape;
  original labels remain in run `workload.tests`. Legacy unlabeled tests retain
  their existing behavior, but base-only labels cannot identify a different
  served checkpoint. Raw evidence and admission receipts are unchanged.

## Forge declared model revisions

- Forge run `environment.model_revision` accepts nonempty declared identifiers
  without whitespace or control characters: `main`, tags, branches, and existing
  40/64-character hashes. Intake applies the shared artifact privacy guard.
- The attribution tag remains required and is stored exactly as supplied; Forge
  supplies `main` when using the default model revision. No schema version or
  stored field changes. Tested recipe SHA and runtime image digest rules remain
  unchanged.

## Forge-backed benchmark evidence (run v2)

- Benchmark runs retain v1 compatibility and add v2 `evidence_source` with
  conditional Forge provenance, immutable revision/digest, checksummed raw KPIs,
  and explicit smoke/partial/full-sweep completeness.
- Results add the v2 concurrency `sweep` contract with null latency percentiles,
  `harness`, `completeness`, and `reference_concurrency`. Unknown KPIs remain in
  raw artifacts; local and CI validation replay Forge normalization and reject
  checksum/result drift.

## Add `contributed` maturity level

- `maturity` enum now accepts four values:
  `day-zero`, `contributed`, `validated`, `production`.
- `contributed` marks recipes provided by other Red Hat engineers that have
  been reviewed but not independently tested on our infrastructure.
- Same schema enforcement as `day-zero`: `benchmark_runs` and `image` are
  not required. `validated` and `production` still require both.

## Benchmark artifact external storage

### Structured artifacts

- `benchmark-run.schema.json` `artifacts` items now have a defined schema
  with required `type` field and `oneOf` location: local `path` or
  external `uri` with mandatory `checksum`.
- Supported artifact types: `raw-output`, `log`, `trace`, `model-config`,
  `harness-config`, `metrics-export`, `profile-snapshot`, `other`.
- External URIs support `s3://`, `gs://`, `mlflow://`, and `https://`
  protocols.
- `checksum` uses `sha256:<64-hex-chars>` format, required for external
  artifacts.
- Optional `description` and `size_bytes` fields.
- Validator checks local artifact paths exist and don't escape the run
  directory; external URIs require a checksum.

## Recipe schema v4 layout restructure

### Flat recipe layout

- Recipe path simplified from 9 parts to 4:
  `models/<model-id>/recipes/<recipe-id>/recipe.yaml`
- Stack, version, hardware, and workload no longer encoded in path.
- Recipe ID encodes hardware and deployment context as prefix
  (e.g. `h200-x8-pp2-tp8-agentx-128k`).

### Multi-platform support

- `platform` (singular object) replaced by `platforms` (array, minItems: 1).
- Each platform entry has `stack`, `version`, and `overrides` (path to
  per-platform override file under `platforms/`).
- Override files validated against new `platform-overrides.schema.json`.
- Override merge semantics: `image`/`served_model_name`/`resources`/`router`
  replace; `env` appends; `args` merge by flag; `probes` merge by type.
- Renderer generates manifests per platform into `manifests/<stack>-<version>/`.

### v3 schema removal

- `schema_version` changed from `enum: [3, 4]` to `const: 4`.
- Removed: `platform` (singular), `match`, `deployment.components`,
  `deployment.auxiliary_sources`, and all v3 if/then/else conditionals.
- Top-level `additionalProperties: false` rejects unknown properties.
- `serving` and `platforms` both required at top level.

### Notes schema

- Added `features` property (object with boolean values) to
  `recipe-notes.schema.json`.

## Recipe schema v4 additions

### Image lifecycle

- Adds `image` block with `recommended` (ref, status, why),
  `pin_for_disconnected` (SHA256 digest, status), and `target`
  (convergence image ref, status, why). Status uses the same
  verified/derived/needs-verification state machine as v3.
- `serving.image` remains the operational image string used by
  templates. Validator cross-checks it matches `image.recommended.ref`.
- `image` is required for `validated` and `production` maturity.

### Serving enhancements

- Adds `serving.served_model_name` for the vLLM `--served-model-name`
  endpoint routing value.
- Adds `serving.probes` with optional `startup`, `readiness`, and
  `liveness` overrides. Each can set `failure_threshold`,
  `period_seconds`, `timeout_seconds`, `initial_delay_seconds`, `path`,
  `port`, and `why`. Templates provide defaults; recipe overrides
  specific fields only.

### Features block

- Adds top-level `features` for structured catalog filtering:
  `tool_calling`, `speculative_decoding`, `structured_output`,
  `reasoning_parser`, `prefix_caching`, `kv_cache_dtype`.
- Validator cross-checks feature claims against `serving.args`.
- Moved from `recipe-notes.schema.json` to the recipe itself because
  features are structural claims, not documentation.

### Quantization reference

- Adds optional `quantization` string. Must match an entry in
  `models/<model_id>/model.yaml` quantizations. Gives catalog
  structured quantization filtering.

### Deployment storage

- Adds `deployment.storage` with `type` (pvc, nfs, s3, hostpath),
  typed `pvc` config (name, size, access_modes, storage_class), and
  `why`. Templates can emit storage manifests from this configuration.

### Hardware profile networking

- Structures `network` in `hardware-profile.schema.json` with typed
  fields: `inter_node_transport` (roce, infiniband, tcp, none),
  `inter_node_bandwidth_gbe`, `rdma` (boolean),
  `accelerator_nic_allocation`, `notes`.
- Templates auto-inject networking env vars based on hardware profile
  network type and platform stack (e.g. `KSERVE_INFER_ROCE=True` when
  `rdma: true` + `platform.stack == rhoai`). Recipe `serving.env`
  overrides auto-injected vars.

## Recipe schema v3

### Deployment scope and identity

- `deployment.scope` is the required, canonical node-scope field with values
  `single-node` or `multi-node`.
- `match.nodes` is removed as a supported catalog selector; catalog tooling
  derives node scope from `deployment.scope`.
- Requires explicit platform, hardware-profile, and workload-profile identity.
- Limits workload profiles to the reusable PR #7 benchmark workloads and adds
  deployment-mode plus free-form optimization-intent metadata. `latency` and
  `throughput` remain the standard catalog values.
- Restricts platform-version identifiers to safe path components for CI matrix
  generation.

### Components and container overrides

- Adds manifest-specific component schemas for Deployment,
  LLMInferenceService, LeaderWorkerSet, and the llm-d router. Components
  reference editable `config/` inputs; container settings reuse ordered
  `command`/`args` tokens, `env` values, and optional resource overrides.
- Adds optional per-flag `arg_choices` notes with a required essentiality
  boolean and explanation; an imported manifest may leave the list empty.
- Adds `deployment.auxiliary_sources` for validated references to supporting
  recipe-local manifests such as Services and operator configurations.
- Moves role-specific configuration out of the common deployment object.
- Requires at least one typed deployment component; benchmark runs remain
  optional for day-zero recipes.

### Benchmark evidence and reader notes

- Adds references to benchmark run records for validated and production
  recipes.
- Adds optional, separately validated reader notes for decision rationale,
  image choices, feature claims, omissions, quickstart, known issues, sizing,
  and generated catalog spec references.

## Supporting schemas v1

- Adds model metadata, corrigible hardware-profile, benchmark-run, and
  normalized benchmark-result schemas.
- Benchmark runs record the hardware-profile revision known when they ran.
- Benchmark runs must reference their normalized result; result run IDs
  resolve to exactly one run record.
## Engine metadata foundation

- Added optional image-bound `serving.engine` and platform override `engine`.
- Added `image_usage` classification: custom images require an explanatory note.
- Added one provenance-tracked CUDA/ROCm/CPU release index for contributor-identified
  default RHOAI runtimes, covering patch and EA releases. Image references are optional;
  a recipe image digest is not required for engine resolution.
- New recipes require image identification and resolved metadata during Git-diff validation;
  existing recipes remain compatible with unknown engine versions.
## Private runtime image bindings

- Recipes/platform overrides accept `image_visibility: private` with a direct
  `image_env` name; public literal images remain the default. Bindings are exclusive.
- Engine declarations can bind to `image_env` instead of a literal `image`.
- Benchmark environments can explicitly withhold image identity using
  `image_visibility: private` plus a qualification; `image` and `image_digest`
  are prohibited in that case. Existing public evidence still requires its digest.
## Optional deployment GPU allocation

- Recipe v4 accepts `deployment.gpu_allocation.total_gpus`; platform overrides
  replace it through top-level `gpu_allocation.total_gpus`. Both are positive
  deployment-wide integers. Missing allocation remains unknown.
- Benchmark runs accept reviewed, checksummed JSON provenance for
  producer-recorded `gpu_allocation`, alongside the historical source variants
  above. Optional producer capture does not enforce allocation for every new
  run; see [the allocation contract](../docs/gpu-allocation.md).
# Reviewed authorship and per-platform benchmark validation

- Optional recipe `authorship` records the original GitHub author and originating
  PR, enabling the reviewed migration to derived validation.
- Forge admission receipts v2 bind each output to a serving configuration digest.
  Existing v1 receipts remain accepted and are upgraded only in reviewed migrations.
- Catalog maturity is derived per exact platform from qualifying Forge success;
  contribution origin is an independent additive label.
- See [recipe maturity](../docs/recipe-maturity.md).
