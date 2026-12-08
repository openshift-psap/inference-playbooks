# Deployment GPU allocation

Recipe v4 may declare the complete configured serving deployment allocation:

```yaml
deployment:
  scope: multi-node
  gpu_allocation:
    total_gpus: 16
```

The positive integer includes every serving replica and prefill/decode role.
It is not the hardware-profile inventory, per-pod allocation, or a multiplication
of parallelism flags. Omission means unknown. Platform overrides may replace
the count using top-level `gpu_allocation: {total_gpus: 16}` in the override file.

Validation checks the final pinned, rendered or Kustomize-overlaid manifest.
Supported fixed topologies are `apps/v1` Deployment, `leaderworkerset.x-k8s.io/v1`
LeaderWorkerSet (explicit group size and leader/worker templates), and
`serving.kserve.io/v1alpha2` LLMInferenceService with a single explicit pod template.
Only whole `nvidia.com/gpu` and `amd.com/gpu` resource reservations are counted.
Controller-expanded LLMI workers/prefill/baseRefs, resource claims, MIG resources,
init containers, dynamic replicas and other controllers are unsupported: an
explicit declaration fails with a diagnostic rather than being guessed.
Recipes without declarations retain their existing validation behavior.

## Tested runs

Run allocation is independent of the current recipe declaration:

```yaml
gpu_allocation:
  total_gpus: 16
  scope: deployment
  source:
    artifact: allocation.json
    pointer: /deployment/total_gpus
artifacts:
  - type: other
    path: allocation.json
    checksum: sha256:<actual-file-checksum>
```

For producer-recorded allocation, the source must be a checksummed, run-local JSON artifact with a positive integer
at the JSON pointer. Maintainers must review that its semantics cover the entire
tested deployment, including replicas and roles. A checksum proves integrity,
not execution or semantic correctness. Historical backfills require that review;
never automatically fill missing values from today's recipe, profile, name, or parallelism.
No normalized metrics, tested revisions, or maturity change with this metadata.

Historical allocation also supports two separately qualified source variants:
`tested-configuration` replays checksummed configuration snapshots bound to the
tested revision/platform, while `reviewed-recipe` is a one-time maintainer-accepted
exception restricted to four explicit historical manual run IDs. The latter
replays checksummed recipe/manifest arithmetic without claiming a known tested
revision or runtime observation. These preserve the 14 reviewed historical
backfills; they do not authorize a recipe fallback for future producer imports.
See [comparison provenance](comparison-contract.md#optional-tested-gpu-allocation).

The contributor runner emits optional `allocation.json` for supported fixed
topologies only when before/after serving-pod resource totals match the launch
configuration. Its typed projection contains only the deployment total and
per-pod integer observations, without pod names, endpoints, images or digests.
The importer preserves those exact bytes locally (also with external raw-output
storage), records their checksum, and replays the capture against retained
runtime evidence. Missing/unsupported allocation remains unknown.

Hosted Forge intake discovers allocation only when its checked bundle metadata
records an allocation declaration. It reads
`01__test/001__inference_playbooks_test_dir/allocation.json`, checks the tested
recipe/platform/revision, bundle checksums, pod-capture checksum and role totals,
then preserves the exact bytes as a local checksummed artifact. Unknown export
fields fail closed. Older producers without allocation metadata remain unknown.
This contract matches the allocation producer in Forge PR #322; producer changes
must be coordinated with this reader.

## Remaining capture limits

Future CI/contributor evidence should record actual allocation, but this change
does not enforce a mandatory-allocation gate for every new run. Contributor
capture is optional for unsupported topology; legacy archives without
`allocation.json` still import with unknown allocation. Hosted imports without
bundle allocation metadata likewise remain unknown, even if an artifact exists.
Local final-manifest validation rejects controller-expanded LLMI
workers/prefill/baseRefs and the unsupported resource forms listed above; it
does not provide full topology parity with Forge's producer. Missing allocation
must not be replaced with a historical recipe association. Broader capture
coverage and mandatory admission policy require coordinated producer/consumer
follow-up.
