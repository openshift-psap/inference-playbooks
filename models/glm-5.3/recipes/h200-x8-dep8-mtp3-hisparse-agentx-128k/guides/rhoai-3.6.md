# RHOAI 3.6 refresh

Related: [model target #120](https://github.com/openshift-psap/inference-playbooks/issues/120),
[release overview #126](https://github.com/openshift-psap/inference-playbooks/issues/126).

This platform adds an LLMInferenceService for the existing single-node DP8/EP8,
MTP3 and HiSparse configuration. Serving flags, topology and CPU/memory budgets
come from the [recipe](../recipe.yaml) (`serving`); shared memory is configured
in the [RHOAI overlay](../config/rhoai.yaml) (`dshm.emptyDir.sizeLimit`).
The standalone vLLM platform and its benchmark records remain unchanged.

The [platform override](../platforms/rhoai-3.6.yaml) declares the public CUDA image
and engine observed during the
[GLM-5.3-Flash RHOAI 3.6 RC2 smoke checks](https://github.com/openshift-psap/inference-playbooks/blob/718551fd032b98cfd7da15f75af0b320557e6946/docs/rhoai-36-rc2-refresh.md#smoke-acceptance-and-runtime-attribution).
The [overlay](../config/rhoai.yaml) pins that same image. These smoke observations
are not final-GA attribution or validation of GLM-5.3 on this runtime.
Existing [GuideLLM](../results/forge-ec1618e0f96e4719a2af4e9b23341ebe-guidellm/run.yaml)
and [AIPerf](../results/forge-ec1618e0f96e4719a2af4e9b23341ebe-aiperf/run.yaml)
benchmark evidence applies to standalone vLLM, not RHOAI 3.6.

## Deployment

- Install RHOAI 3.6 with LLMInferenceService support and reserve a node matching
  the [recipe's hardware profile](../../../../../hardware-profiles/coreweave-h200-sxm-8x-2tib-r1.yaml)
  with capacity for `serving.resources`, including the memory limit.
  Check effective container resources and shared-memory volume settings in the
  [RHOAI manifest](../manifests/rhoai-3.6/llminferenceservice.yaml).
- Prepare namespace-local `model-pvc` with the pinned checkpoint's **model files
  at the PVC root**, rather than only a Hugging Face cache hierarchy. The RHOAI
  PVC initializer mounts these files at `/mnt/models`; verify revision and files
  before deployment. The standalone platform's cache layout is not sufficient.
- Provide the namespace's `hf-token` secret and registry pull credentials.
- Apply the [RHOAI manifest](../manifests/rhoai-3.6/llminferenceservice.yaml)
  from this recipe directory.

The single-node controller preset translates tensor parallelism only, so the
renderer additionally passes DP size/local-size through `VLLM_ADDITIONAL_ARGS`.
All eight ranks run in one serving pod; no worker or multi-node DP is introduced.
The controller supplies its TLS-aware probe handler.

Before promotion, verify Ready status, actual image/engine, all eight DP/EP ranks,
MTP3, HiSparse/offloading and inference, then collect new exact-platform benchmark
evidence. Any required runtime flag changes need separate review.
