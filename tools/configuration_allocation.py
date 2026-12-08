"""Bounded replay of cited historical serving configuration, not runtime allocation."""
import hashlib
import re
import subprocess
from pathlib import Path

import yaml

from recipe_evidence import load_unique_yaml


QUALIFICATION = (
    "Configuration-derived GPU count — not runtime-observed or independently verified allocation. "
    "Snapshot integrity and arithmetic replayed; historical provenance and composite GPU/NIC "
    "semantics are maintainer-reviewed declarations when not established by available Git objects."
)
COMPOSITE = "composite.dra.io/gpu-nic-pair"


def _require(condition, message):
    if not condition:
        raise ValueError("gpu_allocation configuration: " + message)


def _positive(value):
    _require(type(value) is int and value > 0, "expected explicit positive integer")
    return value


def _quantity(value):
    _require(type(value) is int or isinstance(value, str), "invalid GPU quantity")
    _require(bool(re.fullmatch(r"[1-9][0-9]*", str(value))), "invalid GPU quantity")
    return int(value)


def _snapshot(directory, run, reference, revision, repo):
    _require(isinstance(reference, dict) and set(reference) == {"artifact", "git_path"},
             "invalid snapshot reference")
    relative = reference["git_path"]
    _require(isinstance(relative, str) and not Path(relative).is_absolute()
             and ".." not in Path(relative).parts and str(Path(relative)) == relative,
             "invalid Git path")
    artifacts = [a for a in run["artifacts"] if a.get("path") == reference["artifact"]]
    _require(len(artifacts) == 1, "snapshot must have exactly one artifact declaration")
    artifact = artifacts[0]
    path = (directory / reference["artifact"]).resolve()
    _require(not Path(reference["artifact"]).is_absolute()
             and path.is_relative_to(directory.resolve()), "snapshot escapes run")
    raw = path.read_bytes()
    _require(artifact.get("checksum") == "sha256:" + hashlib.sha256(raw).hexdigest(),
             "snapshot checksum mismatch")
    # Missing history permits declared provenance replay, never a mismatch fallback.
    available = subprocess.run(
        ["git", "cat-file", "-e", revision + "^{commit}"], cwd=repo,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False).returncode == 0
    if available:
        original = subprocess.run(["git", "show", revision + ":" + relative], cwd=repo,
                                  capture_output=True, check=False)
        _require(original.returncode == 0 and original.stdout == raw,
                 "snapshot differs from available Git revision/path")
    try:
        return load_unique_yaml(raw.decode())
    except yaml.YAMLError as exc:
        raise ValueError("gpu_allocation configuration: invalid or duplicate YAML") from exc


def derive_configuration_allocation(directory, run):
    """Return verified arithmetic and citations for the three supported shapes."""
    directory = Path(directory).resolve()
    source = run["gpu_allocation"]["source"]
    required = {"kind", "tested_revision", "platform", "recipe", "platform_override", "manifest"}
    _require(set(source) in (required, required | {"composite_semantics"}),
             "unexpected source fields")
    _require(source["kind"] == "tested-configuration" and run.get("evidence_source") == "forge-kpis",
             "requires a Forge tested configuration")
    revision = source["tested_revision"]
    _require(isinstance(revision, str) and re.fullmatch("[0-9a-f]{40}", revision)
             and revision == run.get("forge", {}).get("tested_revision"), "wrong tested revision")
    _require(source["platform"] == run.get("platform"), "wrong tested platform")
    # Layout is part of the repository benchmark contract.
    recipe_directory = directory.parent.parent
    repo = recipe_directory.parents[3]
    root = recipe_directory.relative_to(repo).as_posix()
    _require(source["recipe"]["git_path"] == root + "/recipe.yaml", "wrong recipe path")
    recipe = _snapshot(directory, run, source["recipe"], revision, repo)
    _require(recipe.get("recipe_id") == run["recipe_id"], "wrong recipe identity")
    platform = source["platform"]
    matches = [p for p in recipe.get("platforms", [])
               if p.get("stack") == platform["stack"] and p.get("version") == platform["version"]]
    _require(len(matches) == 1, "tested platform absent or ambiguous in historical recipe")
    selected = matches[0]
    _require(source["platform_override"]["git_path"] == root + "/" + selected["overrides"],
             "wrong platform override path")
    override = _snapshot(directory, run, source["platform_override"], revision, repo) or {}
    for binding in (recipe.get("serving", {}), override):
        _require(binding.get("image_visibility", "public") == "public" and not binding.get("image_env"),
                 "private image configuration is unsupported")
    manifest = _snapshot(directory, run, source["manifest"], revision, repo)
    kind = manifest.get("kind")
    filenames = {"Deployment": "deployment.yaml", "LeaderWorkerSet": "leaderworkerset.yaml",
                 "LLMInferenceService": "llminferenceservice.yaml"}
    _require(kind in filenames, "unsupported object kind")
    expected = root + "/manifests/" + platform["stack"] + "-" + platform["version"] + "/" + filenames[kind]
    _require(source["manifest"]["git_path"] == expected and not selected.get("pinned_manifest"),
             "wrong tested manifest path or unsupported pin")
    declared = recipe.get("deployment", {}).get("manifests", [])
    if declared:
        _require(any(root + "/" + m["path"] == expected and m.get("generated") is True
                     and m.get("kind") == kind for m in declared),
                 "manifest is not a declared generated input for the tested platform")
    _require((kind == "LLMInferenceService" and platform["stack"] == "rhoai")
             or (kind in ("Deployment", "LeaderWorkerSet") and platform["stack"] == "vllm"),
             "object kind does not match tested platform")
    spec = manifest["spec"]
    replicas = _positive(spec.get("replicas"))
    operands = [{"pointer": "/spec/replicas", "value": replicas}]
    support_operands = []
    composite = source.get("composite_semantics")
    resource = "nvidia.com/gpu"
    if composite:
        _require(kind == "LeaderWorkerSet" and set(composite) == {
            "resource", "gpus_per_unit", "qualification", "support"},
            "unsupported composite semantics")
        _require(composite["resource"] == COMPOSITE and composite["gpus_per_unit"] == 1
                 and type(composite["gpus_per_unit"]) is int
                 and composite["qualification"] == "maintainer-reviewed GPU/NIC pairing",
                 "composite mapping requires explicit reviewed one-GPU pairing")
        _require(composite["support"]["git_path"] == root + "/config/lws-patch.yaml",
                 "wrong composite support path")
        overlay = _snapshot(directory, run, composite["support"], revision, repo)
        _require(isinstance(overlay, list), "invalid composite support overlay")
        resource = COMPOSITE

    def pod_gpus(pod, pointer):
        _require(not pod.get("initContainers") and not pod.get("resourceClaims"),
                 "unsupported pod allocation structure")
        containers = pod.get("containers", [])
        _require(len(containers) == 1, "only single serving-container templates supported")
        resources = containers[0].get("resources", {})
        limits, requests = resources.get("limits", {}), resources.get("requests", {})
        _require(set(limits) <= {"cpu", "memory", "ephemeral-storage", resource}
                 and set(requests) <= {"cpu", "memory", "ephemeral-storage", resource},
                 "unsupported resource allocation")
        count = _quantity(requests.get(resource))
        _require(_quantity(limits.get(resource)) == count, "GPU requests/limits mismatch")
        for field in ("requests", "limits"):
            operands.append({"pointer": pointer + "/containers/0/resources/" + field + "/"
                             + resource.replace("/", "~1"), "value": count})
        return count

    if kind == "Deployment":
        count = pod_gpus(spec["template"]["spec"], "/spec/template/spec")
        total, formula = replicas * count, f"{replicas} replicas × {count} GPUs"
    elif kind == "LLMInferenceService":
        _require(not any(spec.get(k) for k in ("worker", "prefill", "decode", "router"))
                 and set(spec.get("parallelism", {})) <= {"tensor"},
                 "unsupported LLMInferenceService topology")
        count = pod_gpus(spec["template"], "/spec/template")
        total, formula = replicas * count, f"{replicas} replicas × {count} GPUs"
    else:
        group = spec["leaderWorkerTemplate"]
        size = _positive(group.get("size"))
        _require(size >= 2, "unsupported leader-worker size")
        operands.append({"pointer": "/spec/leaderWorkerTemplate/size", "value": size})
        leader = pod_gpus(group["leaderTemplate"]["spec"], "/spec/leaderWorkerTemplate/leaderTemplate/spec")
        worker = pod_gpus(group["workerTemplate"]["spec"], "/spec/leaderWorkerTemplate/workerTemplate/spec")
        if composite:
            for role, count in (("leader", leader), ("worker", worker)):
                for field in ("requests", "limits"):
                    pointer = f"/spec/leaderWorkerTemplate/{role}Template/spec/containers/0/resources/{field}/composite.dra.io~1gpu-nic-pair"
                    patches = [p for p in overlay if p.get("path") == pointer and p.get("op") == "add"]
                    _require(len(patches) == 1 and _quantity(patches[0].get("value")) == count,
                             "composite support quantities do not match manifest")
                    support_operands.append({"pointer": f"/{overlay.index(patches[0])}/value",
                                             "value": count, "target_pointer": pointer})
        total = replicas * (leader + (size - 1) * worker)
        formula = f"{replicas} replicas × ({leader} leader GPUs + ({size} members − 1) × {worker} worker GPUs)"
    _require(total == run["gpu_allocation"]["total_gpus"], "total differs from replayed arithmetic")
    return {"total_gpus": total, "formula": formula, "operands": operands,
            "support_operands": support_operands}
