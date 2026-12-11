# Nemotron 3.5 Super VL: TP2 on H200

This recipe targets the controller-managed vLLM runtime in RHOAI 3.6 and deploys
one LLMInferenceService on a single H200 node. The contributor runner requires
a pre-populated PVC for this service, so the RHOAI controller uses the mounted
model path as the positional `vllm serve` argument. `spec.model.name` remains the
FP8 Hugging Face model ID and supplies the requested API model name. The
service's `parallelism.tensor` is 2; the RHOAI controller supplies
`--tensor-parallel-size 2`, `--served-model-name` with that model ID, and port
8000. The recipe's `serving.args` preserves every other requested flag and value
in the original order. Its generated manifest explicitly mounts the prepared
PVC read-only at `/mnt/models`; the Hugging Face cache on that PVC holds the
pinned DSpark draft files for the offline-serving image. RHOAI also supplies an
ephemeral cache at `/models`, so the recipe points `HF_HUB_CACHE` to the PVC and
keeps `HF_HOME`/`HF_MODULES_CACHE` under writable `/tmp` for Transformers' code
cache.

## Prepare model storage

The contributor runner accepts one PVC-backed LLMInferenceService and does not
download model weights. Create the recipe's 500 GiB ReadWriteOnce claim and
populate its root with the files from
`RedHatAI/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-FP8`. Also place the pinned
DSpark snapshot in the standard Hugging Face cache under
`/mnt/models/.cache/huggingface/hub`; the service sets `HF_HUB_CACHE` there and
keeps the writable Hugging Face module cache under `/tmp/huggingface`. Hugging
Face offline mode stays enabled. This lets vLLM resolve the exact DSpark
repository and revision from the PVC without relying on network access during
startup. On Janus, use the
`lvms-vg-gpu` storage class when it is available; keep this claim isolated for
the run and do not reuse shared model PVCs. Use the namespace's `hf-token`
Secret for downloads; do not put token values in manifests or logs.

The command leaves the verifier model revision at the Hugging Face default
(`main`). For a PVC-backed service, the contributor runner records that declared
revision but cannot inspect the PVC files. Retain the resolved base-model commit
used to populate the claim with the run notes. The DSpark draft model is pinned
in the recipe to revision `6ae7c251d475a6fc2ec2066b28bbef0e69ce236c`.

## Workload coverage

`guidellm-8k1k` measures text prompts with 8K input and 1K output tokens. The
model also accepts images, but this workload does not exercise image or video
inputs. A `guidellm-smoke` run checks deployment and collection plumbing only;
it is not performance evidence.
