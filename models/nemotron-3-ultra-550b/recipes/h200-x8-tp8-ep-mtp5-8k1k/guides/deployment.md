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

## Prepare the LocalModelCache

Enable KServe LocalModelCache and configure a LocalModelNodeGroup covering the
eligible H200 nodes. The cache source URI must exactly match `/spec/model/uri`
in the [RHOAI overlay](../config/controller.yaml), including the revision.

Create this cluster-scoped cache separately from the serving recipe, replacing
`workers` with the target LocalModelNodeGroup name:

```yaml
apiVersion: serving.kserve.io/v1alpha1
kind: LocalModelCache
metadata:
  name: nemotron-ultra-fp8-block-75b691c1
spec:
  sourceModelUri: hf://RedHatAI/NVIDIA-Nemotron-3-Ultra-550B-A55B-FP8-block:75b691c14f99b51a8018e62ffff43b2c36a4582e
  modelSize: 600Gi
  nodeGroups:
    - workers
```

The pinned repository contains approximately 525 GiB of files. The example
reserves 600 GiB per node; allow additional filesystem headroom and space for
other cached models. Wait for `status.nodeStatus` to report `NodeDownloaded`
on every intended serving node, with available copies matching the target count:

```sh
oc get localmodelcache nemotron-ultra-fp8-block-75b691c1 -o yaml
```

One cached eight-H200 node is sufficient for this single-replica recipe. Caching
on multiple eligible nodes permits placement on any of them; it does not increase
the serving replica count. Keep the checkpoint revision in subsequent evidence.

## Execution

- Use a RHOAI 3.6 RC2 cluster with LLMInferenceService support and one available
  eight-H200 node. No inter-node RDMA configuration is needed for this topology.
- The controller attaches the cache-backed PVC and model mount. Keep
  `storageInitializer.enabled: true`; disabling it bypasses artifact attachment.
  The recipe does not supply a model hostPath or a fixed model PVC name.
- Without a matching LocalModelCache, change `/spec/model/uri` in the overlay to
  `pvc://<prepared-pvc>/<model-path>` and regenerate. Pre-populate that PVC in the
  serving namespace with the same checkpoint revision.
- Provide runtime pull credentials and any credentials required by cache download
  jobs. The serving container does not reference an HF-token Secret.
- CPU and host-memory requests are initial sizing choices, not measurements.
  Verify capacity and loading-memory peaks before benchmarking.
- Follow the repository's [private-image workflow](../../../../../docs/private-images.md).
  `RHOAI_36_RC_IMAGE` is resolved only at execution. The committed manifest's
  `private.invalid` image is deliberately non-deployable; do not apply it directly.

Validate startup, ordinary chat, reasoning, tool calls, and MTP before collecting
GuideLLM results. Record the observed engine version and checkpoint provenance;
successful schema/render checks do not establish runtime compatibility.
