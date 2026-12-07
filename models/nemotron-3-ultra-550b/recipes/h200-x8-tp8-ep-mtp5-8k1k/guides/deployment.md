# Nemotron Ultra FP8-block aggregated candidate

This day-zero candidate targets RHOAI 3.6 GA RC2 on one eight-H200 node.
[recipe.yaml](../recipe.yaml) owns the configuration; the
[LLMInferenceService](../manifests/rhoai-3.6/llminferenceservice.yaml) is generated.
GuideLLM 8k1k is the initial benchmark target, not evidence that the full context
limit has been tested. There are no benchmark results or RC2 compatibility claims.

## Source and adaptations

The source is the RedHatAI FP8-block checkpoint's
[deployment recipe](https://huggingface.co/RedHatAI/NVIDIA-Nemotron-3-Ultra-550B-A55B-FP8-block/blob/75b691c14f99b51a8018e62ffff43b2c36a4582e/README.md#deployment),
reviewed on 2026-12-07. This is a separate aggregated recipe, not a conversion
of PR #23's prefill/decode deployment or Dynamo's NVFP4 recipe.

The serving arguments preserve that source except:

- `--max-num-seqs` is deliberately omitted at the recipe owner's request.
  The runtime chooses its default; the recipe makes no concurrency claim.
- `nemotron_h_mtp` is expressed as `mtp`, the standard vLLM 0.31.0 spelling.
- Automatic tool choice and `qwen3_coder` are explicit, following the model-card
  metadata (the source launch example omits them).
- RHOAI owns the model mount, endpoint, and tensor-parallel configuration.

There are no additional KV-cache dtype, attention-backend, asynchronous
scheduling, or FlashInfer autotune overrides. FP16 Mamba state, FlashInfer
Mamba, stochastic rounding, expert parallelism, and MTP are intentional source
settings that still require testing together on RC2.

The recipe owner identifies RC2 as based on upstream vLLM 0.31.0. The engine
source links that public release; it is not an independent inspection of the
private runtime or a claim about downstream patch versions. The model card's
Git-based installation is unpinned, so its example alone does not establish
compatibility with this runtime.

## Preparation and execution

- Use a RHOAI 3.6 RC2 cluster with LLMInferenceService support and one available
  eight-H200 node. No inter-node RDMA configuration is needed for this topology.
- Pre-populate the PVC named in `deployment.storage.pvc` with the checkpoint
  files at its root. Use revision
  `75b691c14f99b51a8018e62ffff43b2c36a4582e` for initial reproduction and record
  the actual downloaded revision in subsequent evidence. This recipe does not
  create or download the PVC.
- Provide the `hf-token` Secret with key `HF_TOKEN`, as referenced by the
  generated template, and the required runtime pull credentials.
- CPU and host-memory requests are initial sizing choices, not measurements.
  Verify capacity and loading-memory peaks before benchmarking.
- Follow the repository's [private-image workflow](../../../../../docs/private-images.md).
  `RHOAI_36_RC_IMAGE` is resolved only at execution. The committed manifest's
  `private.invalid` image is deliberately non-deployable; do not apply it directly.

Validate startup, ordinary chat, reasoning, tool calls, and MTP before collecting
GuideLLM results. Record the observed engine version and checkpoint provenance;
successful schema/render checks do not establish runtime compatibility.
