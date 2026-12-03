# GLM-5.3-Flash RHOAI candidate

This branch contains one of three competing single-node, eight-H200 candidates
for [model coverage issue #123](https://github.com/openshift-psap/inference-playbooks/issues/123).
The candidate's `recipes/*/recipe.yaml` owns its flags and resource configuration;
`manifests/rhoai-3.6/llminferenceservice.yaml` is the renderer-owned deployment.
Do not merge all three simply because they launch: compare performance under
identical conditions and select the winner for the agreed workload objective.

## Controller-selected CUDA runtime

The generated LLMInferenceService deliberately omits the container image and
command. The installed RHOAI presets select CUDA and provide the entrypoint and
TLS-aware health probes. Recipe `serving.image` and its explicit engine declaration
record the default observed during smoke testing, for metadata resolution where
the release index lacks a 3.6 mapping; they do not override this manifest's image.
Record the actual Pod image ID and installed engine for every benchmark. A changed
controller default requires checking metadata and comparing candidates on the same
runtime, rather than assuming the recorded default is still selected.

The 2026-11-29 manual LLMInferenceService smoke checks passed readiness, local
health and a short completion on all three configurations (baseline TP8, MTP3,
and MTP3 plus sparse FlashAttention). They reported `0.31.0+rhaiv.5`. The cluster
was described as RHOAI 3.6 RC2; neither that description nor the operator CSV
establishes final GA runtime attribution. The source tag in the engine declaration
requires reviewer access to the downstream source repository; package-version
verification came from the running container, not tag-name inference.

These are manual smoke observations, not committed benchmark results or an
independent correctness evaluation. The recipe remains **day-zero**. Performance
and evidence ingestion are pending; do not promote maturity based on launch alone.

## Deployment prerequisites

- Eight available H200 GPUs on one node matching the referenced hardware profile.
- RHOAI 3.6 with its LLMInferenceService controller and NVIDIA CUDA presets.
- A namespace-local `glm53-flash-model` PVC containing the pinned model checkpoint
  in `GLM-5.3-Flash/`. Verify sizes and checksums before serving. The tested copy
  contained 74 files and approximately 306 GiB; 400 GiB was provisioned.
- Registry pull credentials available through the chosen namespace/service account,
  and `hf-token` with key `HF_TOKEN`. Never commit credentials.
- For local LVM storage, provision the PVC on the chosen node and use the same node
  for all candidates. Deployment namespace and node placement are execution inputs;
  cluster hostnames are intentionally not committed.

The recipe-local Kustomize overlay enables PVC handling, selects the checkpoint
subdirectory, preserves the CPU limit and inherits the controller's probe handler.
It also replaces `VLLM_ADDITIONAL_ARGS` with the shell-quoted equivalent of
`serving.args`, because the current shared template does not quote JSON values.
When changing flags, update that override too and verify `shlex.split` equality.
No reserved `KSERVE_MODEL_ARGS` override is used. Run the renderer to update outputs.

See [RHOAI 3.6 RC2 refresh notes](../../docs/rhoai-36-rc2-refresh.md) for the working
PVC contract, failed-attempt lessons, one-node testing procedure and evidence rules.
Repository-wide recipe naming improvements are tracked in
[issue #150](https://github.com/openshift-psap/inference-playbooks/issues/150).

## Benchmark handoff

Run the candidates sequentially on the assigned node, leaving the other node for
independent refreshes. Use the same checkpoint, selected engine, workload definition
and concurrency points. Capture health, errors, TTFT, inter-token latency, throughput
and memory through the supported benchmark harness and importer. Before a Forge
run, delete the smoke-test LLMInferenceService `glm-5-3-flash-h200-x8-mtp3` if it
exists and wait for the object and its pods to disappear. Scaling to zero leaves
the object behind, which Forge refuses to overwrite. Preserve the model PVC and
retained result PVCs. Use the existing evidence workflow to attach reviewed
results to each candidate PR before choosing a winner.
