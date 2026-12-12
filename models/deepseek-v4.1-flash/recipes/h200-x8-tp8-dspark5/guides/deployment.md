# DeepSeek V4.1 Flash: 1 × TP8 on H200

This [recipe](../recipe.yaml) has Forge benchmark validation on RHOAI 3.6.
Its intended engine target is vLLM 0.31.0; the tested engine version remains unresolved.
The [generated LLMInferenceService](../manifests/rhoai-3.6/llminferenceservice.yaml)
uses the controller-selected runtime. Record the actual engine and image at test time.

The [upstream H200 text-only DSpark recipe](https://recipes.vllm.ai/deepseek-ai/DeepSeek-V4.1-Flash.md?hardware=h200&features=tool_calling,reasoning,spec_decoding,text_only)
uses TP4 with host Engram offload. This candidate widens it to TP8 and keeps Engram on GPU.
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
2. One TP8 pod occupies the node. Leave Engram CPU offload disabled to keep the tables on GPU.
   Allow 32 allocatable CPUs and 768 GiB allocatable host memory across the serving
   pods plus system overhead. These are initial sizing requests, not measured peaks.
3. Apply the generated manifest in the serving namespace. Check placement, GPU
   counts, startup logs for the resolved cache format and DSpark, then exercise
   text chat, reasoning and automatic tool calls. Image inputs are disabled.
4. Compare GuideLLM 8k/1k and AIPerf AgentX 128K on the same hardware and traffic,
   holding reasoning and output budgets fixed. Record p95 TTFT and inter-token
   latency, output tokens/s per node, draft acceptance and host-memory peaks.
   Committed [GuideLLM results](../results/forge-e784cb5a89f34fca96ff677840719513-guidellm/run.yaml)
   and [AIPerf results](../results/forge-e784cb5a89f34fca96ff677840719513-aiperf/run.yaml)
   record the successful Forge execution from [PR #210](https://github.com/openshift-psap/inference-playbooks/pull/210#issuecomment-7545161997).
   Both workloads have full-sweep coverage. These measurements do not establish
   unmeasured resource peaks, DSpark acceptance, tool-calling correctness, or production readiness.
