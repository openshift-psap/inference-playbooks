# Portable contributor benchmarks

For already-collected native AIPerf exports outside this runner, use the separate
[manual AIPerf intake](local-aiperf-evidence.md) workflow. It retains `local-aiperf`
attribution and does not require a fabricated contributor-runner bundle.

See the [Gemma/GuideLLM execution example](#contributor-benchmark-execution-example)
for commands, configuration details, and troubleshooting.

Contributors prepare a pinned recipe package themselves, run it on their own
cluster, and return **two files**: `evidence.tar.gz` and
`evidence.tar.gz.sha256`. Maintainers review and import the results; they do not
need to prepare a package or run infrastructure for the contributor.

Contributors need **no AWS, S3, MLflow, Prow/Fournos, or internal artifact access**.
This is separate from [manually applying benchmark Jobs](../benchmarks/README.md).
Related: [issue #62](https://github.com/openshift-psap/inference-playbooks/issues/62).

## Contributor: prepare, run, and return evidence

### 1. Prepare your package

Start from a trusted checkout of this repository. Select a recipe and platform
whose requirements match your cluster. The selected recipe and inputs must be
rendered, validated, committed, and clean. Preparation does not deploy anything.
If someone has already supplied a complete package, skip to step 2.

Install the preparation dependencies in a local Python environment:

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -r tools/requirements.txt
python3 tools/validate.py --current
```

The default runner is the published Linux AMD64 image
**`ghcr.io/openshift-psap/inference-playbooks-runner:v0.2.2`**. You do not need to
build or publish an image. Preparation reads the release's immutable digest from
[`benchmarks/runner/release.json`](../benchmarks/runner/release.json), not from a
moving tag. The launcher pulls that digest when you run the package; anonymous
pulls are supported. No registry write credentials are needed.

For Apple Silicon, prepare with `--runner macos-arm64`. That package runs
natively without Docker or Podman. It requires macOS ARM64 and Python 3.12; at
launch it downloads the pinned Forge source and macOS ARM64 OpenShift CLI,
verifies their SHA-256 digests, and installs the hash-locked Python dependencies
in a temporary virtual environment. Preparation packages the native runner files
from the selected Git commit and rejects uncommitted changes to them.

Set `HARNESS_IMAGE` to an audited compatible GuideLLM v0.7.4 or AIPerf 0.12.0 image
by digest. The harness image must be pullable by your cluster. For the GuideLLM
example, this is the Linux AMD64 v0.7.4 image used in
the live smoke test:

```sh
HARNESS_IMAGE=ghcr.io/vllm-project/guidellm@sha256:15372f9f3f407366495470706b7a07f64addcce5d134a49cab64149b44ab1233
PACKAGE_DIR="$HOME/playbooks-runs/gemma-package-001"
python3 tools/prepare_contributor.py \
  models/gemma-4/recipes/h200-x1-tp1-guidellm-8k1k/recipe.yaml \
  --stack vllm --version v0.24.0 --workload guidellm-smoke \
  --harness-image "$HARNESS_IMAGE" \
  --output "$PACKAGE_DIR"
```

`guidellm-smoke` selects Forge's `ci-quick` plumbing check, not performance
validation. For the full 8K/1K sweep, prepare a separate package with
`--workload guidellm-8k1k`. To select native Apple Silicon support, add
`--runner macos-arm64`. The package directory must not already exist.

Keep the **complete directory**: `run.sh`, `monitor.sh`, `monitor.py`,
`request.json`, and `playbooks/`; macOS packages also contain `runner/`. Preserve
the shell scripts' executable bits.
The scripts are trusted checkout code; the returned evidence archive is data only.
The request pins the tested commit, platform, workload, Forge revision, harness
image, runner mode or container image, input checksums, and unique run ID. A
package contains no Git checkout, credentials, model weights, or existing results.
One package is one attempt.

### 2. Check cluster prerequisites

Review `request.json` and the selected manifest under `playbooks/`. Do not edit
the generated package; make any necessary changes in the source checkout instead.

- For the default runner, use Linux AMD64 with Podman or Docker and access to the
  runner image. For `macos-arm64`, use an Apple Silicon Mac with Python 3.12 and
  network access to PyPI, the pinned Forge archive, and the OpenShift mirror.
- Provide a self-contained kubeconfig with embedded credentials/certificates and
  an explicit context. External exec authentication plugins are unsupported.
- Use an existing namespace with enough NVIDIA GPU capacity, required controllers,
  image/model access, and any manifest-referenced Secrets or populated model PVCs.
- Allow the cluster to reach the required image registries and model/tokenizer
  downloads. Operators, permissions, storage, and network setup are prerequisites;
  the runner does not install or repair them.
- For GuideLLM, this pin uses shared emptyDir/sidecar result collection; no default
  results-PVC storage class is needed. AIPerf creates a results PVC and needs
  working default PVC provisioning. Model-storage requirements are separate.
- Have the [cluster permissions listed below](#cluster-permissions). Preflight
  checks are partial; passing them does not guarantee workload or collection access.

**Gemma example below:** the serving manifest needs one H200 GPU and a Secret
named `hf-token` with key `HF_TOKEN`. It uses the `default` service account and
fixed non-root UID **65534**, which must be admissible in the target namespace.
If these requirements cannot be met, correct the source recipe/configuration,
render, validate, and commit the changes, then prepare a fresh package. Keep
`runAsNonRoot: true`; do not rewrite packaged inputs or grant SCC privileges to
make the test run. Include your source branch/commit or PR when returning evidence
so reviewers can obtain the exact tested revision.

The Linux launcher mounts only the selected kubeconfig file read-only, not its
parent directory or sibling credentials. The native Mac runner copies that one
file into a temporary private directory and removes it after execution. Supply a
dedicated, self-contained file with only the credentials you intend to expose;
all contexts inside that file remain readable by the runner. On SELinux hosts,
give the file a container-readable label. The launcher does not relabel it. The
file must be readable by the container user on Linux or your account on macOS.

### 3. Run once

Use the package path from step 1 (or the package you received), your kubeconfig,
context, and namespace. The output directory must **not already exist**.

```sh
"$HOME/playbooks-runs/gemma-package-001/run.sh" \
  /absolute/path/to/kubeconfig EXPLICIT_CONTEXT benchmark-namespace \
  "$HOME/playbooks-runs/gemma-output-001"
```

The default Linux launcher uses Podman when available; set
`CONTAINER_ENGINE=docker` to override. It uses your UID, host networking, and
inherited proxy variables. The native Mac launcher uses no container engine and
passes only proxy variables to the runner process. Neither path mounts your home
directory or forwards AWS credentials. The Forge test phase has a default
six-hour timeout. Preflight, evidence collection, and packaging can take
additional time.

For a GuideLLM run against an LLMInferenceService whose HTTPS hostname cannot be
reached from the benchmark pod, set `CONTRIBUTOR_GATEWAY_IP` to the internal
gateway Service IP when running `run.sh`. The runner keeps the reported HTTPS
hostname for routing and TLS. Ask your cluster administrator for the IP if
needed; the runner does not read the gateway Service. Keep the IP and private
diagnostics local.

```sh
CONTRIBUTOR_GATEWAY_IP=192.0.2.1 "$HOME/playbooks-runs/gemma-package-001/run.sh" \
  /absolute/path/to/kubeconfig EXPLICIT_CONTEXT benchmark-namespace \
  "$HOME/playbooks-runs/gemma-output-001"
```

### 4. Monitor from another terminal (optional)

The package includes a read-only monitor requiring only local **Python 3.9+**:

```sh
"$HOME/playbooks-runs/gemma-package-001/monitor.sh" \
  "$HOME/playbooks-runs/gemma-output-001" --watch
```

Use the same output directory you passed to `run.sh`; it is where progress is
written, not a new destination. Omit `--watch` for one snapshot. No kubeconfig,
cluster CLI, credentials, or extra Python packages are needed for monitoring.
Ctrl-C stops only the monitor, not the test.
The monitor's exit status indicates whether monitoring worked, not whether the
benchmark succeeded or its evidence was accepted.

It shows the recorded phase, elapsed/stage time, latest native Forge task,
last observed serving readiness, benchmark configuration, and final execution
outcome. Readiness is an observation, not continuous health monitoring. Stage age
is not a heartbeat, and no overall completion percentage is guessed. An abruptly
killed runner can leave a stale snapshot; inspect its process/private logs then.
A successful execution still needs separate maintainer import validation/review.

### 5. Review and return the result

```text
gemma-output-001/
  evidence.tar.gz
  evidence.tar.gz.sha256
  progress.json              # local status only; do not return this file
  private-diagnostics/       # keep local; do not share this directory
```

**After privacy review, share only the archive and checksum sidecar** through
your approved delivery channel. See [privacy and review](#privacy-and-review).

For `run.sh`, exit code **0** means success; **1** means an unsuccessful attempt.
The printed JSON and local progress `outcome` distinguish `failed`, `interrupted`,
and `collection-failed`. Inspect `private-diagnostics/` locally on failure.
Unsuccessful attempts produce no evidence archive; rejected inputs and captures
are never packaged as a fallback. Historical failed bundles remain non-importable.

**For another attempt, prepare a fresh package/run ID and use a new output
directory.** Keep each attempt separate. After a crash, ask your administrator
to reconcile recorded run-owned resources; never force-delete unrelated objects.

## Maintainer: validate, review, and import

### Recommended: prepare a review, then publish it

Run the maintainer tool from a **trusted checkout**, using the Python environment
above, Git, and an authenticated GitHub CLI (`gh`) for publication. The first
version requires a single credential-free GitHub SSH/HTTPS `origin` push URL
matching `--github-repo`; publication through a differently named fork is not
supported. Git commit identity/signing and normal repository hooks remain yours.

The archive is intake data, not a file to commit to the PR. Receive the archive
and checksum through an approved channel. MLflow can be that channel: download
both artifacts with your normal MLflow client first. This command accepts local
files; it does not add MLflow credentials, downloads, or uploads to the runner.

Choose an already available **maintainer-reviewed base** containing the tested
recipe/configuration. The tested Git commit must also exist locally. The tool
never fetches or checks out a ref supplied by the bundle. For a new/changed
recipe, review its source PR first and use that trusted recipe branch as the
local `--base` and corresponding GitHub `--pr-base`.

```sh
python3 tools/maintain_contributor.py prepare /received/evidence.tar.gz \
  --checksum-file /received/evidence.tar.gz.sha256 \
  --base origin/main --pr-base main \
  --worktree "$HOME/playbooks-reviews/received-run-001" \
  --github-repo openshift-psap/inference-playbooks
```

Preparation requires a clean source checkout and a new worktree path. It creates
an isolated `evidence/<contributor-run-id>` branch, reuses the importer's complete
validation/import plan, and stages **only** the expected result files and recipe
reference. It runs schema/reference/replay validation, targeted manifest drift,
and catalog generation using the trusted checkout's tools, not tools from the
bundle or selected base. It does **not** acknowledge human review, upload,
commit, push, open a PR, change maturity, or merge anything.

The printed summary identifies the tested commit, platform/workload, pinned
images, and checksum. It points to private native JSON review files and gives
the staged-diff command. Review both:

```sh
git -C "$HOME/playbooks-reviews/received-run-001" diff --cached
# Inspect request.json, runtime.json, kpis.json, result.json, and native exports
# at the paths in the summary. Do not execute any returned content.
```

Check privacy, input/model/image provenance, actual workload coverage, missing
metrics, errors/incomplete requests, and whether native exports and KPIs are
consistent. Machine validation is not that review, nor independent execution
attestation. Only after review:

```sh
python3 tools/maintain_contributor.py publish \
  "$HOME/playbooks-reviews/received-run-001" --reviewed
```

Publication rechecks the archive, import plan, exact staged/file hashes, branch,
base commit, origin destination, and validators. A read-only GitHub comparison
requires the PR base to contain the selected review base, preventing accidental
publication of source commits outside the staged review. It commits the reviewed diff,
pushes only its evidence branch without force, and opens or reuses a matching PR.
It never auto-merges or approves it. Changes to the review require a fresh review;
the tool will not silently stage unrelated edits or overwrite existing work.

The copied archive, native review files, and a versioned **local workflow receipt**
live under the worktree's private Git metadata, outside tracked files. Keep that
metadata for retrying publication. It is not a new bundle/evidence schema or a
signed attestation. Push/PR failures preserve the local commit for retry; a lost
PR response is reconciled against the existing PR rather than creating another.
Validation failures preserve the review for inspection and revalidation. Unknown
HEAD changes or interrupted preparation without a complete receipt stop for manual
inspection; no reset, forced branch removal, or directory deletion is performed.

For bulky exports, add `--s3-prefix s3://TEAM_OWNED_BUCKET/accepted/contributor-evidence`
to **prepare**. Native exports remain available privately for review; the staged
run plans a checksummed archive URI. No upload occurs until reviewed publication.
The existing importer's conditional S3 upload/checksum/retry logic runs before
commit/push, so upload failure does not publish a dangling reference. You cannot
silently change the storage destination between review and publication.

### Manual low-level import

Use a clean, trusted feature worktree based on `main`, with the tested commit
available in Git. Confirm the checksum through the contributor's delivery channel;
a supplied checksum is an integrity check, **not an execution attestation**.
If the contributor changed the recipe, review those source changes too. New
imports require the recipe inputs in your worktree to match the tested inputs.

```sh
CHECKSUM=$(cat /received/evidence.tar.gz.sha256)
python3 tools/import_contributor.py /received/evidence.tar.gz \
  --checksum "$CHECKSUM"
```

This is read-only by default. It validates archive safety, the input closure
against Git, launch/runtime identity, image pins, privacy patterns, and KPI replay.
It prints a summary; it does **not** perform human review or extract files for you.
Inspect the validated input snapshots, `runtime.json`, `kpis.json`, `result.json`,
and sanitized native exports under `raw/` with a trusted archive viewer. Do not
execute bundle content or blindly extract an unvalidated archive.

After human privacy/provenance review:

```sh
python3 tools/import_contributor.py /received/evidence.tar.gz \
  --checksum "$CHECKSUM" --apply --reviewed
python3 tools/validate.py --current
python3 tools/catalog.py
git diff --check
```

Review the diff and open an evidence PR. The importer adds `results/<run-id>/`
and additive `benchmark_runs` references; it does not commit, push, open PRs, or
change maturity. Repeating an identical import is safe; different evidence under
the same run ID is rejected. Ordinary local/CI validation replays retained
evidence offline against its historical inputs, not newer recipe configurations.

### Optional: maintainer S3 retention

Instead of retaining native exports as individual local files, add a durable S3
destination to the **initial** reviewed apply command:

```sh
python3 tools/import_contributor.py /received/evidence.tar.gz \
  --checksum "$CHECKSUM" --apply --reviewed \
  --s3-prefix s3://TEAM_OWNED_BUCKET/accepted/contributor-evidence
```

Only this step needs maintainer AWS CLI v2 credentials. Conditional writes and
S3 SHA-256 confirmation prevent silent overwrite. Upload failures preserve the
received bundle and do not create repository references. Keep accepted evidence
under durable retention, not an expiring intake policy.

## Reference

### Supported inputs and evidence limits

- Default runner release: `ghcr.io/openshift-psap/inference-playbooks-runner:v0.2.2`,
  pinned in host-side `benchmarks/runner/release.json` to
  `sha256:3d7fe6b9fc240e2633da17da682e6b9964af5fd8cb99bb23c1ab5609af56e397`.
  The index selects native Linux AMD64 and ARM64 images built from source commit
  `1535e9dce4ee619e83fe846b0da6c57beda519da`.
  Release metadata is recorded after publication; it is not embedded into its
  own image. Container-mode requests capture the index digest; native macOS
  requests use the pinned downloads below. Existing packages retain their original pin.
  Both architectures passed secret scans, public/private harness import proofs,
  and failure-cleanup checks in
  [release run 46114191322](https://github.com/openshift-psap/inference-playbooks/actions/runs/46114191322).
- Current runner source: Python 3.12, OpenShift CLI 4.19.0, Forge PR #322 commit
  `6a6165c63b480b58955b98d6a213716e4d92e87a`, published
  on `thameem-abbas/forge` branch `feat/combined-temp`. Archives/base image are pinned and
  checksummed; Python dependencies are hash-locked.
- Runner image architectures: one Containerfile builds `linux/amd64` and
  `linux/arm64` from the same digest-pinned base and the same hash-locked
  dependency set. The architecture-specific OpenShift CLI is selected from
  [`benchmarks/runner/platforms.json`](../benchmarks/runner/platforms.json) and
  verified at build time (archive SHA-256, ELF machine, and a live
  `oc version --client` probe). CI builds, scans, and runs the synthetic
  harness/cleanup/import proofs natively on both architectures. The published
  default is selected only by `benchmarks/runner/release.json`; see
  [runner release](#runner-release) for publication evidence and nightly opt-in.
- Optional native runner: Apple Silicon macOS with Python 3.12, the matching
  macOS ARM64 OpenShift CLI 4.19.0, and the same pinned Forge revision. It uses
  the same hash-locked dependencies as the Linux image. The Linux runner image
  can also run through a macOS podman machine; see [runner release](#runner-release)
  for its unvalidated status and acceptance gate.
- One platform and one self-contained manifest containing one Deployment,
  LeaderWorkerSet, or PVC-backed LLMInferenceService. Authored Services, companion
  objects, P/D, InferenceService, custom DRA, LLMInferenceService hostPath volumes,
  and heterogeneous serving image digests are unsupported.
- `guidellm-8k1k`: 8000/1000 tokens, concurrent streams 1/4/16/32/64/128,
  300 seconds per stream count. `guidellm-smoke` and `aiperf-smoke` check plumbing
  only. AgentX remains rejected until its external corpus/tokenizer revision and
  checksum acquisition are audited; smoke evidence is not AgentX evidence.
- Synthetic/container tests do not establish GPU performance or live distributed
  compatibility. Import never grants independent validation, production readiness,
  deployment verification, or recipe maturity. Evidence covers only tested inputs.

### Cluster permissions

Ask your cluster administrator to check permissions for the selected kind/harness:

- Cluster scope: get the selected namespace; list nodes for capacity/software facts.
- Namespace scope: get/list/create/delete the serving resource, Services, Pods,
  Jobs, and PVCs. Current preflight requires PVC permissions even for GuideLLM.
- Read controller ownership chains: ReplicaSets and Deployments; StatefulSets for
  LWS and applicable controller-expanded workloads. Allow readiness watches and
  rollout/status reads for the selected serving resource.
- Read referenced PVCs/Secret metadata, Pod logs and relevant events; create
  `pods/exec` sessions for result collection. Benchmark helpers use apply, so allow
  the required create/patch operations for their Jobs, helper Pods, and PVCs.
- Workload service accounts must be able to pull images and satisfy admission
  policy. Deployment/LWS Pod server-side dry runs use the caller's identity, which
  may differ from controller admission. Preflight is not a complete RBAC audit.

### Launch and admission contract

The runner flattens kubeconfig into a private temporary file without editing the
original. Forge selects `<model>/recipes/<recipe-folder>` and a recipe-relative
`manifests/<platform>/<file>.yaml`, not an opaque `recipe_id` search.

A read-only adapter serves Forge's Git lookups from the package's checksummed
snapshot. It does not fetch Git or independently attest the contributor's source;
maintainer import verifies the exact closure against the real tested commit.
Forge's source/submission checks still allow only placement into an omitted
namespace. It preserves authored serving names and refuses preexisting conflicts.

**Serving resources** use create-only requests, UID-owned Pod capture, and
UID-preconditioned cleanup. Endpoint discovery does not synthesize a Service.
GuideLLM helper finalizers also use recorded create-response UIDs, run after
diagnostics on handled failures/timeouts, and report cleanup errors separately.
Helper creation refuses unexpected conflicts rather than applying over them.
These guarantees do **not** extend to all helper lifecycle operations: GuideLLM's
pre-run cleanup and AIPerf helpers retain their existing name-based behavior.
The shared Forge DSL bypasses `@always` on Ctrl-C/SIGTERM, so interruption or host
failure can still require administrator recovery. Existing model PVCs and Secrets
are prerequisites, not cleanup targets.

Deployment/LWS Pod probes preserve authored UIDs. UID rejection fails without a
UID-omitted retry; correct and commit the recipe before preparing another package.
The runner neither grants SCC permissions nor allows root. Actual Pod UIDs and
service accounts must match the probe before and after benchmarking. Controller-
expanded LLMInferenceService templates are not guessed into complete Pods, but
their actual serving Pods must still show concrete non-root UIDs.

Offline import verifies the unchanged launch. Runtime comparison permits only
Kubernetes' validated standard read-only `kube-api-access-*` mount in addition to
authored mounts, including OpenShift's exact standard service-CA projection when
present. Benchmark Jobs can reuse an unambiguous `HF_TOKEN` Secret
reference with key `HF_TOKEN`; Secret values are not copied into the archive.

### Privacy and review

Private diagnostics, console logs, and HTML reports can contain cluster endpoints
or identifying details. Keep them local. Never publish credentials, private
prompts/responses, host identifiers, or arbitrary resource/log dumps as evidence.

Public-image native JSON exports retain numeric metrics but remove recognized host-identity
fields and replace the generated private endpoint with `${ENDPOINT}`.
`runtime.json` records original/export checksums and redacted paths; these are
sanitized exports, not byte-identical originals. **Detected prohibited fields or
patterns block collection; unrecognized sensitive content may remain, so review
is required.** Contributor-controlled evidence is not independent attestation.

Private-image exports instead construct a typed `private-metrics-v1` projection
with explicit omissions and original/export checksums. They contain supported
measurements rather than the complete raw report. See the
[private evidence contract](private-images.md#prepare-and-execute).

### Local HTML reports

Forge generates `*__postprocessing/kpis/kpis.html` under `private-diagnostics/`.
This pin includes AIPerf concurrency charts grouped by explicit `sweep_id` labels;
per-run scalar KPIs remain unchanged. KPI HTML generation is separate from the
disabled plugin `visualize` step. Reports are not in the shareable archive;
separate sharing requires privacy review.

### Legacy packages and archive format

Bundles pinned to `768a285851ade70d0d5737f9bd90564350410469` remain importable and
replayable under historical launch rules, including bounded UID omission. Bundles
pinned to `93b85db135425516eb000de62d2483c62cdacacc` remain importable/replayable
under the unchanged namespace-only, preserve-UID contract. New packages use the
cleanup-fixed current pin; this runner refuses old-pin execution. Keep the
old reviewed runner for an unfinished attempt, or prepare a fresh package/run ID.
Never relabel historical measurements.

Older packages have no monitor helper/progress snapshots. From a trusted checkout,
`python3 tools/monitor_contributor.py /path/to/output` can still show their final
reported bundle outcome after checksum verification; it does not reconstruct
unrecorded live phases or perform importer validation.

Bundle v1 contains `bundle.json` (request, outcome, exact checksum inventory),
allowlisted input snapshots, replay files, and native JSON exports. Intake rejects
unsafe paths/types, executable content, duplicates, excessive structure, changed
results, and inventory mismatches. The bundle retains a 1024-file inventory limit,
but artifact byte sizes and compressed/expanded bundle sizes are not capped.
Provision enough memory and disk for the evidence: import parses retained JSON
in memory, while the monitor streams the archive to read its outcome. Large
artifacts still require deliberate privacy review and an appropriate retention
location; removing size caps does not change repository publication policy.

### Developer verification

Native Apple Silicon checks run in the dedicated `Native macOS` workflow.
See [native CI coverage and infrastructure recovery](macos-ci.md) for change
selection, scheduled/manual coverage, and the single runner-acquisition retry.

Run from the repository root. These tests use synthetic data, not model evidence:

```sh
python3 -m pytest tests/test_contributor.py tests/test_contributor_monitor.py \
  tests/test_runner_image_security.py tests/test_runner_image_platform.py -q
podman build -f benchmarks/runner/Containerfile -t localhost/contributor-runner:test .
python3 tools/scan_runner_image.py localhost/contributor-runner:test
podman run --rm --network none --entrypoint python \
  -v "$PWD/tests/contributor_guidellm_cleanup_smoke.py:/cleanup-smoke.py:ro,Z" \
  localhost/contributor-runner:test /cleanup-smoke.py
python3 tests/contributor_import_smoke.py --engine podman \
  --image localhost/contributor-runner:test --arch amd64 --workload guidellm-smoke
```

`tests/contributor_import_smoke.py` closes the container/host boundary. It
commits the shared synthetic recipe, prepares the same package a contributor
receives, runs the built image to produce `evidence.tar.gz` with synthetic jobs,
then runs the real maintainer importer's dry-run plan against that exact archive
and committed revision. The archive the container wrote is what import
validates; nothing is imported inside the image. Repeat with
`--workload aiperf-smoke` for the second harness.

Repeat both harnesses with `--private` to exercise synthetic private binding,
in-memory injection, diagnostic omission, typed metric export and actual maintainer
intake. No registry or cluster access is used by these smoke workloads.

Runtime execution is frozen to the image ID resolved once from `--image`, so a
tag retarget cannot change what ran. The request's `runner_image` records a
complete `repository@digest` when the engine records one for that local image.
When no repository is available, including when `--image` is already a frozen
`sha256:` ID with no recorded repository digest, the field is an explicitly
synthetic fixture reference rather than a config ID misrepresented as a digest.

The container smokes invoke the real Forge CLI and Caliper; only Kubernetes and
benchmark Jobs are simulated. Rerun these proofs after pin/CLI/dependency changes.
Regenerate `requirements.lock` from `requirements.in` deliberately, not at runtime.

The driver's `--arch` sets `SMOKE_EXPECTED_ARCH` inside the container, which
asserts the image userland, the ELF machine of the installed `oc`, and that the
CLI runs. Build the matching image first:

```sh
podman build --arch amd64 -f benchmarks/runner/Containerfile -t localhost/contributor-runner:amd64 .
podman build --arch arm64 -f benchmarks/runner/Containerfile -t localhost/contributor-runner:arm64 .
python3 tests/contributor_import_smoke.py --engine podman \
  --image localhost/contributor-runner:arm64 --arch arm64 --workload guidellm-smoke
```

Cross-building for ARM64 needs an ARM64 builder or a registered QEMU/binfmt
emulator; every `RUN` step, including the `oc` runtime probe, executes inside the
target userland. Do not publish an image that was only cross-built and never
scanned or smoke-tested. A native ARM64 host is the stronger proof.

Bundle import stays a host-side maintainer step: the importer needs Git to bind
the archived input closure to the tested commit, and the runner image
deliberately does not ship Git. The developer driver crosses that boundary
explicitly, so container-produced evidence is validated by the same importer
used for contributor intake:

```sh
for workload in guidellm-smoke aiperf-smoke; do
  python3 tests/contributor_import_smoke.py --engine podman \
    --image localhost/contributor-runner:test --arch amd64 --workload "$workload"
done
```

On Apple Silicon with Python 3.12, run the same request/import tests and native
Forge/Caliper smokes without a container engine:

```sh
python3.12 -m pip install -r tools/requirements.txt pytest==8.3.4
python3.12 -m pytest tests/test_contributor.py -q
python3.12 tests/contributor_macos_smoke.py
```

The native smoke downloads the pinned Forge archive and OpenShift CLI, commits
the native runner inputs, prepares a package for each smoke workload, and then
drives the same shared smoke entry point as the container proof. It exercises
GuideLLM, AIPerf, and cleanup with synthetic Kubernetes calls. Native macOS mode
is still supported and is not replaced by the container path yet.

### Development runner override

Normal contributors use the published default. To test runner changes locally,
build and scan your own image, then explicitly pass its digest during preparation:

```sh
podman build -f benchmarks/runner/Containerfile \
  -t localhost/playbooks-contributor:reviewed .
python3 tools/scan_runner_image.py localhost/playbooks-contributor:reviewed
RUNNER_IMAGE=$(podman image inspect localhost/playbooks-contributor:reviewed \
  --format '{{if .RepoDigests}}{{index .RepoDigests 0}}{{end}}')
if [ -z "$RUNNER_IMAGE" ]; then
  echo 'No manifest digest is available; publish to a developer-controlled registry and resolve its digest before continuing.' >&2
  exit 1
fi
# Add --runner-image "$RUNNER_IMAGE" to the prepare_contributor.py command above.
```

If a local Podman build has no `RepoDigests`, or for Docker builds, publish the
development image to a registry you control and
resolve its registry digest before passing `--runner-image`. Image IDs and mutable
tags are not substitutes for manifest digests. A local Podman reference only
works on the machine holding that image; use a pullable reference when sharing
the package with another machine.

### Image secret-scan gate

Before publishing a runner image, scan the same built image you intend to publish:

```sh
python3 tools/scan_runner_image.py localhost/playbooks-contributor:reviewed
```

The command selects Podman first, or Docker; `CONTAINER_ENGINE=docker` overrides
that choice. It freezes the local image ID and scans an exported image with
digest-pinned Trivy 0.76.1. The scanner runs without network access, telemetry,
host credentials, or a container-engine socket. Its only writable host mount is
an isolated temporary report directory. Scanner-image download may require network
access before the scan. Reports and archives are temporary; matches are not
printed or uploaded.

CI runs the same command after the runner build and fails on secret findings,
scanner errors, missing reports, or an image-identity mismatch. PR CI never
publishes images. Do not rebuild or move a tag between successful scanning and
publication; the runner release workflow depends on this gate succeeding before
it pushes. Multi-architecture publication is described under
[runner release](#runner-release).

Host `__pycache__`/bytecode is excluded from the build context, and the runner
copies only `tools/*.py`. The container smoke checks that no host Python caches
entered `/opt/playbooks/tools`.

This gate uses Trivy's built-in secret rules and allowlists/base-layer exclusions.
It is not an exhaustive all-layer forensic audit, vulnerability scan, or guarantee
of credential absence. Review changes to scanner pins and build inputs before
publication; do not add broad exclusions merely to silence a finding.

### Architecture support

One Containerfile builds `linux/amd64` and `linux/arm64`. The base image is a
multi-platform OCI index pinned by digest, so both builds share the same userland
release. [`benchmarks/runner/requirements.lock`](../benchmarks/runner/requirements.lock)
is installed with `--require-hashes` on both architectures; a missing ARM64 wheel
fails the build instead of silently compiling or dropping a pin.

The OpenShift CLI is the only architecture-specific download, selected from
[`benchmarks/runner/platforms.json`](../benchmarks/runner/platforms.json):

| Architecture | Client archive | SHA-256 |
| --- | --- | --- |
| `amd64` | https://mirror.openshift.com/pub/openshift-v4/clients/ocp/4.19.0/openshift-client-linux-4.19.0.tar.gz (unchanged pin) | `c90254d7ededb6da4f6d3911fbe6d7d2e35654a480d684f5d2e502e8be7cd6fd` |
| `arm64` | https://mirror.openshift.com/pub/openshift-v4/aarch64/clients/ocp/4.19.0/openshift-client-linux-arm64-rhel9-4.19.0.tar.gz | `45425ad184d0f12f34d7038ed7061880ec5bb083356f4d1c735047e961c0042b` |

[`benchmarks/runner/verify_arch.py`](../benchmarks/runner/verify_arch.py) fails
the build unless the archive checksum matches, the extracted `oc` declares the
target ELF machine, the declared build target agrees with the image architecture,
and the installed binary runs and reports `Client Version: 4.19.0`. The ARM64
client is the RHEL9 build, which requires glibc >= 2.34; the pinned Debian
bookworm base image provides a newer glibc.

CI runs one native job per architecture (`ubuntu-latest` for AMD64 and
`ubuntu-24.04-arm` for ARM64): dependency and runner-contract tests, the image
build, an image-architecture assertion, the OpenShift CLI probe, the Trivy
secret-scan gate, container-produced evidence for both smoke harnesses imported
by the real host importer, and the cleanup smoke. If ARM64 hosted runners are
unavailable in a fork, run that matrix leg on a real ARM64 machine with a
container engine rather than relying on an untested cross-build.

The initial native Linux AMD64/ARM64 release pipeline passed in
[run 44767680848](https://github.com/openshift-psap/inference-playbooks/actions/runs/44767680848).
The committed `benchmarks/runner/release.json` remains authoritative for defaults;
publishing an image does not update it.

#### Runner release

[`runner-release.yml`](../.github/workflows/runner-release.yml) runs only on trusted
`main` in the upstream repository. Manual dispatch requires the exact confirm
value `publish`; scheduled runs select the nightly channel. It builds
`linux/amd64` and `linux/arm64` natively, disables provenance and SBOM
attestations so each pushed platform reference is one image manifest, freezes
the local image ID, runs the secret-scan gate, both import smokes, and the
Forge failure-cleanup smoke against that frozen ID, refuses to overwrite an
existing version or per-architecture tag, and then pushes the platform tags. A
second job assembles and verifies the multi-architecture index from the
verified child manifests and uploads a candidate `release.json`; it does not
modify the committed default.

Pull-request CI freezes the built image ID and runs the import smokes against
that ID, exercising the release invocation path before publication.

Because Docker's containerd image store can report an index digest as the local
image ID, the workflow records the publication identity separately: the config
digest derived from the exported scanned image. The pushed manifest must
reference that config digest. `runner_release.py guard-tag` fails closed when
the registry does not positively report that a tag is absent, so an
authorization or network failure is never treated as a free tag.

Index creation uses checksum-pinned `regctl` v0.11.7 to select the OCI index
media type explicitly. This allows documentation annotations even when Docker
publishes Docker schema-2 child manifests. The child manifests and image configs
are not converted: their recorded digests remain authoritative. Docker Buildx
still reads back the published index and copies its verified digest to the
nightly alias. `regctl` reuses the workflow's Docker registry login.

With `regctl` on `PATH`, run `python3 -m pytest tests/test_runner_release_oci.py -q`
to exercise real index creation in a temporary local OCI layout with Docker,
OCI, and mixed child formats. The assembly job runs this offline regression
before publication.

To publish, merge the release tooling to `main`, then dispatch the workflow
with the target version and `confirm=publish`. Download the candidate artifact,
review it, and update `benchmarks/runner/release.json` through a normal pull
request. The committed release metadata selects the default; preparation rejects
a release whose Forge pin differs from the current runner source.

##### Package documentation

The runner image labels and multi-architecture index annotations identify this
guide with `org.opencontainers.image.documentation`. The description also includes
the full guide URL: [GitHub documents](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry#labelling-container-images)
displaying `org.opencontainers.image.description`, but not the documentation key
or a configurable package README. Multi-architecture descriptions must be on the
index; child image labels alone are insufficient. Assembly verifies both index
annotations before recording a candidate or promoting the nightly alias.

After publishing a release containing this change, open the
[package page](https://github.com/openshift-psap/inference-playbooks/pkgs/container/inference-playbooks-runner)
and its new version page. Check that the description shows “Runner guide” and
the URL above, and verify whether GitHub renders that URL as a clickable link.
Registry annotation verification does not prove GitHub UI rendering. Record the
published tag and page-check result in issue #148 before closing it; if the URL
is plain text, the clickable-link acceptance criterion still needs resolution.

##### Nightly runner channel

The same platform gates run daily at **03:23 UTC** and on explicit dispatch:

```sh
gh workflow run runner-release.yml --repo openshift-psap/inference-playbooks \
  --ref main -f nightly=true -f confirm=publish
```

GitHub schedules can be delayed or disabled by GitHub; a cron declaration is not
proof that a nightly has run, so read the workflow result rather than assuming
the channel is live. The first scheduled nightly passed in
[run 44899278242](https://github.com/openshift-psap/inference-playbooks/actions/runs/44899278242).
Publication was verified end to end for
[run 48357025313](https://github.com/openshift-psap/inference-playbooks/actions/runs/48357025313)
on 2026-12-09: index
`sha256:551fc33ec36c683c54e7e2d626a2c26bec19801e0538d6441ef15439bbd0b583`
for source `97fa884f01ecc46b4f876da7c2cb8957ed0afd5c` was promoted to
`:nightly`, and an anonymous pull of `:nightly` returned that index digest.
Scheduled attempts on 2026-11-30, 2026-12-01 and 2026-12-03 failed during index
assembly and published nothing, leaving the alias unmodified.

Native Linux ARM64 success does **not** establish Apple Silicon macOS/Podman
acceptance; that validation remains outstanding below.

Tags are `nightly-YYYYMMDD-<full-source-sha>-<run-id>-<attempt>` (UTC selection
date), with `-amd64` and `-arm64` platform tags. All are write-once. Only after
both platforms pass contract tests, scanning, synthetic GuideLLM/AIPerf execution,
cleanup and evidence import does assembly verify the index → child manifest →
scanned config digest chain. It copies that exact index digest to `:nightly`,
then checks the alias bytes against the verified index digest. A failed platform
or pre-promotion identity gate leaves the previous alias intact. A failure during
the alias write/readback can leave the alias updated; use the immutable candidate
and inspect the registry before recovery, rather than assuming rollback occurred.

Stable and nightly runs share the `runner-release` concurrency group and do not
cancel an active run. GitHub may replace a pending run and does not guarantee FIFO
ordering. Before nightly assembly, the workflow rejects a source SHA that is no
longer current main. Dispatch a fresh run if main advanced during the build.
There are no PR, `pull_request_target`, or push triggers. Workflow permissions
default to `contents: read`; only the two publication jobs have `packages: write`.

Use **Re-run all jobs**, not only failed jobs: artifact names include the attempt
and assembly accepts only that attempt's two platform records. Every full rerun
gets fresh nightly tags, including when the source SHA has not changed. Partial
reruns fail closed on missing current-attempt records or existing immutable tags.
For stable dispatch, leave `nightly=false` and supply a version as before.

The `runner-release-candidate-<attempt>` artifact contains `release.json`, raw
index and child manifests, and each platform's executed ID, scanned config digest,
manifest digest and Forge revision. Source SHA and Forge SHA are in `release.json`;
the built image also carries the OCI source-revision label. Successful nightly
promotion adds `nightly-promotion.json`. Candidate artifacts are uploaded even
if promotion fails after assembly, so their presence alone is not success.
Check the workflow result, publication summary, and promotion record together.

**Retention:** Actions platform/candidate artifacts are requested for 30 days
(subject to repository/org limits). Registry nightly tags and their referenced
index/config/layer objects are retained indefinitely for now, including partial
failed attempts. There is deliberately no automatic package-version or untagged
manifest deletion: an untagged child can still belong to a stable/supported index.
Stable releases and digest-pinned contributor packages must remain pullable.
Shorter registry retention requires a separately reviewed support policy and
reference-aware cleanup; archive candidate artifacts before expiry for durable
audit evidence. Moving `:nightly` does not delete earlier unique tags.

**Explicit opt-in:** download a successful run's candidate, read its `image` field,
and pass that immutable reference to preparation:

```sh
RUNNER_IMAGE=$(python3 -c 'import json; print(json.load(open("release.json"))["image"])')
# Add to your normal prepare_contributor.py invocation:
#   --runner-image "$RUNNER_IMAGE"
```

Never pass `:nightly` or a dated tag as the package's runner image, and never copy
nightly metadata over `benchmarks/runner/release.json`. Normal preparation keeps
the stable default; nightly metadata is rejected by the stable metadata loader.

**Anonymous pulls:** GHCR package visibility must be public (configured by a
package administrator, not by this workflow). Verify without saved credentials:

```sh
anonymous_config=$(mktemp -d)
DOCKER_CONFIG="$anonymous_config" docker pull "$RUNNER_IMAGE"
rmdir "$anonymous_config"
```

On Apple Silicon use Podman with a fresh empty auth file instead; that pull check
alone is not the macOS execution acceptance test. For `denied`/`unauthorized`,
check package visibility and the exact repository/digest; do not substitute a
mutable tag or add credentials to contributor bundles. For missing ARM64 manifests,
check the index artifact and both platform job results. For scan, smoke, or digest
failures, inspect the failing Actions step, fix on main, and dispatch a fresh run.
The always-run publication summary exposes platform/index failures; maintainers
should enable GitHub Actions failure notifications. No issue is automatically
opened, and a failed run never changes the stable default.

macOS with Podman is implemented by the generated launcher and smoke driver:
Podman is required, Docker Desktop and other VM-based Docker engines are
rejected, and SELinux relabel options are omitted across the podman machine's
virtiofs boundary. Hosted macOS CI cannot start a podman machine, so this path
has not been validated end to end on real Apple Silicon hardware. Run
`tests/contributor_macos_podman_smoke.py --image <digest>` on Apple Silicon with
a running podman machine and record the observed macOS, Podman, and image
versions before treating that combination as verified. Native `macos-arm64`
mode remains the verified optional path and does not use Podman.

## Contributor benchmark execution example

This walkthrough takes you from a checkout to a shareable benchmark result using
the portable Forge runner introduced in [PR #70](https://github.com/openshift-psap/inference-playbooks/pull/70).
The worked example deploys Gemma 4 on one H200 GPU, checks the pipeline with
GuideLLM, then shows how to run the full 8K-input/1K-output workload.

### Workflow and responsibilities

```text
Contributor                           Maintainer
-----------                           ----------
Committed recipe + platform
    -> prepare immutable package
    -> run on your cluster
    -> review evidence for privacy
    -> archive + checksum ----------> validate without writing
                                      -> review provenance and metrics
                                      -> import and open evidence PR
```

The default **runner image** contains Forge and the supporting tools and runs on
your machine. The native macOS runner downloads those pinned tools at launch. The
**harness image** contains GuideLLM or AIPerf and runs in your cluster. The
**serving image** comes from the recipe and serves the model in your cluster.
You do not need to build a runner image.

Preparation is offline with respect to the cluster. Running deploys a workload
and consumes cluster resources. Import is a separate maintainer operation;
a successful run does not automatically publish results or promote recipe maturity.
No AWS, MLflow, or internal artifact credentials are needed by the contributor.

### 1. Set up the tools and select a recipe

This walkthrough uses the default Linux AMD64 container runner. For Apple
Silicon, add `--runner macos-arm64` when preparing the package and use Python
3.12 when launching `run.sh`. For the Linux path, use Git, Python, and Podman or
Docker in a new checkout:

```sh
git clone https://github.com/openshift-psap/inference-playbooks.git
cd inference-playbooks
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -r tools/requirements.txt
python3 tools/validate.py --current

RECIPE=models/gemma-4/recipes/h200-x1-tp1-guidellm-8k1k/recipe.yaml
HARNESS_IMAGE=ghcr.io/vllm-project/guidellm@sha256:15372f9f3f407366495470706b7a07f64addcce5d134a49cab64149b44ab1233
RUNS="$HOME/playbooks-runs"
mkdir -p "$RUNS"
```

Keep this terminal open for subsequent commands. The harness digest above is
the GuideLLM v0.7.4 Linux AMD64 image used by the documented live smoke example.
The runner digest is selected automatically from
[`release.json`](../benchmarks/runner/release.json).

Before using this example, check the
[recipe](../models/gemma-4/recipes/h200-x1-tp1-guidellm-8k1k/recipe.yaml) and
[rendered manifest](../models/gemma-4/recipes/h200-x1-tp1-guidellm-8k1k/manifests/vllm-v0.24.0/deployment.yaml):

- Your existing namespace must have capacity for the manifest's one H200 GPU,
  CPU, and memory requests, and access to the serving and harness images.
- The model must be accessible. This manifest references Secret `hf-token`, key
  `HF_TOKEN`, and uses the `default` service account.
- The namespace must admit the authored non-root UID `65534`. The runner does
  not grant SCC permissions or change the authored UID to bypass admission.
- Supply a self-contained kubeconfig, with embedded credentials/certificates,
  readable by your container user. External exec authentication is unsupported.
  On SELinux hosts, the kubeconfig needs an appropriate container-readable label.
- Confirm [cluster permissions](#cluster-permissions)
  with your administrator. GuideLLM uses shared emptyDir/sidecar result collection;
  AIPerf needs working default PVC provisioning for results.

For different hardware, select a matching recipe and its declared platform.
If configuration changes are needed, edit the source recipe/overrides, render,
validate, and commit them before preparing. Keep the tested commit available for
maintainer review. Do not edit the generated package.

### 2. Prepare a smoke-test package

```sh
PACKAGE_DIR="$RUNS/gemma-smoke-package-001"
OUTPUT_DIR="$RUNS/gemma-smoke-output-001"

python3 tools/prepare_contributor.py "$RECIPE" \
  --stack vllm --version v0.24.0 \
  --workload guidellm-smoke \
  --harness-image "$HARNESS_IMAGE" \
  --output "$PACKAGE_DIR"
```

The command prints JSON containing a generated `run_id` and package path. Both
the package and output paths must be new; do not create either directory yourself.
The parent `$RUNS` directory already exists from step 1.

| Argument | Meaning |
| --- | --- |
| Recipe path | Repository-relative `recipe.yaml` with committed, clean inputs. |
| `--stack` / `--version` | An existing platform entry and its rendered manifest. |
| `--workload` | The benchmark definition; smoke checks plumbing, not performance. |
| `--harness-image` | Compatible, cluster-pullable benchmark image pinned by digest. |
| `--output` | New package directory, separate from the later run output directory. |

Inspect the pinned request:

```sh
python3 -m json.tool "$PACKAGE_DIR/request.json"
```

The package contains `run.sh`, `monitor.sh`, `monitor.py`, `request.json`, and
`playbooks/`; native macOS packages also contain `runner/`. If moving it to
another runner host, copy the **whole directory** and preserve executable bits.
It contains the input snapshot, not credentials, model weights, or a Git checkout.
One package represents one execution attempt.

### 3. Run against your cluster

Replace the three values below with your dedicated kubeconfig, an explicit
context from that file, and an existing namespace. If your cluster needs a proxy,
set its proxy environment variables in this terminal before launching.

```sh
KUBECONFIG_FILE=/absolute/path/to/benchmark.kubeconfig
CONTEXT=your-cluster-context
NAMESPACE=your-benchmark-namespace

"$PACKAGE_DIR/run.sh" "$KUBECONFIG_FILE" "$CONTEXT" "$NAMESPACE" "$OUTPUT_DIR"
```

The default Linux launcher pulls the pinned runner image and mounts the package
and kubeconfig read-only. Podman is preferred; prefix the command with
`CONTAINER_ENGINE=docker` to select Docker. The native Mac launcher uses no
container engine and removes its temporary environment after the run. Keep the
runner terminal alive until completion. The Forge test phase has a six-hour
default timeout; preflight and evidence collection can take additional time.

In another terminal, watch the **same output directory** using local Python 3.9+:

```sh
"$HOME/playbooks-runs/gemma-smoke-package-001/monitor.sh" \
  "$HOME/playbooks-runs/gemma-smoke-output-001" --watch
```

Omit `--watch` for a single snapshot. The monitor shows phase, elapsed time,
latest Forge task, last observed readiness, and final outcome. Ctrl-C here stops
only the monitor. Its exit code is not the benchmark's success status.

### 4. Interpret and return the result

For the runner, exit code `0` means success; `1` means an unsuccessful attempt.
The printed JSON distinguishes `failed`, `interrupted`, and `collection-failed`.
An unsuccessful bundle is diagnostic-only, not importable successful evidence.

```text
gemma-smoke-output-001/
  evidence.tar.gz             # share after privacy review
  evidence.tar.gz.sha256      # share with the archive
  progress.json              # local monitoring only
  private-diagnostics/       # local logs/reports; do not send
```

Review the archive for sensitive content before sharing. Automated sanitization
does not replace human review; see the
[privacy contract](#privacy-and-review).
Send only the archive and checksum sidecar through your team's approved delivery
channel. Include a short handoff message, for example:

```text
Recipe: models/gemma-4/recipes/h200-x1-tp1-guidellm-8k1k/recipe.yaml
Platform: vllm v0.24.0
Workload: guidellm-smoke (plumbing check only)
Run ID / tested revision: copied from request.json
Source PR or branch: include if recipe inputs changed
Outcome: copied from runner output
Files: evidence.tar.gz and evidence.tar.gz.sha256
Privacy review: completed
```

### 5. Run the performance workload separately

Once the smoke check succeeds, prepare a **fresh package** for the full workload:

```sh
python3 tools/prepare_contributor.py "$RECIPE" \
  --stack vllm --version v0.24.0 \
  --workload guidellm-8k1k \
  --harness-image "$HARNESS_IMAGE" \
  --output "$RUNS/gemma-8k1k-package-001"

"$RUNS/gemma-8k1k-package-001/run.sh" \
  "$KUBECONFIG_FILE" "$CONTEXT" "$NAMESPACE" \
  "$RUNS/gemma-8k1k-output-001"
```

This workload uses 8000 input / 1000 output tokens and concurrent streams
1, 4, 16, 32, 64, and 128, with 300 seconds per stream count. Deployment, model
loading, and collection add time. Monitor and return its evidence using the same
steps as above, substituting the new package/output paths. Never relabel smoke
results as full workload coverage.

### Maintainer: turn the handoff into an evidence PR

Use a clean feature worktree based on `main`, with Python dependencies installed
and the tested commit available in Git. If the contributor changed inputs,
review and integrate those source changes first: the import worktree's recipe
inputs must match the tested inputs.

```sh
git switch -c evidence/contributor-gemma-run
CHECKSUM=$(cat /received/evidence.tar.gz.sha256)
python3 tools/import_contributor.py /received/evidence.tar.gz \
  --checksum "$CHECKSUM"
```

This first command validates without writing. Confirm the checksum through the
delivery channel; it checks integrity, not independent execution attestation.
Review validated input snapshots, runtime identity, KPIs, normalized results,
and sanitized native exports using a trusted archive viewer. Then apply:

```sh
python3 tools/import_contributor.py /received/evidence.tar.gz \
  --checksum "$CHECKSUM" --apply --reviewed
python3 tools/validate.py --current
python3 tools/catalog.py
git diff --check
git status --short
git diff
```

The importer adds `results/<run-id>/` and `benchmark_runs` references. Review and
stage the intended files, commit, push your feature branch, and open a PR against
`main`. Import does not commit or publish anything and does not change maturity.
See the [maintainer reference](#maintainer-validate-review-and-import)
for replay, repeat imports, and optional S3 retention.

### Troubleshooting

| Symptom | What to do next |
| --- | --- |
| Package/output directory already exists | Prepare a new package with a new path/run ID and choose a new output path. Do not reuse an attempt. |
| Inputs are not committed and clean | Render and validate source changes, commit them, then prepare again. |
| Kubeconfig or admission preflight fails | Check explicit context, embedded credentials, file access, RBAC, and authored UID requirements. Correct source/configuration before a fresh attempt. |
| Model or benchmark never becomes ready | Inspect local private diagnostics for image pulls, model access, scheduling, and storage failures. |
| Monitor stops updating | Check the runner process and private logs; stage age is not a heartbeat. |
| Benchmark ran but outcome is `collection-failed` | Inspect local collection diagnostics. Do not treat the partial attempt as successful evidence. |
| Runner interrupted or host crashed | Ask an administrator to reconcile recorded run-owned resources before retrying. Some interruption paths bypass cleanup; early failures may leave no archive. |
| Import rejects the tested revision or inputs | Obtain the contributor's exact source commit and matching inputs; do not edit the archive to make it pass. |

For other supported resource kinds, AIPerf, cleanup guarantees, and current
limitations, use the [portable contributor benchmark reference](#reference).
## Private serving images

For RC benchmarks whose image identity cannot be published, use the
[private image workflow](private-images.md). It requires the updated runner;
do not place private image values in package inputs or share private diagnostics.
