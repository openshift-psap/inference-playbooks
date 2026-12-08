# Historical tested GPU allocation audit

Tracking: [#200](https://github.com/openshift-psap/inference-playbooks/issues/200).
Inventory baseline: `7d5678ab89c3c60014566b8fdd0396fbfdb573c3`, audited
2026-12-07. This is an evidence inventory **for maintainer review**, not a completed
backfill or independent allocation verification.

**Outcome: 14 unresolved runs; zero allocation declarations added.** Ten Forge
runs share five executions; four runs are manual AgentX/AIPerf imports. Each
canonical `run_id` appears below once. Unknown allocation must remain excluded
from per-GPU Pareto plots. Resolving allocation alone will not establish approved
workload identity, shared concurrency, or selected ITL-percentile availability.

## Evidence boundary

The denominator is the actual whole tested deployment: every serving replica and
every prefill/decode role. Neither available hardware, requested Forge scheduling
capacity, a recipe name, nor a current recipe establishes that denominator.
Historical manifests below establish **configured candidates**, not by themselves
the complete resources present during a benchmark. Checksums establish byte
identity, not deployment-total semantics.

The committed Forge records contain `kpis.json` and, for four executions,
remote workload-profile references. No local execution/deployment provenance
bundle is retained in these ten run directories. The KPI documents have
`schema_version` and `tests`; GPU labels identify a type, not an allocation.
Harness invocation snapshots identify load-generator jobs, not serving replicas.
All local artifact checksums were checked against the run declarations.

The cited tested Git revisions were inspected, including the initially absent
Gemma revision fetched by its exact SHA. No current-recipe topology is used here.
The source paths and SHA-256 hashes below refer to original Git blob bytes.
The manifests remain available in Git history; they are not copied into result
directories or recast as new scalar allocation evidence.

Five recorded Forge report comments were inspected. The older three link public
CI artifact trees: recursive GCS object listings returned 47 objects each without
pagination, including a **Forge submission** manifest but no serving deployment
bundle. Submission manifests must not be confused with the model deployment.
The newer reports expose execution configuration and MLflow links; their
`hardware.gpuCount` is scheduling configuration, not verified deployment allocation.
Requests to each recorded MLflow artifact-list endpoint failed certificate
validation (`CERTIFICATE_VERIFY_FAILED`, self-signed certificate in chain).
Thus remote deployment artifacts are **not proven absent**: retrieval remains
blocked pending trusted access. No TLS verification bypass was used.

## Complete run inventory

The source-group sections define the exact recipe directory and source evidence.
For Forge rows, the record path is `<recipe>/results/<run_id>/run.yaml`.
Manual directory names differ from their canonical IDs and are specified below.
Every row has outcome **unresolved; semantic review pending**.

| Canonical run ID | Source group | Specific unresolved requirement |
| --- | --- | --- |
| `forge-ccd5da6688354217b516728a799cd12b-aiperf` | F1 | Execution-linked complete deployment topology; approved YAML/arithmetic representation |
| `forge-ccd5da6688354217b516728a799cd12b-guidellm` | F1 | Same execution evidence requirement as its AIPerf companion |
| `forge-dbd3e8a1b75a4af28bdc89cfec5e054f-aiperf` | F2 | Execution-linked complete deployment topology; approved YAML/arithmetic representation |
| `forge-dbd3e8a1b75a4af28bdc89cfec5e054f-guidellm` | F2 | Same execution evidence requirement as its AIPerf companion |
| `forge-ec1618e0f96e4719a2af4e9b23341ebe-aiperf` | F3 | Execution-linked complete deployment topology; approved YAML/arithmetic representation |
| `forge-ec1618e0f96e4719a2af4e9b23341ebe-guidellm` | F3 | Same execution evidence requirement as its AIPerf companion |
| `forge-abde9cfe45c04aa2a4509e1960cd1b84-aiperf` | F4 | Execution-linked controller-resolved topology, including all roles; approved YAML/arithmetic representation |
| `forge-abde9cfe45c04aa2a4509e1960cd1b84-guidellm` | F4 | Same execution evidence requirement as its AIPerf companion |
| `forge-4537ff42bbeb4b0d986e3fc225f20fbf-aiperf` | F5 | Execution-linked leader/worker topology and composite-resource-to-GPU mapping |
| `forge-4537ff42bbeb4b0d986e3fc225f20fbf-guidellm` | F5 | Same execution evidence requirement as its AIPerf companion |
| `agentx-20261125-glm53-tp8-mtp3-aiperf` | M1 | Review original topology description as complete tested allocation; supported source representation |
| `agentx-20261128-glm53-dp2-tp4-dcp4-mtp3-aiperf` | M2 | Confirm distinct GPU allocation for both instances, complete deployment boundary, and supported source representation |
| `agentx-20261127-glm53-p1d1-pcp4-dcp4-dep8-mtp-aiperf` | M3 | Confirm physical GPUs per prefill/decode group and complete role counts; parallelism labels alone are insufficient |
| `agentx-20261128-glm53-p2d1-pcp4-dcp4-dep8-mtp-aiperf` | M4 | Confirm physical GPUs per both prefill replicas and decode group; parallelism labels alone are insufficient |

## Forge source groups

All paths below are repository-relative. A JSON-style pointer in a YAML manifest
is a review location, **not** a claim that the current allocation adapter accepts
YAML. `nvidia.com~1gpu` uses RFC 6901 escaping.

### F1 — Gemma

- Recipe: `models/gemma-4/recipes/b200-x8-nvfp4-single-gpu-8k1k`
- Tested revision: `bff852e5bc1dbd5b81ec0840a16295cf4b7a95cd`
- Source under that recipe: `manifests/vllm-v0.31.0/deployment.yaml`
- SHA-256: `ab13ee010e882b569c316fa8ff8e5c5ff7de269251e2e1833430d45522028b0e`
- Candidate configuration: `/spec/replicas` = 1 and
  `/spec/template/spec/containers/0/resources/limits/nvidia.com~1gpu` = `"1"`;
  matching requests. Configured total would be 1, **not** the profile's eight.
- Both local `kpis.json` files have SHA-256
  `4349580f152650e78e4f16114a175368aba74764862d971c09deafc4fb25d238`.
- [Recorded report](https://github.com/openshift-psap/inference-playbooks/pull/92#issuecomment-6546217429).
  Recover execution-linked serving evidence from its MLflow run; the public CI
  submission tree does not supply that evidence.

### F2 — GLM-5.2

- Recipe: `models/glm-5.2/recipes/h200-x8-tp8-mtp-agentic-131k`
- Tested revision: `5dd89405f1a5603c9bf4804d30fc5062eb79870e`
- Source: `manifests/vllm-v0.24.0/deployment.yaml`
- SHA-256: `9710986b1cab5dbeb089dadb1fa3836118ae028ae7f9ee66b4e7efa4c72acc05`
- Candidate: `/spec/replicas` = 1 and
  `/spec/template/spec/containers/0/resources/limits/nvidia.com~1gpu` = `"8"`;
  matching requests. Configured total would be 8.
- Both KPI SHA-256: `0b12890d63b0c8ee81f8189e6dbd0112f656ec750d0072c481b8e645a68ed8b9`.
- [Recorded report](https://github.com/openshift-psap/inference-playbooks/pull/10#issuecomment-6280569540).
  The tested tree also contains other legacy GLM manifests; those are not evidence
  that extra replicas participated in this execution. Recover the selected
  execution bundle rather than summing unrelated files.

### F3 — GLM-5.3

- Recipe: `models/glm-5.3/recipes/h200-x8-dep8-mtp3-hisparse-agentx-128k`
- Tested revision: `d91ceb69f24b91ce217412444b5d4701a776cea4`
- Source: `manifests/vllm-v0.31.0/deployment.yaml`
- SHA-256: `3d7ea4f908295c20e1ccfebba0fa71dec8913dbc04cabe9b7e3fa0fcd2135c89`
- Candidate: `/spec/replicas` = 1 and
  `/spec/template/spec/containers/0/resources/limits/nvidia.com~1gpu` = `"8"`;
  matching requests. Configured total would be 8.
- Both KPI SHA-256: `a1a7c4ee7c6b0c4957efd8be3e71b2fe2176dd964aab63c0af3e087d3faf4243`.
- [Recorded report](https://github.com/openshift-psap/inference-playbooks/pull/40#issuecomment-6672857803).
  Its requested scheduling GPU count does not resolve the evidence gap.

### F4 — GLM-5.3-Flash

- Recipe: `models/glm-5.3-flash/recipes/h200-x8-tp8-mtp3-8k1k`
- Tested revision: `f9b12c731a8171b246fea96ec9c3ba8a804fcf11`
- Source: `manifests/rhoai-3.6/llminferenceservice.yaml`
- SHA-256: `5337e53e2f0cd65d12376ff4617e3ac5d1778ffc90adc2ab4b3f709c5cd00e3b`
- Candidate: `/spec/replicas` = 1 and
  `/spec/template/containers/0/resources/limits/nvidia.com~1gpu` = `"8"`;
  matching requests. Configured serving-template total would be 8.
- Both KPI SHA-256: `796b5eb96f17f18c635f8346545d9d02d701d23a31fe5493de0f52d4f7bde92c`.
- [Recorded report](https://github.com/openshift-psap/inference-playbooks/pull/152#issuecomment-7395335660).
  Controller-resolved resources must be covered, not just this template.
  Preserve existing runtime attribution and any privacy qualifications when
  recovering evidence; do not copy unrestricted controller diagnostics.

### F5 — Kimi

- Recipe: `models/kimi-k3/recipes/h200-x8-pp2-tp8-8k1k`
- Tested revision: `69c51de1c7a66fbdfcff2a0256add4ae68e61e5a`
- Source: `manifests/vllm-v0.29.0/leaderworkerset.yaml`
- SHA-256: `1eefafd5045791df089824a5d08b8fac3070f40375a37a7ffded90403ea536a8`
- `/spec/replicas` = 1; `/spec/leaderWorkerTemplate/size` = 2.
  Under `/spec/leaderWorkerTemplate`, both
  `leaderTemplate/spec/containers/0/resources/limits/composite.dra.io~1gpu-nic-pair`
  and `workerTemplate/spec/containers/0/resources/limits/composite.dra.io~1gpu-nic-pair`
  equal `"8"` with matching requests.
- Candidate arithmetic is one group × (8 leader + (2 − 1) × 8 worker)
  = 16 **composite resource units**. Calling these 16 GPUs additionally requires
  execution-specific confirmation that each unit maps to one distinct GPU.
  Neither the resource name nor the eight-GPU hardware profile proves that.
- Both KPI SHA-256: `14f4e38fb82024a7a8cb24683c572759d4b045a331ab1fc0a8afd64c9a5be60f`.
- [Recorded report](https://github.com/openshift-psap/inference-playbooks/pull/19#issuecomment-6492689346).

## Manual source groups

These records explicitly lack a tested recipe revision. The original
`run.yaml#/environment/deployment_configuration` is the candidate topology
source; `/environment/source_run_label` provides additional descriptive context.
The record hashes below pin those descriptions without inventing an allocation
artifact. All 14 native exports across these four runs were inspected, including
`/metadata`, `/run_info`, and `/input_config/gpu_telemetry/enabled` (false in every
export). They contain benchmark measurements and client configuration, not a
recorded whole-deployment GPU scalar. Their original paths and checksums remain
in each record's `/artifacts`; no new copy of those measurements is needed.

### M1 — TP8

- Record: `models/glm-5.3/recipes/gb200-x8-tp8-mtp3-agentx-1m/results/agentx-20261125-tp8-mtp3-aiperf/run.yaml`
- SHA-256: `1133ee26ea0763598c107ed7ee42e4df5474246056272aceb8cc17968d1a7e33`
- Description explicitly says “Multi-node aggregated TP8, two four-GPU GB200
  nodes”. Candidate 2 × 4 = 8 requires review that this describes the complete
  allocated deployment, not merely its hosts, and an agreed representation for
  the original descriptive source. It is not an existing JSON integer.
- Native exports: `raw/aiperf-c{1,4,8,12}.json`.

### M2 — Two TP4 instances

- Record: `models/glm-5.3/recipes/gb200-x8-dp2-tp4-dcp4-mtp3-agentx-1m/results/agentx-20261128-dp2-tp4-dcp4-mtp3-aiperf/run.yaml`
- SHA-256: `16d54ad18ca73e5237e6e47b7d1943e9afc7793a626704ceee90f7705a443556`
- Description says “Two independent TP4/DCP4 model instances (DP2 total)”.
  Candidate 2 × 4 = 8 needs confirmation of distinct physical GPU allocations
  and the complete deployment boundary. DCP4 is not an additional multiplier.
- Native exports: `raw/aiperf-c{16,24,32}.json`.

### M3 — P1D1

- Record: `models/glm-5.3/recipes/gb200-x16-p1d1-pcp4-dcp4-dp2-ep8-dep8-mtp1-mtp3-agentx-1m/results/agentx-20261127-p1d1-pcp4-dcp4-dep8-mtp-aiperf/run.yaml`
- SHA-256: `74c58921831202bad9bc7cf0561be3798b957db9a86b546bc704038531357486`
- Description identifies P1D1, prefill PCP4/DCP4 with DP2/EP8, and decode DEP8.
  Missing proof: physical GPUs per group and whether these are all allocated
  roles/replicas. A candidate 8 + 8 = 16 is conditional on that missing mapping,
  not established by multiplying every parallelism label.
- Native exports: `raw/aiperf-c{64,80,96}.json`.

### M4 — P2D1

- Record: `models/glm-5.3/recipes/gb200-x24-p2d1-pcp4-dcp4-dp2-ep8-dep8-mtp1-mtp3-agentx-1m/results/agentx-20261128-p2d1-pcp4-dcp4-dep8-mtp-aiperf/run.yaml`
- SHA-256: `ef8c71f26ae9708b48ab6cf5e22902c5ae31d3fb49957691eeee3f57b3933119`
- Description explicitly identifies two prefill replicas and one decode group.
  Missing proof: physical GPUs per role and complete deployment boundary.
  Candidate 2 × 8 + 1 × 8 = 24 is conditional on confirmation of eight distinct
  GPUs per group; the committed description does not itself record that mapping.
- Native exports: `raw/aiperf-c{112,128,144,160}.json`.

## Review and dependency handoff

The separate Pareto allocation contract currently requires a checksummed local
JSON artifact whose pointer resolves to the declared positive integer. The
separate recipe-level `deployment.gpu_allocation.total_gpus` describes configured
deployment size; it must not supply historical tested allocation implicitly.
Neither dependency is imported by this documentation-only audit.

Before populating any run from the candidates above, agree on a provenance
representation with the allocation-contract owner:

1. Retain the original public-safe source and checksum, linked to this execution.
2. If topology arithmetic is supported, cite every operand's original location,
   resource-to-GPU mapping, replica/role multiplicity, and deployment boundary.
   Account for leader versus worker counts and overlapping parallelism axes.
3. Keep any derivation visibly distinct from a recorded scalar; do not synthesize
   a JSON integer and present it as contemporaneous recorded allocation.
4. Obtain maintainer semantic review of complete deployment totals. Recover
   trusted MLflow access for Forge and request original topology/allocation
   evidence or clarification from manual contributors where needed.
5. Validate checksums, source confinement, provenance replay, generated catalog,
   and dashboard exclusions/admission against the agreed dependency. Retain raw
   metrics, tested revisions, image qualifications and maturity.

Pending: all 14 semantic outcomes require maintainer review; source recovery and
contract approval remain open. This audit does not close #200.

## Audit verification

- Inventory assertion: exactly 14 canonical runs, each listed once.
- Recomputed every local artifact checksum; matched all five historical manifest
  hashes and four manual record hashes cited above.
- `tools/validate.py --current --require-converted-raw` passed, including existing
  evidence replay. `tools/build-site.py` passed source validation, complete manifest
  drift checking and catalog/site generation. Four existing legacy image-metadata
  warnings remain.
- No run, result, recipe, raw artifact, schema, tool or dashboard source is changed.
  Allocation-adapter and dashboard admission checks await an actual backfill and
  its agreed dependency; these baseline checks do not establish GPU semantics.
