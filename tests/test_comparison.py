"""Comparison does not infer identity, load, or historical configuration."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from comparison import comparison_run, workload_identity
from catalog import build_catalog

REPO = Path(__file__).resolve().parents[1]


def evidence():
    return {"run": {"run_id": "test", "recipe_id": "recipe", "harness": "guidellm",
                    "evidence_source": "forge-kpis", "hardware_profile_revision": 1,
                    "workload": {"tests": [{"benchmark_tool": "guidellm", "benchmark_key": "IP-8k/1k"}]}},
            "result": {"harness": "guidellm", "metrics": {"output_tok_s": 999},
                       "sweep": [{"concurrency": 1, "output_tok_s": 0, "tpot_ms_p50": None},
                                 {"concurrency": 4, "output_tok_s": 40}],
                       "reference_concurrency": 4, "completeness": "partial"},
            "source": {"path": "run.yaml"}, "result_source": {"path": "result.json"}}


def test_real_inventory_unique_and_associations_preserved():
    catalog = build_catalog(REPO)
    runs = catalog["comparison"]["runs"]
    referenced = {item["run"]["run_id"] for entry in catalog["entries"] for item in entry["evidence"]}
    assert len(runs) == len(referenced)
    assert [run["id"] for run in runs] == sorted(referenced)
    for run in runs:
        expected = [entry["id"] for entry in catalog["entries"]
                    if any(item["run"]["run_id"] == run["id"] for item in entry["evidence"])]
        assert run["entry_ids"] == expected
        entry = next(entry for entry in catalog["entries"] if entry["id"] == run["evidence_ref"]["entry_id"])
        item = next(item for item in entry["evidence"] if item["run"]["run_id"] == run["id"])
        assert run["tested"]["hardware_profile_revision"] == item["run"]["hardware_profile_revision"]
        assert run["tested"]["recipe_revision"] == item["run"].get("forge", {}).get("tested_revision")
        for artifact in run["sources"]["artifacts"]:
            if artifact.get("path"):
                assert artifact["source"]["path"].startswith(str(Path(item["source"]["path"]).parent))


def test_legacy_explicit_key_and_source_pointers():
    result = comparison_run("model", evidence(), [])
    assert result["workload"]["identity_source"] == "test-label"
    assert result["eligibility"]["eligible"]
    assert result["points"][0]["metrics"] == {"output_tok_s": 0, "tpot_ms_p50": None}
    assert result["points"][0]["source"]["pointer"] == "/sweep/0"
    assert result["points"][1]["metrics"]["output_tok_s"] == 40  # never 999 summary


def test_expectations_select_only_matching_harness_without_fingerprint():
    item = evidence()
    item["run"]["workload"]["expectations"] = {"workloads": [
        {"harness": "aiperf", "key": "agentx"}, {"harness": "guidellm", "key": "IP-8k/1k"}]}
    first = comparison_run("model", item, [])
    item["run"]["workload"]["expectations"]["forge_revision"] = "different"
    assert comparison_run("model", item, [])["workload"] == first["workload"]
    item["run"]["workload"]["tests"][0]["benchmark_key"] = "changed-key"
    assert "conflicting-workload-key" in comparison_run("model", item, [])["eligibility"]["reasons"]


@pytest.mark.parametrize("source,workload,reason", [
    ("forge-kpis", {"tests": [{"benchmark_tool": "aiperf", "concurrency": 32}]}, "missing-workload-key"),
    ("local-aiperf", {"profile": "IP-8k/1k"}, "missing-approved-key"),
    ("contributor-forge", {"key": "IP-8k/1k", "harness": "aiperf"}, "harness-mismatch"),
    ("forge-kpis", {"expectations": {"workloads": [
        {"harness": "guidellm", "key": "one"}, {"harness": "guidellm", "key": "two"}]}}, "ambiguous-workload-key"),
])
def test_invalid_identity_stays_discoverable(source, workload, reason):
    item = evidence()
    item["run"].update(evidence_source=source, workload=workload)
    result = comparison_run("model", item, [])
    assert not result["eligibility"]["eligible"]
    assert reason in result["eligibility"]["reasons"]
    assert result["points"]


def test_contributor_contract_key_supported():
    run = {"evidence_source": "contributor-forge", "harness": "guidellm",
           "workload": {"key": "ci-quick", "harness": "guidellm"}}
    assert workload_identity(run) == {"key": "ci-quick", "harness": "guidellm",
                                      "identity_source": "contributor-contract", "issues": []}


@pytest.mark.parametrize("mutation,reason", [
    (lambda item: item["result"]["sweep"].append({"concurrency": 1}), "duplicate-load"),
    (lambda item: item["result"]["sweep"][0].update(request_rate=5), "unsupported-load"),
    (lambda item: item["run"]["workload"].update(load_mode="request-rate"), "unsupported-load"),
    (lambda item: item["run"]["workload"]["tests"][0].update(request_rate=10), "unsupported-load"),
    (lambda item: item["result"]["sweep"][0].update(concurrency=1.5), "invalid-load"),
    (lambda item: item["result"].update(harness="aiperf"), "harness-mismatch"),
])
def test_load_rejections(mutation, reason):
    item = evidence()
    mutation(item)
    assert reason in comparison_run("model", item, [])["eligibility"]["reasons"]

@pytest.mark.parametrize("load", [True, "1", 0, -1, float("nan"), float("inf"), 1.5])
def test_invalid_numeric_concurrency(load):
    item = evidence()
    item["result"]["sweep"] = [{"concurrency": load}]
    assert "invalid-load" in comparison_run("model", item, [])["eligibility"]["reasons"]


def test_integral_float_concurrency_is_canonical_and_duplicates_detected():
    item = evidence()
    item["result"]["sweep"][0]["concurrency"] = 1.0
    run = comparison_run("model", item, [])
    assert run["eligibility"]["eligible"]
    assert run["points"][0]["id"] == "test:concurrency:1"
    assert type(run["points"][0]["load"]["concurrency"]) is int
    item["result"]["sweep"].append({"concurrency": 1})
    assert "duplicate-load" in comparison_run("model", item, [])["eligibility"]["reasons"]


def test_summary_requires_recorded_load_and_metrics_are_not_coerced():
    item = evidence()
    item["result"].pop("sweep")
    assert comparison_run("model", item, [])["points"][0]["source"]["pointer"] == "/metrics"
    item["result"].pop("reference_concurrency")
    assert comparison_run("model", item, [])["eligibility"]["reasons"] == ["missing-load"]
    item = evidence()
    item["result"]["sweep"][0].update(output_tok_s="7", itl_ms=float("inf"))
    result = comparison_run("model", item, [])
    assert len(result["points"][0]["issues"]) == 2
    json.dumps(result, allow_nan=False)
