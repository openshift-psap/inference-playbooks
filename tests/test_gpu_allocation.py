"""GPU allocation schema, replay and catalog provenance are not inventory guesses."""
import copy
import hashlib
import json
import sys
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
from gpu_allocation import validate_gpu_allocation
from comparison import comparison_run
from test_comparison import evidence
from test_catalog import repo  # shared isolated repository fixture
from catalog import build_catalog
from validate import validate_benchmark_run


def allocation_fixture(tmp_path):
    raw = json.dumps({"deployment": {"total/gpus": 16}}).encode()
    (tmp_path / "allocation.json").write_bytes(raw)
    return {
        "gpu_allocation": {"total_gpus": 16, "scope": "deployment",
                           "source": {"artifact": "allocation.json", "pointer": "/deployment/total~1gpus"}},
        "artifacts": [{"path": "allocation.json", "checksum": "sha256:" + hashlib.sha256(raw).hexdigest()}],
    }


def test_recorded_total_and_catalog_provenance(tmp_path):
    run = allocation_fixture(tmp_path)
    validate_gpu_allocation(tmp_path, run)
    item = evidence()
    item["run"].update(run)
    artifacts = [{**a, "source": {"path": "results/" + a["path"]}} for a in run["artifacts"]]
    adapted = comparison_run("model", item, artifacts)["tested"]["gpu_allocation"]
    assert adapted["total_gpus"] == 16
    assert adapted["source"]["pointer"] == "/deployment/total~1gpus"
    assert adapted["source"]["checksum"] == run["artifacts"][0]["checksum"]
    assert adapted["record"] == {"path": "run.yaml", "pointer": "/gpu_allocation"}
    assert "not independently verified" in adapted["qualification"]


@pytest.mark.parametrize("mutation", [
    lambda r: r["gpu_allocation"].update(total_gpus=True),
    lambda r: r["gpu_allocation"].update(total_gpus=0),
    lambda r: r["gpu_allocation"].update(total_gpus=8),
    lambda r: r["gpu_allocation"].update(scope="host"),
    lambda r: r["gpu_allocation"]["source"].update(pointer="/missing"),
    lambda r: r["gpu_allocation"]["source"].update(pointer="/bad~escape"),
    lambda r: r["gpu_allocation"]["source"].update(artifact="../outside.json"),
    lambda r: r["artifacts"][0].update(checksum="sha256:" + "0" * 64),
    lambda r: r["artifacts"][0].pop("checksum"),
])
def test_invalid_allocation_fails_closed(tmp_path, mutation):
    run = allocation_fixture(tmp_path)
    mutation(run)
    with pytest.raises((ValueError, OSError)):
        validate_gpu_allocation(tmp_path, run)


def test_source_escape_and_symlink_rejected(tmp_path):
    directory = tmp_path / "run"
    directory.mkdir()
    run = allocation_fixture(directory)
    (tmp_path / "outside.json").write_text('{"count":16}')
    (directory / "linked.json").symlink_to(tmp_path / "outside.json")
    for name in ("../outside.json", "linked.json"):
        run["gpu_allocation"]["source"]["artifact"] = name
        run["artifacts"][0]["path"] = name
        with pytest.raises(ValueError, match="escapes"):
            validate_gpu_allocation(directory, run)


def test_unknown_allocation_does_not_borrow_inventory():
    item = evidence()
    item["run"]["environment"] = {"gpu_count": 8, "deployment_configuration": "TP8"}
    item["result"]["accelerator_key"] = "nvidia-h200-x8"
    before = copy.deepcopy(item)
    assert comparison_run("model", item, [])["tested"]["gpu_allocation"] is None
    assert item == before


@pytest.mark.parametrize("body,pointer", [
    ('{"n":16,"n":16}', "/n"),
    ('{"n":NaN}', "/n"),
    ('{"n":Infinity}', "/n"),
    ('{"n":true}', "/n"),
    ('{"n":16.0}', "/n"),
    ('{"n":"16"}', "/n"),
    ('{"n":null}', "/n"),
    ('{"n":[16]}', "/n/01"),
    ('{"n":[16]}', "/n/-1"),
    ('{"n":[16]}', "/n/-"),
    ('{"n":16}', "/n/child"),
])
def test_ambiguous_or_noninteger_json_sources(tmp_path, body, pointer):
    run = allocation_fixture(tmp_path)
    raw = body.encode()
    (tmp_path / "allocation.json").write_bytes(raw)
    run["artifacts"][0]["checksum"] = "sha256:" + hashlib.sha256(raw).hexdigest()
    run["gpu_allocation"]["source"]["pointer"] = pointer
    with pytest.raises(ValueError):
        validate_gpu_allocation(tmp_path, run)


def test_pointer_escape_array_and_empty_key(tmp_path):
    run = allocation_fixture(tmp_path)
    raw = b'{"a/b":{"~":[{"":16}]}}'
    (tmp_path / "allocation.json").write_bytes(raw)
    run["artifacts"][0]["checksum"] = "sha256:" + hashlib.sha256(raw).hexdigest()
    run["gpu_allocation"]["source"]["pointer"] = "/a~1b/~0/0/"
    validate_gpu_allocation(tmp_path, run)
    run["artifacts"].append(copy.deepcopy(run["artifacts"][0]))
    with pytest.raises(ValueError, match="checksummed"):
        validate_gpu_allocation(tmp_path, run)


@pytest.mark.parametrize("allocation", [
    None, {}, {"total_gpus": True, "scope": "deployment", "source": {"artifact": "a", "pointer": "/n"}},
    {"total_gpus": 0, "scope": "deployment", "source": {"artifact": "a", "pointer": "/n"}},
    {"total_gpus": -1, "scope": "deployment", "source": {"artifact": "a", "pointer": "/n"}},
    {"total_gpus": 1.5, "scope": "deployment", "source": {"artifact": "a", "pointer": "/n"}},
    {"total_gpus": 1, "scope": "inventory", "source": {"artifact": "a", "pointer": "/n"}},
    {"total_gpus": 1, "scope": "deployment", "source": {"artifact": "a", "pointer": "/n~2"}},
])
def test_schema_rejects_invalid_allocation(allocation):
    root = json.loads((REPO / "schema/benchmark-run.schema.json").read_text())
    schema = {**root["properties"]["gpu_allocation"], "$defs": root["$defs"]}
    assert list(Draft202012Validator(schema).iter_errors(allocation))


def test_catalog_and_validator_replay_allocation_not_independent_proof(repo):
    path = next(repo.glob("models/gemma-4/recipes/*/results/*/run.yaml"))
    run = yaml.safe_load(path.read_text())
    extra = allocation_fixture(path.parent)
    run["gpu_allocation"] = extra["gpu_allocation"]
    run["artifacts"].append({"type": "other", **extra["artifacts"][0]})
    path.write_text(yaml.safe_dump(run))
    errors, _ = validate_benchmark_run(repo, path, run)
    assert not errors
    record = next(r for r in build_catalog(repo)["comparison"]["runs"] if r["id"] == run["run_id"])
    assert record["tested"]["gpu_allocation"]["total_gpus"] == 16
    assert "not independently verified" in record["tested"]["gpu_allocation"]["qualification"]
    (path.parent / "allocation.json").write_text('{"deployment":{"total/gpus":8}}')
    errors, _ = validate_benchmark_run(repo, path, run)
    assert any("checksum mismatch" in error for error in errors)
    with pytest.raises(ValueError, match="checksum mismatch"):
        build_catalog(repo)
