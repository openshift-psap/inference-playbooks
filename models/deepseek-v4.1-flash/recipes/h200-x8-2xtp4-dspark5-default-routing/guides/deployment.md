# DeepSeek V4.1 Flash: 2 × TP4 on H200 with default routing

This [day-zero recipe](../recipe.yaml) targets RHOAI 3.6 GA with vLLM 0.31.0.
The [generated LLMInferenceService](../manifests/rhoai-3.6/llminferenceservice.yaml)
uses the controller-selected runtime. Record the actual engine and image at test time.

Routing uses the installed controller defaults: this recipe does not declare
`spec.router` or select a specific load-balancing algorithm. Record the effective
routing policy at test time.

The [upstream H200 text-only DSpark recipe](https://recipes.vllm.ai/deepseek-ai/DeepSeek-V4.1-Flash.md?hardware=h200&features=tool_calling,reasoning,spec_decoding,text_only)
uses TP4 with host Engram offload. This candidate replicates that configuration twice.
The [1017 checkpoint](https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash-1017/tree/08c8657f02291e11b6f6b63e0e16014f8e748518)
stores dense weights in MXFP8 and routed experts in MXFP4. Use its native weights
and request FP8 KV explicitly. Leave sequence count and context length at engine
defaults; maximum usable context still needs verification.

## Prepare and verify

1. Prepare a KServe LocalModelNodeGroup on the intended eight-H200 SXM node.
   Create a LocalModelCache in that group with `spec.sourceModelUri` copied
   verbatim from `/spec/model/uri` in the [controller patch](../config/controller.yaml).
   Reserve at least 600 GiB of cache storage for the pinned checkpoint and wait for
   `NodeDownloaded` on the intended node. Alternatively, stage the same revision
   on a namespace PVC, change the overlay URI to `pvc://<claim>/<path>`, and rerender.
   Use this prepared-PVC path if the benchmark importer cannot resolve a pinned HF URI.
2. For simultaneous comparison, launch the TP8 candidate first and wait until its
   pod holds all eight GPUs on one node before launching this candidate. With both
   nodes cached, the two TP4 pods can then use the other node without a node pin.
   Verify both TP4 pods land on the same node; co-location is not guaranteed when
   both nodes have free GPUs. Allow pinned host memory for two independent copies
   of the Engram tables.
    Allow 64 allocatable CPUs and 768 GiB allocatable host memory across the serving
   pods plus system overhead. These are initial sizing requests, not measured peaks.
3. Apply the generated manifest in the serving namespace. Check placement, GPU
   counts, startup logs for the resolved cache format and DSpark, then exercise
   text chat, reasoning and automatic tool calls. Image inputs are disabled.
4. Compare GuideLLM 8k/1k and AIPerf AgentX 128K on the same hardware and traffic,
   holding reasoning and output budgets fixed. Record p95 TTFT and inter-token
   latency, output tokens/s per node, draft acceptance and host-memory peaks.
   No deployed result or GA compatibility claim is attached.
