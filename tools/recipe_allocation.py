"""Replay a maintainer-accepted recipe-to-run GPU association, without a tested SHA."""
import hashlib
from pathlib import Path

from configuration_allocation import _positive, _quantity, _require
from recipe_evidence import load_unique_yaml, load_unique_yaml_all

QUALIFICATION = (
    "Recipe-derived GPU count; one-time historical recipe-to-run association accepted by maintainer. "
    "Not runtime-observed allocation or a historical tested configuration snapshot. "
    "Original development-image and unknown tested-revision qualifications remain unchanged."
)

HISTORICAL_RUNS = {
    "agentx-20261125-glm53-tp8-mtp3-aiperf":
        ("gb200-x8-tp8-mtp3-agentx-1m", 8),
    "agentx-20261128-glm53-dp2-tp4-dcp4-mtp3-aiperf":
        ("gb200-x8-dp2-tp4-dcp4-mtp3-agentx-1m", 8),
    "agentx-20261127-glm53-p1d1-pcp4-dcp4-dep8-mtp-aiperf":
        ("gb200-x16-p1d1-pcp4-dcp4-dp2-ep8-dep8-mtp1-mtp3-agentx-1m", 16),
    "agentx-20261128-glm53-p2d1-pcp4-dcp4-dep8-mtp-aiperf":
        ("gb200-x24-p2d1-pcp4-dcp4-dp2-ep8-dep8-mtp1-mtp3-agentx-1m", 24),
}


def derive_recipe_allocation(directory, run):
    directory = Path(directory).resolve()
    root = directory.parent.parent
    repo = root.parents[3]
    _require(run["run_id"] in HISTORICAL_RUNS, "recipe association is a four-run historical exception")
    recipe_name, accepted_total = HISTORICAL_RUNS[run["run_id"]]
    _require(root == repo / "models/glm-5.3/recipes" / recipe_name
             and run["recipe_id"] == "glm-5.3-" + recipe_name
             and run["gpu_allocation"]["total_gpus"] == accepted_total,
             "wrong historical recipe association or approved total")
    source = run["gpu_allocation"]["source"]
    _require(set(source) == {"kind", "association", "recipe", "manifest"}
             and source["kind"] == "reviewed-recipe"
             and source["association"] == "maintainer-accepted"
             and run.get("evidence_source") == "local-aiperf", "invalid reviewed recipe association")

    def read(reference):
        _require(set(reference) == {"path", "checksum"}, "invalid recipe source")
        path = (repo / reference["path"]).resolve()
        _require(not Path(reference["path"]).is_absolute() and path.is_relative_to(root),
                 "recipe source escapes owning recipe")
        raw = path.read_bytes()
        _require(reference["checksum"] == "sha256:" + hashlib.sha256(raw).hexdigest(),
                 "recipe source checksum mismatch")
        return path, raw.decode()

    path, text = read(source["recipe"])
    _require(path == root / "recipe.yaml", "wrong owning recipe")
    recipe = load_unique_yaml(text)
    _require(recipe["recipe_id"] == run["recipe_id"]
             and str((directory / "run.yaml").relative_to(root)) in recipe.get("benchmark_runs", []),
             "recipe does not reference this run")
    path, text = read(source["manifest"])
    _require(any(root / p.get("pinned_manifest", "") == path for p in recipe["platforms"]),
             "source is not the recipe's pinned manifest")
    # Only the existing manual recipes' ordinary NVIDIA resource bundles are
    # counted. No parallelism/profile-name inference or execution attribution.
    operands, terms = [], []

    def pod_count(pod, pointer):
        count = 0
        for index, container in enumerate(pod.get("containers", [])):
            resources = container.get("resources", {})
            requests, limits = resources.get("requests", {}), resources.get("limits", {})
            if "nvidia.com/gpu" not in requests and "nvidia.com/gpu" not in limits:
                continue
            value = _quantity(requests.get("nvidia.com/gpu"))
            _require(value == _quantity(limits.get("nvidia.com/gpu")), "GPU requests/limits mismatch")
            count += value
            for field in ("requests", "limits"):
                operands.append({"pointer": f"{pointer}/containers/{index}/resources/{field}/nvidia.com~1gpu",
                                 "value": value})
        return count

    total = 0
    for index, obj in enumerate(load_unique_yaml_all(text)):
        kind, spec = obj["kind"], obj.get("spec", {})
        pointer = f"/documents/{index}/spec"
        if kind == "LeaderWorkerSet":
            group = spec["leaderWorkerTemplate"]
            _require("leaderTemplate" not in group, "reviewed recipe supports shared LWS template only")
            members = _positive(group["size"])
            count = pod_count(group["workerTemplate"]["spec"], pointer + "/leaderWorkerTemplate/workerTemplate/spec")
            operands.append({"pointer": pointer + "/leaderWorkerTemplate/size", "value": members})
        elif kind == "Deployment":
            members = 1
            count = pod_count(spec["template"]["spec"], pointer + "/template/spec")
        else:
            continue
        if not count:
            continue
        replicas = _positive(spec["replicas"])
        operands.append({"pointer": pointer + "/replicas", "value": replicas})
        total += replicas * members * count
        terms.append(f"{obj['metadata']['name']}: {replicas} replicas × {members} members × {count} GPUs")
    _require(total > 0 and total == run["gpu_allocation"]["total_gpus"],
             "recipe total differs from replayed arithmetic")
    return {"total_gpus": total, "formula": " + ".join(terms), "operands": operands}
