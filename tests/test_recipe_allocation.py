"""One-time manual-run mapping never becomes a future recipe fallback."""
import copy
import hashlib
import shutil
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
from gpu_allocation import validate_gpu_allocation
from recipe_allocation import HISTORICAL_RUNS, derive_recipe_allocation


def fixture(tmp_path):
    name, _ = next(iter(HISTORICAL_RUNS.values()))
    root = Path("models/glm-5.3/recipes") / name
    shutil.copytree(REPO / root, tmp_path / root)
    path = next((tmp_path / root).glob("results/*/run.yaml"))
    return path.parent, yaml.safe_load(path.read_text())


@pytest.mark.parametrize("run_id,association", HISTORICAL_RUNS.items())
def test_four_accepted_recipe_totals(run_id, association):
    name, total = association
    path = next((REPO / "models/glm-5.3/recipes" / name).glob("results/*/run.yaml"))
    run = yaml.safe_load(path.read_text())
    before = copy.deepcopy(run)
    validate_gpu_allocation(path.parent, run)
    replay = derive_recipe_allocation(path.parent, run)
    assert replay["total_gpus"] == total
    assert replay["operands"] and "/documents/" in replay["operands"][0]["pointer"]
    assert "forge" not in run
    assert run == before


def test_future_run_cannot_use_exception(tmp_path):
    directory, run = fixture(tmp_path)
    run["run_id"] = "agentx-future"
    with pytest.raises(ValueError, match="four-run historical exception"):
        validate_gpu_allocation(directory, run)


@pytest.mark.parametrize("mutation", [
    lambda r: r.update(evidence_source="contributor-forge"),
    lambda r: r["gpu_allocation"].update(total_gpus=4),
    lambda r: r["gpu_allocation"]["source"].update(association="inferred"),
    lambda r: r["gpu_allocation"]["source"].update(tested_revision="a" * 40),
    lambda r: r["gpu_allocation"]["source"]["recipe"].update(checksum="sha256:" + "0" * 64),
    lambda r: r["gpu_allocation"]["source"]["manifest"].update(path="../../outside"),
])
def test_wrong_association_or_source_rejected(tmp_path, mutation):
    directory, run = fixture(tmp_path)
    mutation(run)
    with pytest.raises(ValueError):
        validate_gpu_allocation(directory, run)


def test_changed_allocation_rejected_even_with_updated_checksum(tmp_path):
    directory, run = fixture(tmp_path)
    source = run["gpu_allocation"]["source"]["manifest"]
    manifest = tmp_path / source["path"]
    docs = list(yaml.safe_load_all(manifest.read_text()))
    lws = next(d for d in docs if d["kind"] == "LeaderWorkerSet")
    lws["spec"]["replicas"] = 2
    raw = yaml.safe_dump_all(docs).encode()
    manifest.write_bytes(raw)
    source["checksum"] = "sha256:" + hashlib.sha256(raw).hexdigest()
    with pytest.raises(ValueError, match="arithmetic"):
        validate_gpu_allocation(directory, run)
