# RHOAI 3.6 refresh

Related: [model target #120](https://github.com/openshift-psap/inference-playbooks/issues/120),
[release overview #126](https://github.com/openshift-psap/inference-playbooks/issues/126).

This platform adds an LLMInferenceService for the existing single-node DP8/EP8,
MTP3 and HiSparse configuration. Serving flags, eight-H200 topology, CPU/memory
budgets and 192 GiB shared memory are retained. The standalone vLLM platform and
its benchmark records remain unchanged.

The platform override declares the public CUDA image and `0.31.0+rhaiv.5` engine
observed during the GLM-5.3-Flash RHOAI 3.6 RC2 smoke checks. The overlay pins that
same image. This is not final-GA attribution or validation of GLM-5.3 on this
runtime. Existing benchmark evidence applies to standalone vLLM, not RHOAI 3.6.

## Deployment

- Install RHOAI 3.6 with LLMInferenceService support and reserve one eight-H200
  node with at least 1500 GiB allocatable memory.
- Prepare namespace-local `model-pvc` with the pinned checkpoint's **model files
  at the PVC root**, rather than only a Hugging Face cache hierarchy. The RHOAI
  PVC initializer mounts these files at `/mnt/models`; verify revision and files
  before deployment. The standalone platform's cache layout is not sufficient.
- Provide the namespace's `hf-token` secret and registry pull credentials.
- Apply `manifests/rhoai-3.6/llminferenceservice.yaml` from this recipe directory.

The single-node controller preset translates tensor parallelism only, so the
renderer additionally passes DP size/local-size through `VLLM_ADDITIONAL_ARGS`.
All eight ranks run in one serving pod; no worker or multi-node DP is introduced.
The controller supplies its TLS-aware probe handler.

Before promotion, verify Ready status, actual image/engine, all eight DP/EP ranks,
MTP3, HiSparse/offloading and inference, then collect new exact-platform benchmark
evidence. Any required runtime flag changes need separate review.
