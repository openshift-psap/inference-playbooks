# Benchmark comparison v1

`compare.html` is the standalone comparison page. Benchmark recipe cards offer a
top-right Compare control: a single run is toggled directly, multiple runs use
a workload/harness/platform/run-ID picker. Existing run IDs can be copied from
the comparison inventory and added directly. No new recipe-level measurement ID
is introduced.

The comparison surface is graph-only: overlaid measured concurrency sweeps, with
no numeric comparison table or page-wide common-load selector. Each run uses its own numeric
concurrency axis values. Default graphs show output throughput, TTFT p95 and ITL
p95; each graph's metric selector exposes the other explicitly defined statistics.
GuideLLM and AIPerf have separate, initially expanded collapsible sections, each
with independent graph metric choices, harness description and selected-run
metadata/inspectors. Both harnesses can be selected together: eligibility is
evaluated within each section, never across harnesses. Different workload keys
within a harness remain subject to the same exact-identity checks.

## Identity and eligibility

Maintainers guarantee that a workload key denotes an equivalent workload and
assign new keys when it changes. This deliberately supersedes the historical
fingerprint wording in #71/#162. Comparison does not reconstruct fingerprints,
fetch old configurations, or divide the same key by configuration hashes.
Ingestion integrity/replay checks and catalog badge compatibility remain intact.

`tools/comparison.py` resolves the run's own harness expectation, checking explicit
test-label keys for contradictions. Without an expectation it accepts a consistent
explicit harness-specific `benchmark_key`. Validated contributor records use their
matching `workload.key`/`workload.harness`. Manual AIPerf profile names do not
establish approved identity. Keys are exact, with no aliases or recipe-name inference.

Every valid recipe-referenced run is discoverable, including ineligible runs.
Approved-key sweeps require one exact key and harness and valid concurrency points,
but do not require a common load. Duplicate loads, contradictory identity and
unsupported rate semantics produce stable exclusion reasons. `rps` is measured
throughput, never offered load. Rate mode is not supported in v1.

Manual AIPerf sweeps with the same recorded profile and harness can be overlaid
for exploration with a visible **workload equivalence unverified** qualification.
The handwritten profile is displayed as `recorded_profile`, never promoted to an
approved key or a fingerprint. This graph-only allowance relaxes only
`missing-approved-key`, not structural/load errors. Different recorded manual
profiles, mixed manual/approved-key identities and different approved keys remain
separate. The stricter `evaluateSelection`/`selectLoad` API still requires an
approved identity and an actual common load for future head-to-head analysis.

Smoke/partial coverage is conspicuous but does not prohibit comparing a measured
point. Models, platforms, hardware and engines may differ; these are displayed,
not used as an implied equality requirement. Orientation may introduce its own
stricter cohort policy later.

## Generated catalog

The existing catalog schema and entry evidence remain compatible. A new
`comparison: {version: 1, metrics: MetricDefinition[], runs: ComparisonRun[]}`
section contains runs sorted by ID exactly once, collected after evidence validation
and before platform projection.

Each run contains:

- `id`, owning `model_id`/`recipe_id`, `evidence_source`, and associated `entry_ids`;
- `workload: {key, harness, identity_source, recorded_profile, issues}`;
- `tested`: recorded platform, engine, hardware-profile path/revision, accelerator
  key, model revision, Forge recipe revision and private-image qualification;
- `completeness`, `eligibility: {eligible, reasons}`, and sorted `points`;
- `sources`: build-aware run/result/tested-revision links plus artifacts with their
  type, URI/path and checksum. Local artifact paths are resolved within the run
  directory using the catalog's confined path helper;
- `evidence_ref: {entry_id, run_id}`, an explicit reference to existing
  `entries[].evidence[]`, avoiding another copy of raw bodies.

Entry-relative attribution is never promoted to a canonical run-level badge.
The shared `evidence-attribution.js` renderer accepts no selected entry for the
standalone inspector, preserving recorded platform/engine, source and contributor/
private-image qualification without borrowing a current entry's applicability.

A point has `id` (`<run_id>:concurrency:<integer>`),
`load: {kind: "concurrency", concurrency}`, supported `metrics`, `issues`, and
`source: {run_id, result_path, pointer}`. Sweep source pointers retain original
array indexes even when points are sorted. A metrics-only summary becomes a point
only with an explicit valid `reference_concurrency` and no unsupported load mode;
otherwise it remains inspectable with `missing-load`. Sweep records never use the
top-level summary as an additional point.

Metric descriptors contain `id`, `label`, `unit`, `statistic`. Output and total
throughput are separate, ITL and TPOT are separate, percentiles and average never
substitute for each other. `itl_ms` remains “average (legacy)”. Fractions are
displayed as fractions, without percentage conversion. Zero stays zero, null/
absent is “Not recorded”, nonnumeric/nonfinite supported values are excluded with
`invalid-metric`. Unknown fields remain in original source inspection.

## Shared JavaScript API

`site/comparison.js` is pure, available as browser `Comparison` and Node CommonJS:

| Function | Return |
| --- | --- |
| `getComparisonRuns(catalog)` | Canonical v1 runs |
| `resolveRunIds(runs, ids)` | `{runs, unknownIds}`, deduplicated in selection order |
| `groupRuns(runs)` | `{groups: [{id, key, harness, unverified, runs}], ineligible}`; manual-profile groups use a separate namespace |
| `evaluateSelection(runs)` | `{eligible, reasons, commonLoads, unmatchedLoads}` |
| `evaluateSweepSelection(runs)` | `{eligible, reasons, warnings, commonLoads, unmatchedLoads}`; common loads are informational, not a graph gate |
| `evaluateParetoSelection(runs)` | Same evaluation shape; requires approved identity and valid loads, without requiring shared concurrency; manual-profile equivalence is not admitted |
| `selectLoad(runs, load)` | `{rows: [{run, point}], excluded, sources}` |
| `sweepSeries(runs, metricId)` | `{series: [{run, points}], excluded, warnings}` with exact measured x/y, missing reasons and metric source pointers |
| `metricDefinition(id, definitions)` | Catalog metric descriptor or null |
| `metricValue(point, id)` | `{value, reason, pointer}` to the exact metric |

`selectLoad` refuses incompatible/duplicate selections, unknown load shapes and
noncommon loads. No nearest-neighbor pairing, rounding, interpolation, aggregation,
or per-run reference fallback is performed. A selected pair with no shared load
receives `no-common-load` only from the strict matched-load API. The graph API
preserves both disjoint sweeps.

## UI state and downstream boundary

`comparison-selection.js` stores `{version: 1, run_ids, disabled_run_ids, load, active_point_id}` in
session storage (current browser tab and site origin). Both pages use it. A storage
failure is visible. Unknown/stale selected IDs remain visible and must be removed
before comparing. Reset clears selection and the workload filter.

The workload selector changes candidate visibility only; hidden selections are
disclosed and retained. Cross-key selections stay visible with reasons. No implicit
selection is made from the visible population. The old `load` state field is retained
for compatibility but ignored by graphs.

Selected runs appear as compact cards in an adaptive-column grid at the top,
with accessible on/off switches and
right-edge × removal buttons. Off runs stay selected but are excluded from graph
eligibility and rendering; their off state survives reloads. Removing or explicitly
re-adding a run clears its off state. Older session state defaults all runs to on.
Long recipe/run IDs are visually ellipsized, with full text retained in accessible
content and titles. The grid uses one column on narrow screens and adds columns
as width permits.

Available runs is an initially collapsed section with its workload
filter and pagination: 10 runs per page by default, selectable 10/25/50, previous/
next controls and a page/range count. Filtering or changing page size resets to
page one; selection never changes when paging or collapsing. Collapse state,
page and per-harness metric choices persist across in-page rerenders. Session
storage continues to preserve selected IDs across page navigation/reloads.

`ComparisonUI.renderGraphs(container, selectedRuns, harness)` uses shared `sweepSeries`.
`comparison-graphs.js` renders local SVG graphs without a CDN dependency. Axes are
numeric, consistent run colors identify traces, and measured markers are keyboard
buttons with exact values and source pointers. Click/Enter/Space opens active-point
inspection. Dashed lines are visual guides between observations within the same
run, not synthesized values; missing metrics break the line. No interpolation,
extrapolation, nearest-load pairing or equal-load superiority is inferred.
Every omitted metric point is disclosed beneath its graph. Unknown metric fields
and full provenance remain in expandable inspectors; there is no numeric table.

Sweep visualization is distinct from the Pareto panel: Pareto uses approved-key
eligibility and the union of observed points, while exploratory sweeps may admit
qualified manual profiles. `selectLoad` retains its strict matched-load contract.

### Candidate browsing

Available runs has four additional facets: owning model, recorded accelerator
hardware key, exact tested stack/version, and model-qualified recipe. Options come
from the canonical run inventory, including unknown facts and graph-ineligible
runs, rather than current recipe targets or a fixed GPU list. Hardware profiles
and their recorded revisions remain visible even when accelerator keys match.
Missing facts are explicit options; no recipe-name or current-configuration
inference supplies them. Stack/version pairs and model/recipe pairs retain
distinct identities even when their component labels collide.

All facets intersect strictly with the existing workload/harness filter. Changes
reset pagination to page one without changing selected IDs, on/off states,
eligibility or graph populations. Selected cards disclose hidden selections;
their existing switches and removal controls remain available. Clear run filters
restores all candidates without clearing selections. Reset comparison clears
both selection and filters. Facets persist across in-page rerenders only.

`site/comparison-browsing.js` owns pure `fact`, `options` and `matches` helpers;
it consumes canonical run metadata without mutating it or the selection store.
Execution-date filtering and normalization are deferred; dates must not be
inferred from Git, build time or platform introduction.

PR08 owns future orientation policy and consumes these primitives. Orientation
classification and thresholds remain deferred; the Pareto extension is described below.

## Pareto: cross-concurrency, per-GPU measurements

Each harness section offers a recorded ITL p50/p95/p99 selector (default p95).
The Pareto panel plots all observed concurrencies from each selected/on run.
Existing concurrency sweeps keep their independent load axes and metrics.
`site/pareto.js` consumes `evaluateParetoSelection`, never exploratory sweep
eligibility. Missing approved keys and incompatible active runs block the
frontier; disjoint loads are allowed. Candidate visibility does not affect
the selected/on population; unknown active IDs block it as they do sweeps.

The axes minimize recorded ITL in milliseconds and maximize recorded
`output_tok_s / tested.gpu_allocation.total_gpus` in tokens/s/GPU. The derived
descriptor lives in `Pareto.definition`, not the recorded sweep metric list.
Coverage counts show selected-percentile availability among all observed
observations, before GPU-allocation exclusions. Missing, invalid or negative
values and unknown allocations are explicitly excluded; zero remains valid.
No mean, TPOT, other percentile, total token throughput or reference-load fallback
is substituted. Dominance requires no worse values on both axes and a strict
improvement on one; exact ties remain distinct and all optimal ties are frontier.
Comparison uses unrounded numbers and no epsilon.

`Pareto.project(runs, percentile = 'p95')` returns `{points, excluded, coverage, total}`.
Each projected point retains its original run/point, output and latency value/
pointer, allocation provenance, derived throughput, status and exclusion reasons.
It never mutates recorded data. Frontier membership is not a recommendation,
classification, evidence promotion or claim about unmeasured performance.

### Optional tested GPU allocation

A run may declare a recorded integer:

```yaml
gpu_allocation:
  total_gpus: 16
  scope: deployment
  source:
    artifact: allocation.json
    pointer: /deployment/total_gpus
```

This means the **actual total GPUs allocated to the benchmarked deployment**,
including every serving replica and prefill/decode role. It is not node inventory,
an accelerator-key count, parallelism shorthand, or today's recipe allocation.
The source must be an existing local JSON run artifact with a SHA-256 checksum in
`artifacts`. Validation confines the path to the run directory, verifies its
checksum, resolves the RFC 6901 pointer, and requires the pointed integer to equal
the declared positive total. Review must establish that the source's integer has
deployment-wide allocation semantics and belongs to this execution; checksum
equality alone is not execution attestation.

The generated `tested.gpu_allocation` is null when undeclared, otherwise
`{total_gpus, scope, qualification, source: {path, url?, pointer, checksum},
record: {path, url?, pointer: "/gpu_allocation"}}`. This additive field does not
change sweep eligibility. Recorded-integer backfills require cited recorded allocation proof; descriptive
topology strings are not parsed and no automatic topology derivation ships.

**Trust boundary:** this is a contributor/maintainer declaration with cited
recorded evidence, not independently verified deployment allocation. Automated
replay cannot tell whether an arbitrary scalar describes host inventory rather
than the benchmarked deployment; the explicit `deployment` declaration and source
semantics require human evidence review. The generated `qualification` and the
panel/inspector state this limitation for every allocation, including Forge runs.
No independent-verification badge or proven-configuration claim is added.
Duplicate source artifact declarations, duplicate JSON keys, nonfinite JSON,
noninteger source values, malformed pointers and escaping paths fail validation.

#### Configuration-derived historical counts

The separate `source.kind: tested-configuration` variant describes the deployment
GPU resources in immutable tested configuration, **not runtime-observed or
independently verified allocation**. Ten historical Forge runs use this variant;
the four manual AIPerf runs use the one-time recipe association below. This does not repair workload identity
or relax comparison eligibility.

The source records the original `tested_revision`, exact tested `platform`, and
`recipe`, `platform_override`, and `manifest` references, each with an `artifact`
path and original repository `git_path`. These are byte-faithful public YAML
snapshots listed with SHA-256 checksums in the run's artifacts, not fabricated
raw allocation exports. The historical recipe and selected override establish
recipe/platform/path binding. Private-image configurations are unsupported.

Replay verifies checksums, confined paths, duplicate-free YAML, recipe identity,
tested SHA/platform equality, and the conventional tested manifest path. If the
Git commit is available, every snapshot must exactly match `SHA:path`; a missing
path or mismatching body is an error, never a fallback. Shallow clones can replay
the committed snapshots without that history: historical provenance is then a
**maintainer-reviewed declaration**, not a cryptographic proof of Git membership.
Changing both a snapshot and its checksum cannot be independently detected in
that mode; review owns the historical source binding.

The adapter supports only the observed single-container Deployment, single-role
LLMInferenceService and LeaderWorkerSet shapes. It uses explicit replica counts,
matching positive GPU requests/limits, and for LWS the group size plus separate
leader/worker resources. It computes `replicas × GPUs`, or
`replicas × (leader GPUs + (size − 1) × worker GPUs)`, and rejects a declared
total that differs. Additional containers, allocation mechanisms and LLMI
prefill/worker roles are unsupported, rather than guessed. Parallelism labels
and hardware-profile counts never supply the denominator.

Kimi also cites the byte-faithful historical `config/lws-patch.yaml` through
`composite_semantics.support`, declares the resource, `gpus_per_unit: 1`, and
`qualification: maintainer-reviewed GPU/NIC pairing`. Replay checks the overlay's
resource quantities against both templates. **One GPU per composite unit remains
reviewed supporting semantics**: neither the resource name nor parsing prose
proves the pairing.

The catalog exposes `kind: configuration-derived`, a manifest `source` without
a fictitious total pointer, `supporting_sources`, `derivation` with exact operand
pointers/values and arithmetic, and the unchanged declaration `record`.
Each source retains checksum, original Git path/SHA and immutable Git link.
Pareto visibly qualifies configuration-derived counts and its point inspector
shows the arithmetic, snapshot/original source links and composite qualification.

#### One-time historical manual-run association

`source.kind: reviewed-recipe` is a **one-time maintainer-approved backfill**, not
a fallback for future runs. Validation permits only these four historical IDs:

| Run | Accepted GPUs |
|---|---:|
| `agentx-20261125-glm53-tp8-mtp3-aiperf` | 8 |
| `agentx-20261128-glm53-dp2-tp4-dcp4-mtp3-aiperf` | 8 |
| `agentx-20261127-glm53-p1d1-pcp4-dcp4-dep8-mtp-aiperf` | 16 |
| `agentx-20261128-glm53-p2d1-pcp4-dcp4-dep8-mtp-aiperf` | 24 |

The source declares `association: maintainer-accepted` and repository-relative
`recipe` and `manifest` paths with SHA-256 checksums. The owning recipe must
reference the run and pin that manifest. Replay counts the existing bundles'
NVIDIA GPU requests/limits across Deployment replicas and shared-template LWS
members, including both prefill and decode groups. CPU-only sidecars, tokenizer
and routing deployments contribute zero GPUs. `/documents/N/...` operand paths
identify the zero-based YAML document and exact field.

The catalog/inspector labels this `recipe-derived`: accepted recipe-to-run mapping,
not runtime observation or a historical tested snapshot. No tested recipe SHA is
invented, and original development-image attribution and missing workload-key
restrictions remain intact. Checksummed sources pin this reviewed association;
changes require explicit review rather than silently altering the denominator.

Future CI and contributor runs must record deployment totals through the normal
recorded-evidence contract. The four-ID exception does not accept new run IDs.
This backfill does not implement or assert producer-side allocation capture.

### Graph-only inspection

SVG markers use shape and text as well as color: outlined diamonds
for frontier and circles for dominated observations. Every point, including exact
ties, has its own keyboard marker and separate pointer/keyboard inspection
button. Inspection retains raw output throughput, total GPUs, derived throughput,
selected ITL statistic, exact source pointers/checksum, and the existing run
provenance inspector and exact concurrency. Each run has one dashed path ordered
by increasing numeric concurrency, never latency order or smoothing. Missing
numeric pairs break paths. Lines guide measured progression, not dominance order
or measured intervening performance. The frontier is explicitly cross-concurrency
among selected evidence, not a matched-load recommendation. Run colors match the
existing sweeps; deterministic per-run dash patterns and matching legend swatches
distinguish runs that share a palette color. The active marker has a bounded
run/concurrency annotation without moving its coordinates. Its exact-value
inspection appears immediately below the chart, before the individual tie/point
controls. No numeric table is introduced, following the user's
graph-only acceptance decision superseding #162's original table checkbox.

## Verification

Run the Python and Node-backed contract tests plus browser regressions:

```sh
python -m pytest tests/test_comparison.py tests/test_comparison_ui.py -q
python -m pytest tests/e2e/test_comparison_page.py tests/e2e/test_forge_benchmark_ui.py -q
python tools/build-site.py
```

Repository staged validation and manifest drift gates also apply. Site builds
produce local artifacts only.
