# V4 catalog and publication contract (JSON version 2)

Reviewed recipes with `authorship` use the
[per-platform benchmark validation policy](recipe-maturity.md), including
independent contribution-origin labels. Its additive `maturity_labels`,
`declared_maturity`, and `authorship` fields supersede legacy maturity/badge
rules below for those entries. Unknown engines do not prevent Forge validation.

Build with `tools/build-site.py`. The catalog at `.build/site/catalog.json` is
generated, ignored, and never committed. The site and catalog are one artifact
with `build-provenance.json` containing the source SHA, dirty-preview flag, and
SHA-256 of each bundled file. No timestamps or random identifiers enter JSON.

## Selection

Each entry includes `custom_labels`, an array of contributor-declared recipe
characteristics in source order (default `[]`), including blocked platforms.
This additive JSON version 2 field is separate from automatic orientation,
optimization intent and structured features. Older catalogs without it remain
readable. Labels never affect manifests, compatibility signatures or badges.

Cards and configuration details identify their origin as “Contributor labels”
with “Declared characteristics; not verified performance claims”. Recipe source
links provide provenance. A single exact-membership label filter combines with
other filters using AND. Options are deduplicated and sorted over all entries of
the selected model, independent of active filters. Unlabeled models omit this
selector. All clears it; model changes reset it. Label filtering does not alter
model-wide GPU availability. Full-text search, multi-label selection, filter URL
persistence and automatic classification are outside this feature.

The global reuse index is generated as `docs/custom-label-index.yaml` by
`tools/custom_labels.py`, with versioned, sorted label-to-recipe-path mappings.
CI checks freshness; changed recipes' labels are presented in the maintained PR
comment with additions/removals and existing/new status against the comparison
base. These annotations are contributor-controlled review aids, not evidence.
Dashboard-wide index presentation/search is deferred to
[#173](https://github.com/openshift-psap/inference-playbooks/issues/173).

`models` retains model metadata, presentation, source links, and `entry_ids`.
Models without recipes are valid. `entries` expands every actual v4 platform,
including blocked entries and reasons. IDs are JSON-encoded four-tuples:
`[model_id, recipe_id, stack, version]`. Duplicate identities fail. Filter
buckets are derived from actual entries; no cartesian product or fictional
hardware/version options are generated. Multiple matches require a recipe
choice rather than overwriting one view.

Models are displayed as native-radio cards, with exactly one selected
at a time when the catalog is nonempty. The model grid opens above the selected
model's information on desktop. At widths of 600px or less it starts collapsed.
Clicking a model collapses the grid to **Change model**. Arrow keys browse
models without closing the grid; Enter or Space closes it. Choosing a model
resets its filters and selects an actual available entry. Option
filters still narrow actual configurations. Ranking or limiting the
model list by recency or visits is deferred until there is a defined metadata
or analytics policy; no popularity tracking is performed by this UI.

Option controls filter the selected model's actual recipe/platform entries.
Matching configurations are shown as readable, single-select recipe boxes,
including a single available configuration. Labels use workload and factual
deployment differences rather than opaque internal IDs. Filters are strict:
an incompatible combination shows a clear empty state instead of silently
relaxing other choices. Detailed configuration and evidence follow the selected
box; technical identity remains available in collapsed details. No ranking,
pagination, performance recommendation, or fabricated rationale is introduced.

Scope (All/Single-node/Multi-node), workload (All/8k/1k/Agentic workload), and
GPU model (All/B300/B200/H200/H100/MI355X) are always-visible radio-button options.
All includes every matching value; it does not select multiple recipe boxes.
Agentic workload groups both the 128K and unlimited AgentX profiles. GPU
matching uses the hardware profile's explicit accelerator model, not a path or
grouping key. Scope uses explicit catalog `entry.scope` (recipe
`deployment.scope`), never GPU counts, parallelism, model names or paths.
GPUs and scopes without any recipe for the selected model remain visible but
disabled, with an associated “No recipe available” explanation. Availability
includes blocked entries and is independent of the selected recipe and all other
filters; All stays enabled even for models without recipes. This describes recipe
existence, not hardware compatibility or deployability. An enabled GPU or scope can still
produce an empty state when combined with other strict filters.

Platform is a separate always-visible family selector: All, vLLM,
RHOAI / RHAII, and llm-d. Version lists the exact platform versions recorded for
the selected model across all platforms or just the selected family. It does
not use the engine release index. A single version appears as text, and no
control appears when there are no versions. With multiple versions, check
one or more to match any of those versions. Clearing the last checkbox removes
the version restriction. Availability is independent of other strict filters.
Changing family resets only the version criterion; other filters
remain strict. Family grouping is presentation only: original stack/version
identities, artifacts, and evidence attribution are unchanged.
Version toggles sort numerically by major/minor/patch, with numbered EA
releases before GA of the same release. Exact source labels remain distinct;
opaque labels use a deterministic fallback. Display ordering is not evidence
of engine compatibility. The read-only setup tab is titled Configuration.

Model-choice cards have consistent bounded widths: 240px above the mobile
breakpoint, 280px at viewport widths of 1440px and above, and the available
responsive grid width at 600px or less. Names and IDs wrap without truncation.
Each grid uses its tallest visible card to size all rows, recalculating when
the model, filters, or viewport change.

The catalog uses the available viewport width, with Workload/GPU model/Scope in
the first desktop filter row and Platform/Version in the second. At widths of
1000px or less these groups stack in the same reading and native keyboard order.
Recipe choices retain wrapping cards with workload, declared GPUs per replica
(for example, `8xGB200 / replica`),
platform/engine, scope and maturity; contributor labels retain their
declared-characteristics qualification.
At 1678×909, Kimi K3's tabs and beginning of active content fit without scrolling;
839×909 half-desktop and 390×844 mobile views wrap without horizontal overflow.
HF organization, recipe maturity, and engine provenance
are presented compactly without hiding validation attribution. Scope and
maturity appear as text badges; declared maturity does not establish applicable
benchmark evidence. Quick start is always visible: sourced steps are shown when
supplied; otherwise a neutral placeholder points to Configuration and identifies
the missing setup and verification walkthrough. Optional `quickstart[].commands`
blocks are copyable inert text, and `quickstart[].expected` describes what to
check. Existing step/detail notes remain supported. The page never executes
commands or infers RWX/RWO or pre-download requirements from deployment scope.
Platform families with no entries for the selected model remain visible but
are disabled and greyed out. Availability does not depend on other filters;
All remains enabled, and explicitly blocked entries stay inspectable.

The catalog navigation links to the static `workloads.html` reference page. It
explains 8k/1k and agentic traffic, context-cap variants, and comparison caveats,
with links to authoritative benchmark definitions. It needs no catalog fetch or
JavaScript and is bundled with the site under the same build provenance.

Each entry retains maturity, scope, workload, optimization intent, deployment
mode, full hardware profile/path/revision, accelerator grouping key, serving
allocation, effective serving overrides, constrained common or leader/worker arguments,
engine resolution, optional notes, and source references. Accelerator grouping
does not erase host/network/profile distinctions. Inventory is per host;
declared GPU allocation is TP × PP × DP per replica, not an inferred cluster
total. A pinned manifest remains authoritative when metadata is incomplete.

Configuration places manifests first in visual and reading order. At viewport
widths of 1200px and above, configuration details appear beside the manifests;
narrower screens stack them below. The summary uses the effective checkpoint,
explicit recipe `quantization` (or Not specified), hardware inventory, platform,
scope, workload, and readable TP/PP/DP settings. Precision is never inferred from
a checkpoint name. Hardware profile/revision, image, declared allocation,
optimization intent, source specs, and artifact-equivalence caveats remain in
the collapsed technical details.

Final generated/pinned/overlaid artifacts contain exact UTF-8 source content,
SHA-256, actual Kubernetes kinds, container settings and storage bindings.
Copy/download preserves that content, including placeholders and line endings.
Standalone commands are suppressed: equivalence to these artifacts has not
been established. Missing or malformed required files fail the build.
Legacy config-note pointers remain explicitly unverified rather than being
treated as final deployment truth. Contributor prose is rendered as text.

## Evidence and badges

Only recipe-referenced `run.yaml` → `result.json` records are evidence. Run,
result, recipe, scope, profile path and accelerator identities must match.
Historical profile revisions remain attributed to their original run; they do
not inherit a badge against a corrected current profile. Raw-output provenance
requires a checksum, verified locally when the output is committed. Original
run/result content and metadata remain attached; all normalized
metrics, units, statistics, zero/null values and unfamiliar fields are retained.
No measurements are parsed from display prose or old catalog rows.

Each entry's evidence item adds an `attribution` object without changing the
recorded run/result or their raw bodies:

- `run_id`, `tested_platform` (exact stack/version or null), `origin`
  (`same-platform`, `other-platform`, `unknown`) and `origin_reason`.
  Top-level run identity takes precedence; complete legacy `environment.platform`
  is used when absent. Conflicting or incomplete identities fail closed.
- `origin_entry_id` points to an existing current entry for the same model/recipe
  and recorded platform, or is null. This is navigation, not historical proof.
- `tested_engine` and `engine_relation` retain same/earlier/later engine
  attribution, or `unknown` when versions cannot be compared.
- `configuration` contains `state` (`proven`, `unproven`, `mismatch`) and `reason`.
  Proof requires the same concrete checkpoint/workload/runtime gates and exact
  snapshot equality used by badges, independently of maturity, engine/image
  identity or which run wins the badge.
- `run_source`, `result_source`, `tested_revision_source`,
  `tested_manifest_source` and `source_note` preserve source distinctions.
  A recorded Forge tested SHA links to that repository revision, never the build
  SHA. Exact historical manifest paths are not established by current paths;
  the manifest link remains null with an explicit limitation. Dirty previews
  retain local run/result paths; recorded tested revision links remain historical.

Recipe cards offer Compare only for runs tested on that exact stack and version.
The Benchmark tab prefers those same direct runs on either stack. When no
direct results match the selected workload, RHOAI may show explicitly labeled
standalone vLLM reference results. A standalone vLLM alternative with no direct
benchmarks omits the contributed badge. Standalone vLLM never displays RHOAI
numbers; its card and panel link to `?model=…&entry=…&tab=benchmark` only when
the same recipe has an available RHOAI entry with direct results and both
manifests resolve to the same engine version. Historical same-stack
versions are a labeled fallback in the unfiltered view. Unknown or conflicting
identities cannot supply results for a platform; the run inventory retains them.

Before each run's numbers/charts, show “Measured on …”. Other-platform runs add
“The selected platform, …, was not benchmarked by this run”, plus a panel-top
notice. These are recorded
measurements, never “derived” or “expected” performance. Configuration caveats,
manual/contributor qualifications, private pre-release status and recorded engine
differences remain visible independently. Multiple runs are assessed separately;
the badge-winning run does not determine another run's applicability.
Workload discovery still requires exact recorded top-level platform identity.
Reference measurements are filtered by recorded workload without granting coverage.
PR #44 owns adapting catalog/UI consumption to its future platform-local
verification contract; this attribution addition does not alter evidence ingestion.

Manual `local-aiperf` evidence is grouped as Agentic from its export-derived
`workload.input_config.scenario: agentx`, with the same exact recorded platform
matching as other evidence under workload filtering. The 1M recipe profile is
also an Agentic selection target. Manual source qualification, actual tested
platform/engine/image and dataset context caps appear above charts. Unknown caps
are not presented as unlimited; historical results never inherit the selected
recipe's runtime attribution. See [manual AIPerf evidence](local-aiperf-evidence.md).

Maturity is independent of engine compatibility. A badge requires validated or
production maturity, a resolved selected engine, and applicable evidence with:

- a tested image digest, engine version and original platform/version;
- an explicit `environment.catalog_compatibility` snapshot matching the selected
  entry's `compatibility_signature` exactly;
- a concrete model revision (`--revision`), committed workload inputs, complete
  hardware/profile/revision identity, role arguments, serving configuration,
  parallelism, final container execution settings and storage bindings.

The signature excludes only image/engine identity so an independently proven
equivalent configuration can retain original evidence attribution across stacks
or engine versions. It does not infer equivalence from `accelerator_key`, an
image tag, maturity alone, or a workload label. Missing proof means no badge.
Same engine produces `Validated`; a strictly newer comparable release produces
`Validated on earlier vLLM — vX.Y.Z`. Opaque/incomparable versions cannot inherit.
The UI always qualifies that the selected platform was not necessarily directly
benchmarked. Existing runs are not backfilled with invented matching snapshots.

At the initial catalog release, six entries had no published benchmark evidence
or badges. Current evidence availability comes from recipe references and the
generated comparison inventory, not that historical count.
The contributor's two original configurations were retained as contributed,
pinned v4 recipes. Original v3 recipes/manifests and the unsupported run/result
remain byte-preserved under each recipe's `raw-manifest/`. They are intake
provenance, not current measurements. Only the operational Docker Hub image
references were fully qualified; runtime configuration remains unchanged.

## Dashboard-wide search

Search mounts only after the full catalog loads and contains at least 10 distinct
model IDs. Below that threshold (or on load failure), it occupies no layout space
and contributes no focus target or accessibility-tree entry. Model-local filters
and repeated recipe/platform projections do not change this gate.

Matching is case-insensitive substring matching across model names/IDs, recipe
IDs and source-authored profile labels/headlines, GPU models, platform stacks and
versions, workload IDs/display labels, and deployment scope. Search uses catalog
metadata, independently of configuration filters. Empty/whitespace queries show
no list; Clear and Escape reset the query and return focus to the input.

Results count models and unique `(model_id, recipe_id)` recipes separately.
Each recipe groups its matching actual platform entries; a platform query only
offers matching entries. Blocked entries remain inspectable and are labelled.
Model-only entries remain discoverable. Results use native links and Tab/Enter,
visible focus, and live result-count updates. Normal selection reuses
`chooseModel`, resets configuration filters and opens Configuration, takes
precedence over featured defaults, pushes a history entry and focuses the selected
recipe/model control. Modified link clicks retain native browser behavior.
Refresh and back/forward use the existing exact-entry URL resolver.

The Workloads reference page has no inert search placeholder; discovery is on
the model catalog. Contributor-label discovery semantics remain owned by #173.

## Local preview

```sh
python3 -m venv .build/venv
.build/venv/bin/python -m pip install -r tools/requirements.txt -r tools/requirements-dev.txt
PLAYWRIGHT_BROWSERS_PATH=.build/ms-playwright .build/venv/bin/python -m playwright install chromium
.build/venv/bin/python tools/build-site.py
PLAYWRIGHT_BROWSERS_PATH=.build/ms-playwright .build/venv/bin/python -m pytest tests -q
.build/venv/bin/python -m http.server 8000 --directory .build/site
```

Kustomize v5.6.0 must be on PATH for overlay recipes. Preview over HTTP, not
`file://`. Dirty local builds are explicitly labeled and do not invent immutable
source permalinks. CI passes `--require-clean --source-sha "$GITHUB_SHA"`.

## Featured initial selection

The featured target is GLM-5.3 (`glm-5.3-dep8-mtp3-hisparse`) on RHOAI 3.6.
To change it, edit `site/settings.yaml` in a normal reviewed source PR, then run
the normal site build:

```yaml
featured:
  model_id: <exact catalog model ID>
  stack: <exact catalog stack>
  version: "<exact catalog version>"
  # recipe_id: <optional exact recipe ID>
```

The file is optional; `{}` or an omitted file preserves the existing first-model,
first-available-recipe default. These are the only supported keys. Fields must be
non-empty strings (quote numeric-looking versions); malformed settings fail the
build. The catalog carries the optional `featured` object without another fetch.
A well-formed missing or blocked target emits a build warning and stays intact
in the payload so the browser can apply the fallback policy.

Only URLs with neither `model` nor `entry` use this default. Unrelated query
parameters do not suppress it. Explicit parameters, including empty values,
entry-only URLs, missing recipes, unknown models and mismatched entries, retain
the existing recovery: unknown model → first catalog model; unmatched entry →
that model's first non-blocked recipe, otherwise its first blocked entry.
For an automatically selected recipe, prefer an available RHOAI sibling over
standalone vLLM within the current filters. Explicit entry choices take priority.

Featured resolution matches exact model, stack, version and, when supplied,
recipe ID. Among matching non-blocked entries, choose the lexicographically
smallest catalog entry ID (JavaScript string/code-unit order of the JSON identity
`[model_id, recipe_id, stack, version]`). A missing exact recipe is not relaxed.
If unavailable, choose the smallest non-blocked entry ID across the catalog.
If none exist, inspect the lexicographically first model with its existing
blocked/model-only state; an empty catalog keeps its empty state. Catalog arrays,
platform recency and label filters do not determine featured resolution.

Boot, refresh and back/forward to a bare URL share this policy. The bare URL is
not rewritten on boot. Ordinary selection/filter navigation retains its current
URL behavior and does not reapply the feature on render. No cookies, storage,
tracking or per-visitor preference are involved. Featuring changes no ordering,
availability, maturity, validation or performance claim.

## CI and deployment

Fork PR jobs have a read-only token, no secrets/OIDC/Pages permissions, and
checkout credentials disabled. They validate sources, check full manifest
drift, build/test, and upload a downloadable preview (14-day retention). There
is no `pull_request_target` or automatic fork deployment.

Main builds reconstruct from the exact event SHA and upload their own Pages
artifact only after tests. A separate main-only deploy job has Pages/OIDC
permissions, uses the protected `github-pages` environment, and refuses stale
main SHAs. PR cancellation is separate from production concurrency. A failed
build does not upload a production artifact or replace the existing site.

Operator setup: enable GitHub Pages deployment from Actions and protect the
`github-pages` environment as appropriate. Roll back by reverting the offending
change through a reviewed PR and rebuilding main, or dispatching the main-only
workflow at the restored main revision. Never promote a PR preview artifact.
No publication is performed by local build/test commands.
# Cross-run comparisons

The standalone [comparison page](../site/compare.html) consumes a versioned unique
run inventory and graph-only concurrency sweeps. See [the comparison contract](comparison-contract.md) for exact
workload identity, qualified manual-profile overlays, selection state, metric provenance and downstream
API ownership. Current recipe configuration and recorded tested configuration
remain distinct.
