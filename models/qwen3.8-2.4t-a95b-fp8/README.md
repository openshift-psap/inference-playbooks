# Qwen3.8-2.4T-A95B-FP8 — blocked RHOAI 3.6 draft

Tracks [#125](https://github.com/openshift-psap/inference-playbooks/issues/125), a
stretch goal under [#126](https://github.com/openshift-psap/inference-playbooks/issues/126).

The agreed baseline is **PP=2 × TP=8 on two nodes with eight H200 GPUs each**,
matching Kimi-K3's H200 hardware. The referenced hardware profile describes one
eight-GPU node; the two pipeline stages require 16 GPUs total. Per-node host
resource/device requests initially follow Kimi and are planning inputs, not
validated Qwen sizing. DP=8 with possible EP remains an unselected alternative.

## Capacity blocker

The public checkpoint revision is
`20eb193648df645e73f4572dbf53df50cb4d9fdd`.
Its [safetensors index](https://huggingface.co/Qwen/Qwen3.8-2.4T-A95B-FP8/blob/20eb193648df645e73f4572dbf53df50cb4d9fdd/model.safetensors.index.json)
reports `metadata.total_size: 2496066252544` bytes:

- **2.496 TB / 2,324.64 GiB of weight tensors**.
- **145.29 GiB per GPU** under an ideal even split across 16 GPUs.
- This already exceeds H200 capacity, before KV cache, activations, communication
  buffers or runtime overhead. Placement imbalance and replication can add more.

Consequently this FP8 checkpoint **does not fit fully GPU-resident on 2 × 8 H200**.
PP/TP or DP/EP rearrangement alone does not remove the aggregate capacity deficit.
CPU offloading, lower precision, or a larger-memory hardware target needs an
explicitly approved design. No such change is included in this draft.

The platform is marked `blocked: true`, so the renderer emits no deployment
manifest. Do not remove that marker until the capacity strategy, deployment
adaptation and runtime compatibility are resolved.

## Runtime and deployment follow-up

The initial engine declaration is the public CUDA image / `0.31.0+rhaiv.5`
observed during GLM-5.3-Flash RHOAI 3.6 RC2 smoke checks. It is neither final-GA
attribution nor proof of Qwen support. The pinned
[model config](https://huggingface.co/Qwen/Qwen3.8-2.4T-A95B-FP8/blob/20eb193648df645e73f4572dbf53df50cb4d9fdd/config.json)
declares `Qwen3_5MoeForCausalLM`; verify that architecture, FP8 and PP support in
the selected runtime before any launch. Follow the checkpoint's custom
[license](https://huggingface.co/Qwen/Qwen3.8-2.4T-A95B-FP8/blob/20eb193648df645e73f4572dbf53df50cb4d9fdd/LICENSE).

After capacity is resolved, reuse the separately installed PP-config approach
from [Kimi refresh #166](https://github.com/openshift-psap/inference-playbooks/pull/166).
Its prerequisite supplies PP launch wiring; a Qwen-specific storage/resource
overlay and checkpoint preparation must still be implemented. Installing that
config alone does not solve the memory blocker.

No model-specific parser, speculative decoding, EP, CPU offloading, scheduler
cap, GPU-memory-utilization or kernel tuning is selected. Prefix caching remains
at the runtime default. GuideLLM 8K/1K is the initial workload reference; no
benchmark or correctness evidence is claimed. The recipe remains day-zero.
