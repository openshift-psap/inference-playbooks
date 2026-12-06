# RHOAI 3.6 H200 refresh

Related: [model target #124](https://github.com/openshift-psap/inference-playbooks/issues/124),
[release overview #126](https://github.com/openshift-psap/inference-playbooks/issues/126).

This adds an LLMInferenceService platform for the existing **two-node PP2 × TP8
(16 H200 GPUs total)** configuration. It preserves the serving flags, per-pod
resources and paired GPU/NIC requests, using controller-managed LocalModelCache
storage for the pinned checkpoint. The original
standalone vLLM platform and its benchmark records remain unchanged.

The [platform override](../platforms/rhoai-3.6.yaml) declares and pins the public
CUDA image and engine version observed during GLM-5.3-Flash RHOAI 3.6 RC2 smoke
checks, and links to the engine source. This does not establish
final-GA attribution or Kimi compatibility. Existing
[GuideLLM](../results/forge-4537ff42bbeb4b0d986e3fc225f20fbf-guidellm/run.yaml) and
[AIPerf](../results/forge-4537ff42bbeb4b0d986e3fc225f20fbf-aiperf/run.yaml)
evidence is for standalone vLLM; new RHOAI deployment, feature and benchmark
validation is pending.

## Install the PP prerequisite

RHOAI's inspected configuration exposes pipeline parallelism in the API but lacks
the built-in PP launch preset. Install `config/pp-worker-llmisvcconfig.yaml`
separately, following the existing GLM-5.2 prerequisite pattern. It is not part of
the generated serving manifest or Kustomize overlay.

Set these values to match the target controller's namespace and config naming
prefix (inspect its existing `config-llm-worker-data-parallel` object):

```sh
export CONTROLLER_NAMESPACE=redhat-ods-applications
export CONFIG_PREFIX=v3-6-0-kserve-
envsubst '${CONFIG_PREFIX} ${CONTROLLER_NAMESPACE}' \
  < config/pp-worker-llmisvcconfig.yaml | oc apply -f -
oc -n "$CONTROLLER_NAMESPACE" get llminferenceserviceconfig \
  "${CONFIG_PREFIX}config-llm-worker-pipeline-parallel"
```

Only substitute those two variables; the shell variables and Go template fields
inside the launch commands must remain intact. This conventionally named preset
is controller-wide for non-disaggregated PP, not restricted to this recipe.
Inspect any existing object before replacing it. It supplies launch commands and
TLS-aware leader probes; images and workload settings come from the service.
It is a temporary prerequisite, not shipped RHOAI PP support. Track
[ODH KServe #2059](https://github.com/opendatahub-io/kserve/pull/2059) for upstreaming.

## Deploy and validate

- Prepare a LocalModelCache on both target nodes with the exact source URI
  `hf://moonshotai/Kimi-K3:f831ab66814297da540d832a5235f8e904f29d06`,
  matching the [RHOAI overlay](../config/rhoai.yaml). Wait for both copies to be
  downloaded before serving. Allow at least 1.56 TB per node for the checkpoint,
  plus headroom and space for other cached models.
- The controller injects the cache-backed model volume and mount into both roles.
  Do not disable `storageInitializer`: that also bypasses cache-volume attachment.
  No manual model hostPath, fixed UID, or model PVC name is supplied in this
  platform. The standalone platform retains its existing hostPath configuration.
- Provide the per-role resources declared in the [recipe](../recipe.yaml)
  (`serving.resources`) and overridden by the [RHOAI overlay](../config/rhoai.yaml).
  Check the effective `spec.template` and `spec.worker` container `resources`,
  security context and volumes in the
  [RHOAI manifest](../manifests/rhoai-3.6/llminferenceservice.yaml).
  Retain the existing RoCE and admission prerequisites. OpenShift assigns the
  non-root UID; cached files must be readable by that UID.
- Provide registry pull credentials and any credentials required by cache download
  jobs. The serving containers do not reference an HF-token secret.
- Apply the [RHOAI manifest](../manifests/rhoai-3.6/llminferenceservice.yaml)
  from this recipe directory.
- Verify the controller selects the installed PP preset, launches leader rank 0
  and worker rank 1 with PP2/TP8, and both roles use the declared image. Check
  readiness, inference and existing feature/flag compatibility before benchmarking.

The preset uses vLLM native multi-node PP with a headless worker. Model files are
mounted read-only at `/mnt/models`; the existing API model name `/models/Kimi-K3`
is retained. New 3.6 flags or compatibility changes require separate review.
