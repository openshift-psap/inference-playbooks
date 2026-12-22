"""Historical configuration replay stays distinct from observed allocation."""
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
from configuration_allocation import derive_configuration_allocation
from gpu_allocation import validate_gpu_allocation
from historical_allocation import historical_catalog, historical_run, materialize


GEMMA = "forge-ccd5da6688354217b516728a799cd12b-aiperf"
FLASH = "forge-abde9cfe45c04aa2a4509e1960cd1b84-aiperf"
KIMI = "forge-4537ff42bbeb4b0d986e3fc225f20fbf-aiperf"


def fixture(tmp_path, run_id=GEMMA):
    # A separate empty repository models shallow history without accidentally
    # finding the worktree's historical Git objects.
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    return historical_run(materialize(tmp_path), run_id)


def rewrite(directory, run, key, change):
    reference = run["gpu_allocation"]["source"][key]
    path = directory / reference["artifact"]
    value = yaml.safe_load(path.read_text())
    change(value)
    raw = yaml.safe_dump(value).encode()
    path.write_bytes(raw)
    next(a for a in run["artifacts"] if a.get("path") == reference["artifact"])["checksum"] = (
        "sha256:" + hashlib.sha256(raw).hexdigest())


@pytest.mark.parametrize("run_id,total", [
    (GEMMA, 1), ("forge-dbd3e8a1b75a4af28bdc89cfec5e054f-aiperf", 8), (FLASH, 8), (KIMI, 16),
])
def test_offline_snapshot_replay(tmp_path, run_id, total):
    directory, run = fixture(tmp_path, run_id)
    validate_gpu_allocation(directory, run)
    result = derive_configuration_allocation(directory, run)
    assert result["total_gpus"] == total
    assert result["operands"][0] == {"pointer": "/spec/replicas", "value": 1}


def test_checksum_and_available_git_mismatch_never_downgrade(tmp_path):
    directory, run = fixture(tmp_path)
    source = run["gpu_allocation"]["source"]
    # Own the available history: old PR SHAs need not exist in a fresh checkout,
    # even when all current branch history has been fetched.
    for key in ("recipe", "platform_override", "manifest"):
        reference = source[key]
        original = tmp_path / reference["git_path"]
        original.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(directory / reference["artifact"], original)
        subprocess.run(["git", "add", reference["git_path"]], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Allocation Test", "-c", "user.email=allocation@example.invalid",
         "-c", "commit.gpgsign=false", "commit", "-qm", "Historical configuration fixture"],
        cwd=tmp_path, check=True,
    )
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=tmp_path, text=True).strip()
    source["tested_revision"] = run["forge"]["tested_revision"] = revision
    validate_gpu_allocation(directory, run)

    path = directory / run["gpu_allocation"]["source"]["manifest"]["artifact"]
    path.write_bytes(path.read_bytes() + b"# changed\n")
    with pytest.raises(ValueError, match="checksum mismatch"):
        validate_gpu_allocation(directory, run)
    artifact = next(a for a in run["artifacts"] if a.get("path") == str(path.relative_to(directory)))
    artifact["checksum"] = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="differs from available Git"):
        validate_gpu_allocation(directory, run)


@pytest.mark.parametrize("change", [
    lambda s: s.update(tested_revision="a" * 40),
    lambda s: s.update(platform={"stack": "vllm", "version": "wrong"}),
    lambda s: s["manifest"].update(git_path="models/wrong/manifests/deployment.yaml"),
    lambda s: s["recipe"].update(git_path="models/wrong/recipe.yaml"),
    lambda s: s["platform_override"].update(git_path="platforms/wrong.yaml"),
    lambda s: s["manifest"].update(artifact="../outside.yaml"),
])
def test_wrong_source_binding_rejected(tmp_path, change):
    directory, run = fixture(tmp_path)
    change(run["gpu_allocation"]["source"])
    with pytest.raises((ValueError, OSError)):
        validate_gpu_allocation(directory, run)


def test_platform_must_exist_in_historical_recipe(tmp_path):
    directory, run = fixture(tmp_path)
    run["platform"]["version"] = "wrong"
    run["gpu_allocation"]["source"]["platform"]["version"] = "wrong"
    with pytest.raises(ValueError, match="platform absent"):
        validate_gpu_allocation(directory, run)


def test_arithmetic_replayed_not_entered(tmp_path):
    directory, run = fixture(tmp_path)
    rewrite(directory, run, "manifest", lambda m: m["spec"].update(replicas=3))
    with pytest.raises(ValueError, match="arithmetic"):
        validate_gpu_allocation(directory, run)
    run["gpu_allocation"]["total_gpus"] = 3
    validate_gpu_allocation(directory, run)


def test_leader_worker_arithmetic_and_semantics(tmp_path):
    directory, run = fixture(tmp_path, KIMI)
    rewrite(directory, run, "manifest", lambda m: m["spec"]["leaderWorkerTemplate"].update(size=3))
    run["gpu_allocation"]["total_gpus"] = 24
    validate_gpu_allocation(directory, run)
    run["gpu_allocation"]["source"]["composite_semantics"]["gpus_per_unit"] = 2
    with pytest.raises(ValueError, match="reviewed one-GPU"):
        validate_gpu_allocation(directory, run)


def test_composite_name_alone_is_not_semantics(tmp_path):
    directory, run = fixture(tmp_path, KIMI)
    del run["gpu_allocation"]["source"]["composite_semantics"]
    with pytest.raises(ValueError, match="unsupported resource"):
        validate_gpu_allocation(directory, run)


@pytest.mark.parametrize("change", [
    lambda m: m.update(kind="StatefulSet"),
    lambda m: m["spec"].update(replicas=True),
    lambda m: m["spec"]["template"]["spec"].update(initContainers=[{"name": "extra"}]),
    lambda m: m["spec"]["template"]["spec"]["containers"].append({"name": "extra"}),
    lambda m: m["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"].update({"nvidia.com/gpu": "2"}),
])
def test_unsupported_or_ambiguous_allocation_rejected(tmp_path, change):
    directory, run = fixture(tmp_path)
    rewrite(directory, run, "manifest", change)
    with pytest.raises(ValueError):
        validate_gpu_allocation(directory, run)


def test_separate_llmisvc_roles_rejected(tmp_path):
    directory, run = fixture(tmp_path, FLASH)
    rewrite(directory, run, "manifest", lambda m: m["spec"].update(prefill={"replicas": 2}))
    with pytest.raises(ValueError, match="unsupported LLMInferenceService topology"):
        validate_gpu_allocation(directory, run)


def test_historical_inventory_counts_eligibility_and_metric_pointers(tmp_path):
    catalog = historical_catalog({"entries": [], "comparison": {"runs": []}}, materialize(tmp_path))
    runs = catalog["comparison"]["runs"]
    expected = {"ccd5da6688354217b516728a799cd12b": 1, "dbd3e8a1b75a4af28bdc89cfec5e054f": 8,
                "ec1618e0f96e4719a2af4e9b23341ebe": 8, "abde9cfe45c04aa2a4509e1960cd1b84": 8,
                "4537ff42bbeb4b0d986e3fc225f20fbf": 16}
    from recipe_allocation import HISTORICAL_RUNS
    # This regression covers the reviewed historical backfill, not the growing
    # catalog. New imports may have different allocation proof or eligibility.
    expected_ids = set(HISTORICAL_RUNS) | {
        f"forge-{parent}-{harness}" for parent in expected for harness in ("aiperf", "guidellm")}
    entries = {entry["id"]: entry for entry in catalog["entries"]}
    assert {run["id"] for run in runs} == expected_ids
    assert len(runs) == len(expected_ids)
    assert all(r["tested"]["gpu_allocation"] is not None for r in runs)
    for run in runs:
        assert run["evidence_ref"] == {"entry_id": run["entry_ids"][0], "run_id": run["id"]}
        for entry_id in run["entry_ids"]:
            entry = entries[entry_id]
            assert entry["recipe_id"] == run["recipe_id"]
            assert [item["result"]["run_id"] for item in entry["evidence"]
                    if item["run"]["run_id"] == run["id"]] == [run["id"]]
        allocation = run["tested"]["gpu_allocation"]
        if run["id"].startswith("agentx-"):
            assert allocation["total_gpus"] == HISTORICAL_RUNS[run["id"]][1]
            assert allocation["kind"] == "recipe-derived"
            assert run["tested"]["recipe_revision"] is None
            assert run["eligibility"]["reasons"] == ["missing-approved-key"]
            continue
        assert allocation["total_gpus"] == expected[run["id"].split("-")[1]]
        assert allocation["kind"] == "configuration-derived"
        assert "not runtime-observed" in allocation["qualification"]
        assert allocation["source"]["tested_revision"] == run["tested"]["recipe_revision"]
        assert allocation["source"]["git_url"].endswith(allocation["source"]["git_path"])
        assert "pointer" not in allocation["source"]  # no invented total scalar
        assert run["eligibility"]["reasons"] == (
            ["missing-workload-key"] if run["id"] == "forge-dbd3e8a1b75a4af28bdc89cfec5e054f-aiperf" else [])
        result = json.loads((tmp_path / run["sources"]["result"]["path"]).read_text())
        for point in run["points"]:
            original = result
            for token in point["source"]["pointer"].strip("/").split("/"):
                original = original[int(token)] if isinstance(original, list) else original[token]
            for name, value in point["metrics"].items():
                assert original[name] == value
