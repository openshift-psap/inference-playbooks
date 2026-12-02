# Manually collected AIPerf evidence

Use `tools/import_local_aiperf.py` for reviewed native exports collected outside
Forge or the contributor runner. This path records `evidence_source: local-aiperf`.
It neither deploys anything nor promotes maturity. Replay proves consistency
with supplied artifacts, **not** execution authenticity, workload approval, or
applicability to a newer serving image. Keep historical platform/runtime metadata.

## Supported input

The first contract supports native export `schema_version: "1.4"` (as produced
by AIPerf 1.0.9 in PR #130): one named model and exactly one concurrency profiling
phase per export. Supply one export per concurrency, all with the same AIPerf
version and effective input configuration. Only phase concurrency and the output
artifact directory may differ. Other versions/layouts require an explicit parser
extension; don't rewrite the source version to make them pass.

Sanitize endpoints, private paths, prompts, credentials, and sensitive diagnostics
before staging files. Retain the native measurements and workload configuration.
This command is not an automatic privacy scrubber. Private pre-release image
exports must use the supported sanitized Forge/contributor workflow instead.

## Intake

Stage the sanitized exports below a recipe's `results/<run>/raw/`, then create
`results/<run>/run.yaml`. For example (replace illustrative identifiers):

```yaml
schema_version: 2
evidence_source: local-aiperf
run_id: manual-agentx-20261125
recipe_id: example-recipe
deployment_scope: multi-node
hardware_profile: hardware-profiles/example.yaml
hardware_profile_revision: 1
platform:
  stack: vllm
  version: <actual-tested-version>
harness: aiperf
result: result.json
command: <actual command with private endpoint/path redacted>
environment:
  qualification: Contributor-controlled historical run; not independent validation.
  # Record actual model revision, image reference/digest, drivers, CUDA and other
  # known runtime details here. Explicitly document missing provenance; never
  # substitute the recipe's current release image or invent a digest/revision.
local_aiperf:
  normalizer_version: 1
  # Optional: planned coverage from the original benchmark plan, not a list
  # invented from whichever exports happened to survive.
  # expected_concurrencies: [1, 4, 8, 12]
workload:
  profile: aiperf-agentx-1m
artifacts:
- type: raw-output
  path: raw/aiperf-c1.json
- type: raw-output
  path: raw/aiperf-c4.json
```

Run from the repository root:

```sh
python3 tools/import_local_aiperf.py models/<model>/recipes/<recipe>/results/<run>/run.yaml
# After reviewing raw files, provenance, the effective workload, and preview:
python3 tools/import_local_aiperf.py models/<model>/recipes/<recipe>/results/<run>/run.yaml --apply --reviewed
python3 tools/validate.py --current
```

Dry run writes nothing. Apply adds checksums/sizes where absent, snapshots the
effective workload from exports, writes `result.json`, and links the run from
`recipe.yaml`. Existing checksums are verified, not repaired. Existing conflicting
results are never overwritten. Repeating the same import leaves bytes unchanged.
The command does not commit, push, or open a PR.

## Normalization and replay rules

- Latencies: avg/p50/p90/p95/p99 for TTFT, ITL, TPOT (when present), and request
  latency; milliseconds, seconds, and microseconds convert explicitly to ms.
- Scalars: output/total token throughput, request throughput/count and benchmark
  duration. Units are checked; counts must be integral. Non-finite, negative, or
  malformed measurements fail. Missing measurements remain absent/null.
- Unmapped metrics/statistics remain in checksummed native exports; they are not
  substituted with estimates. Warmup metrics are not included in profiling data.
- Sweep points sort by concurrency. Summary metrics always use the highest
  recorded concurrency, not the best throughput selected after the fact.
- Unknown planned coverage remains `partial`. An exact match to explicitly
  recorded expected concurrencies is `full-sweep`, meaning **coverage only**.
  This is not a validation badge or a claim that error-free/approved workloads
  ran. Error summaries and duration-coverage metadata remain available in raw
  files for review. Cancelled or explicitly invalid submissions are rejected.
- Effective `input_config` and AIPerf version are preserved in `workload` and
  compared across points. A recorded context cap conflicts with an
  `unlimited-context` profile label and must be labelled accurately.
- Ordinary `tools/validate.py`, pre-commit, and CI verify local artifact checksums
  and regenerate workload/result data, failing on any mismatch. No network/GPU
  is required. Altering both artifacts and metadata can still forge evidence:
  review and contributor attribution remain essential.

## Dashboard presentation

Manual runs display a contributor-controlled qualification, the recorded workload
profile, tested platform/engine/image and each dataset's context cap above their
charts. Missing caps are shown as not recorded, not assumed unlimited. Source
prose is inert text. A full-sweep label describes declared concurrency coverage
only and does not grant a validation badge.

The Agentic filter recognizes the native snapshot's `scenario: agentx`, including
custom capped profile names. Evidence still requires an exact recorded
stack/version match to the selected entry under workload filtering. Historical
development-image runs attached to a release-image recipe remain visible under
All workloads with their original attribution and an equivalence caveat; they
are not relabelled as release-platform measurements. Charts use the recorded
concurrencies, not a fixed list.

## Migrating historical local-aiperf records

There are no local-aiperf runs on main when this contract is introduced. Open
contributions such as #130 must add `local_aiperf.normalizer_version`, provide an
environment qualification, and regenerate their results using this path.
Preserve the previous result outside the staged run for comparison before apply;
do not edit numbers to force a match. Move handwritten workload annotations into
environment/provenance notes and retain only `workload.profile` as input; the tool
derives effective configuration, version, and concurrency list. Correct inaccurate
profile labels rather than changing raw configuration.

An old `model_identity` may contain claims such as quantization/checkpoint name.
This normalizer records only the served model from the export. Keep other known
identity facts in environment metadata; it never infers them from the current
recipe. Normalization does not establish that the current recipe was the
deployment measured by those historical exports.
