# RHOAI 3.6 RC2: LLMInferenceService refresh runs

Operational notes for model/data refresh PRs, based on successful single-node
GLM-5.3-Flash smoke tests on 2026-11-29. The cluster was identified as RC2 by its
administrator; the operator CSV reported `3.6.0`, which alone does not distinguish
release candidates. These observations are not GA certification or benchmark evidence.

## Node assignment and storage

- Choose one GPU node for the comparison and pin every candidate to it with
  `spec.template.nodeSelector`. Leave the other node available for independent
  refreshes. This is placement, not an exclusive reservation.
- Check current node readiness and GPU allocations before each run. Execute
  candidates sequentially; delete each smoke-test LLMInferenceService and wait
  for it and its pods to disappear before starting the next. Scaling to zero
  leaves the object behind and blocks Forge's create-only serving deployment.
  Keep the model PVC and retained result PVCs.
- Use a model PVC local to the selected node. On the tested cluster,
  `lvms-vg-gpu` uses XFS and `WaitForFirstConsumer`; pin the initial copy Job
  with a node selector so provisioning occurs on the intended node. Do not use
  `nodeName` to bypass the scheduler for first-consumer provisioning.
- For an existing hostPath checkpoint, mount the source read-only in a copy Job
  and write to a fresh PVC directory. Verify all destination file sizes and
  SHA-256 hashes against the source manifest before serving. Preserve model
  identity/revision and the verification record. No GPU is needed for copying.
- The GLM checkpoint occupied approximately 306 GiB; its 400 GiB PVC is a tested
  sizing example, not a universal model-storage requirement. This local PVC
  cannot serve as the other node's model cache.

Keep actual cluster aliases, hostnames, credential values, and raw diagnostics
in the execution workspace rather than committed recipe files.

## Controller-managed image and model mount

Use `serving.kserve.io/v1alpha2` and container name `main`. Omit `image` so the
installed controller presets choose the CUDA runtime for an NVIDIA GPU workload.
Keep the controller's entrypoint and TLS-aware probes.

The following is a shape example; substitute the model, claim, node and resources.
It is not a replacement for the recipe renderer or a ready-to-apply manifest.

```yaml
apiVersion: serving.kserve.io/v1alpha2
kind: LLMInferenceService
metadata:
  name: model-refresh-smoke
  namespace: YOUR_NAMESPACE
spec:
  model:
    name: ORGANIZATION/MODEL
    uri: pvc://MODEL_CLAIM/CHECKPOINT_DIRECTORY
  storageInitializer:
    enabled: true
  replicas: 1
  parallelism:
    tensor: 8
  template:
    nodeSelector:
      kubernetes.io/hostname: YOUR_SELECTED_NODE
    containers:
      - name: main
        env:
          - name: VLLM_ADDITIONAL_ARGS
            value: '--max-model-len 32768 --max-num-seqs 32'
        resources:
          requests: {cpu: '32', memory: 384Gi, nvidia.com/gpu: '8'}
          limits: {cpu: '32', memory: 384Gi, nvidia.com/gpu: '8'}
        startupProbe:
          failureThreshold: 240
          periodSeconds: 10
        volumeMounts:
          - {name: dshm, mountPath: /dev/shm}
    volumes:
      - name: dshm
        emptyDir: {medium: Memory, sizeLimit: 4Gi}
```

Important findings from the failed and successful attempts:

1. **Enable storage initialization for the PVC URI.** On this controller,
   `storageInitializer.enabled: false` omitted the model PVC mount entirely.
   With it enabled, the generated main container mounted the URI's subdirectory
   read-only at `/mnt/models`. Check the generated Pod, not just API acceptance.
2. **Do not set `KSERVE_MODEL_ARGS`.** The controller rejects this reserved
   environment variable; use `spec.model.uri` to select the checkpoint.
3. Put model-specific flags in `VLLM_ADDITIONAL_ARGS`. Shell-quote each token,
   especially JSON arguments: the controller's command evaluates this string.
   The successful tests used Python `shlex.join` to construct it. Check resolved
   startup arguments in logs. Declare tensor parallelism via `spec.parallelism`.
4. Inherit the installed HTTP/TLS probe scheme. Change startup timing only when
   needed for compilation; do not replace HTTPS probes with HTTP. The tested
   candidates needed approximately 13–14 minutes to become Ready.
5. Use existing namespace-authorized pull credentials. Record the actual Pod
   service account and `imagePullSecrets` references; do not assume names transfer
   between namespaces. If using `HF_TOKEN`, confirm the referenced Secret key
   exists without displaying its value.

Check the current renderer against this working shape before opening a refresh
PR. In particular, do not assume its storage-initializer setting or JSON argument
quoting matches the controller contract. Fix authoritative recipe/template inputs
and regenerate; do not hand-edit renderer-owned manifests to hide drift.

## Smoke acceptance and runtime attribution

For each candidate, retain locally:

- source recipe revision/hash and the submitted LLMInferenceService;
- controller conditions, generated Pod, PVC mount/subPath, events and logs;
- selected serving image and Pod `imageID`, plus `importlib.metadata.version('vllm')`;
- readiness, a local health check, and a short completion with nonempty choices;
- cleanup confirmation and any precise failure reason.

If a private self-signed endpoint is checked from inside the Pod, scope any TLS
verification bypass to that loopback smoke request. It is not a client-access
or production TLS configuration recommendation. A local completion does not
validate external routing, tool calls, reasoning quality or sustained throughput.

The successful baseline TP8, TP8+MTP3, and TP8+MTP3+sparse FlashAttention tests
all selected the same image automatically and reported `0.31.0+rhaiv.5`.
Upgrading the operator or calling an installation RC2 does not establish that
the serving engine changed. Verify the selected runtime on every run.

Hold node, checkpoint, workload and runtime constant for candidate comparisons.
If controller defaults change between runs, rerun affected candidates under a
common runtime. Keep RC attribution and actual tested engine distinct from the
intended RHOAI platform and eventual GA runtime. Never infer an engine version
from a tag, operator version, or planned release mapping.

## Refresh PR and benchmark handoff

Create independently reviewable candidate PRs linked to the model tracking issue.
Keep them `day-zero` until qualifying evidence is committed; these manual smoke
checks do not promote maturity. Choose a winner using an agreed performance
objective and identical workload/concurrency coverage, not startup duration.

Use the [Forge ingestion workflow](forge-benchmark-ingestion.md) or the
[contributor workflow](contributor-benchmarks.md) for auditable benchmark evidence.
Import measurements rather than copying them into documentation by hand.

As checked on 2026-11-29, [Playbooks #135](https://github.com/openshift-psap/inference-playbooks/pull/135)
is merged, while its hosted companion [Forge #322](https://github.com/openshift-psap/forge/pull/322)
remains open. Check current main's `docs/private-images.md` and current runner/hub
support before private RC benchmarking. That explicit private-image binding
workflow is distinct from letting an LLMInferenceService select its default image;
do not assume default selection automatically supplies private-export handling.
Determine image visibility before publication and keep private identities and
raw diagnostics out of public PR artifacts. A merged tooling PR alone does not
prove live hub provisioning or credential readiness.
