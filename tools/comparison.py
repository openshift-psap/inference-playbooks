"""Canonical comparison adapter for already validated, recipe-referenced evidence.

Maintainer keys establish workload equivalence, not configuration fingerprints.
This module does not change ingestion replay or catalog badge requirements.
"""
import math


def metric_definitions():
    definitions = [
        ("output_tok_s", "Output throughput", "tokens/s", "measured"),
        ("total_tok_s", "Total throughput", "tokens/s", "measured"),
        ("rps", "Measured request throughput", "requests/s", "measured"),
        ("total_requests", "Total requests", "count", "count"),
        ("failed_requests", "Failed requests", "count", "count"),
        ("duration_seconds", "Duration", "s", "duration"),
        ("context_overflow_rate", "Context overflow rate", "fraction", "fraction"),
        ("failed_request_rate", "Failed request rate", "fraction", "fraction"),
        ("itl_ms", "ITL", "ms", "average (legacy)"),
    ]
    for family in ("ttft", "itl", "tpot"):
        for statistic in ("avg", "p50", "p90", "p95", "p99"):
            definitions.append((f"{family}_ms_{statistic}", family.upper(), "ms",
                                "average" if statistic == "avg" else statistic))
    return [dict(zip(("id", "label", "unit", "statistic"), definition))
            for definition in definitions]


def workload_identity(run):
    workload, harness = run.get("workload", {}), run.get("harness")
    key, source, issues = None, None, []
    if run.get("evidence_source") == "contributor-forge":
        if workload.get("harness") != harness:
            issues.append("harness-mismatch")
        else:
            key, source = workload.get("key"), "contributor-contract"
    elif run.get("evidence_source") == "forge-kpis":
        expected = [item for item in workload.get("expectations", {}).get("workloads", [])
                    if item.get("harness") == harness]
        tests = workload.get("tests", [])
        labels = {item["benchmark_key"] for item in tests
                  if item.get("benchmark_tool") == harness and item.get("benchmark_key")}
        if any(item.get("benchmark_tool") not in (None, harness) for item in tests):
            issues.append("harness-mismatch")
        if len(expected) > 1:
            issues.append("ambiguous-workload-key")
        elif expected:
            key, source = expected[0].get("key"), "expectation"
            if labels - {key}:
                issues.append("conflicting-workload-key")
        elif len(labels) == 1:
            key, source = next(iter(labels)), "test-label"
        elif len(labels) > 1:
            issues.append("conflicting-workload-key")
    else:
        issues.append("missing-approved-key")
    if not isinstance(key, str) or not key.strip():
        key = None
        if "missing-approved-key" not in issues:
            issues.append("missing-workload-key")
    if not harness:
        issues.append("missing-harness")
    return {"key": key, "harness": harness, "identity_source": source, "issues": issues}


def unsupported_load(value):
    """Reject explicit rate/mixed semantics; a profile's `rates` alone is not proof."""
    if not isinstance(value, dict):
        return False
    if any(value.get(key) is not None for key in ("request_rate", "target_rate", "rate_unit", "request_rate_target")):
        return True
    if any(value.get(key) not in (None, "concurrent", "concurrency")
           for key in ("load_mode", "load_kind")):
        return True
    load = value.get("load")
    if isinstance(load, dict) and (load.get("kind") != "concurrency" or unsupported_load(load)):
        return True
    return any(unsupported_load(item) for item in value.get("tests", []))


def comparison_run(model_id, item, artifacts):
    run, result = item["run"], item["result"]
    workload = workload_identity(run)
    reasons = list(workload["issues"])
    if result.get("harness", run.get("harness")) != run.get("harness"):
        reasons.append("harness-mismatch")
    points, seen = [], set()
    rows = [(row, f"/sweep/{index}") for index, row in enumerate(result.get("sweep", []))]
    # A named reference concurrency is the only supported summary-to-point binding.
    if not rows and result.get("reference_concurrency") is not None:
        rows = [({**result["metrics"], "concurrency": result["reference_concurrency"]}, "/metrics")]
    if unsupported_load(result) or unsupported_load(run.get("workload", {})):
        reasons.append("unsupported-load")
    for expected in run.get("workload", {}).get("expectations", {}).get("workloads", []):
        if expected.get("harness") == run.get("harness") and (
                unsupported_load(expected) or any(unsupported_load(invocation) for invocation in expected.get("invocations", []))):
            reasons.append("unsupported-load")
    known = {definition["id"] for definition in metric_definitions()}
    for row, pointer in rows:
        concurrency = row.get("concurrency")
        if unsupported_load(row):
            reasons.append("unsupported-load")
            continue
        if (type(concurrency) not in (int, float) or not math.isfinite(concurrency)
                or concurrency <= 0 or int(concurrency) != concurrency):
            reasons.append("invalid-load")
            continue
        concurrency = int(concurrency)
        if concurrency in seen:
            reasons.append("duplicate-load")
            continue
        seen.add(concurrency)
        metrics, issues = {}, []
        for name in sorted(known & row.keys()):
            value = row[name]
            if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):
                issues.append({"metric": name, "reason": "invalid-metric"})
                value = None
            metrics[name] = value
        points.append({"id": f'{run["run_id"]}:concurrency:{concurrency}',
                       "load": {"kind": "concurrency", "concurrency": concurrency},
                       "metrics": metrics, "issues": issues,
                       "source": {"run_id": run["run_id"], "result_path": item["result_source"]["path"],
                                  "pointer": pointer}})
    if not points:
        reasons.append("missing-load")
    environment = run.get("environment", {})
    allocation = run.get("gpu_allocation")
    gpu_allocation = None
    if allocation and allocation["source"].get("kind") == "reviewed-recipe":
        from recipe_allocation import QUALIFICATION
        gpu_allocation = {
            "total_gpus": allocation["total_gpus"], "scope": allocation["scope"],
            "kind": "recipe-derived", "qualification": QUALIFICATION,
            "source": item["allocation_sources"]["manifest"],
            "supporting_sources": [item["allocation_sources"]["recipe"]],
            "derivation": item["allocation_derivation"],
            "record": {**item["source"], "pointer": "/gpu_allocation"},
        }
    elif allocation and allocation["source"].get("kind") == "tested-configuration":
        from configuration_allocation import QUALIFICATION
        from urllib.parse import quote
        source = allocation["source"]
        def snapshot_source(reference):
            artifact = next(value for value in artifacts if value.get("path") == reference["artifact"])
            return {**artifact["source"], "checksum": artifact["checksum"],
                    "git_path": reference["git_path"], "tested_revision": source["tested_revision"],
                    "git_url": "https://github.com/openshift-psap/inference-playbooks/blob/"
                    + source["tested_revision"] + "/" + quote(reference["git_path"], safe="/")}
        manifest_source = snapshot_source(source["manifest"])
        references = [source[key] for key in ("recipe", "platform_override")]
        if source.get("composite_semantics"):
            references.append(source["composite_semantics"]["support"])
        gpu_allocation = {
            "total_gpus": allocation["total_gpus"], "scope": allocation["scope"],
            "kind": "configuration-derived", "qualification": QUALIFICATION,
            "source": manifest_source, "supporting_sources": [snapshot_source(ref) for ref in references],
            "derivation": item["allocation_derivation"],
            "composite_semantics": source.get("composite_semantics"),
            "record": {**item["source"], "pointer": "/gpu_allocation"},
        }
    elif allocation:
        artifact = next(value for value in artifacts if value.get("path") == allocation["source"]["artifact"])
        gpu_allocation = {
            "total_gpus": allocation["total_gpus"], "scope": allocation["scope"],
            "qualification": "Declared deployment total with cited evidence; source integrity replayed, not independently verified allocation.",
            "source": {**artifact["source"], "pointer": allocation["source"]["pointer"],
                       "checksum": artifact["checksum"]},
            "record": {**item["source"], "pointer": "/gpu_allocation"},
        }
    return {
        "id": run["run_id"], "model_id": model_id, "recipe_id": run["recipe_id"], "entry_ids": [],
        "evidence_source": run.get("evidence_source"),
        "workload": {**workload, "recorded_profile": (
            run.get("workload", {}).get("profile") if run.get("evidence_source") == "local-aiperf" else None)},
        "tested": {"hardware_profile": run.get("hardware_profile"),
                   "gpu_allocation": gpu_allocation,
                   "hardware_profile_revision": run.get("hardware_profile_revision"),
                   "accelerator_key": result.get("accelerator_key"),
                   "model_revision": environment.get("model_revision"),
                   "recipe_revision": run.get("forge", {}).get("tested_revision"),
                   "image_qualification": "private pre-release image" if environment.get("image_visibility") == "private" else None},
        "completeness": result.get("completeness"),
        "points": sorted(points, key=lambda point: point["load"]["concurrency"]),
        "eligibility": {"eligible": not reasons, "reasons": sorted(set(reasons))},
        "sources": {"run": item["source"], "result": item["result_source"], "artifacts": artifacts},
        # Explicit reference into existing evidence avoids copying raw bodies again.
        "evidence_ref": None,
    }
