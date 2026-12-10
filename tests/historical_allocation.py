"""Pinned allocation regression inputs, independent of replaceable recipe evidence."""
import copy
import json
from pathlib import Path

import yaml

from catalog import source_link
from comparison import comparison_run
from configuration_allocation import derive_configuration_allocation
from gpu_allocation import validate_gpu_allocation


FIXTURE = Path(__file__).parent / "fixtures/historical-allocation.json"


def materialize(root):
    snapshot = json.loads(FIXTURE.read_text())
    for relative, text in snapshot["files"].items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def historical_catalog(original, root):
    """Project real pinned inputs with current code; leave the live catalog alone."""
    catalog = copy.deepcopy(original)
    build = {"source_sha": json.loads(FIXTURE.read_text())["source_revision"], "dirty": False}
    historical = []
    for path in sorted(root.glob("models/*/recipes/*/results/*/run.yaml")):
        run = yaml.safe_load(path.read_text())
        result_path = path.parent / run["result"]
        validate_gpu_allocation(path.parent, run)
        evidence = {
            "run": run, "result": json.loads(result_path.read_text()),
            "source": source_link(root, path, build),
            "result_source": source_link(root, result_path, build),
            "run_body": path.read_text(), "result_body": result_path.read_text(),
            "allocation_derivation": derive_configuration_allocation(path.parent, run),
        }
        artifacts = [
            {**artifact, "source": (
                source_link(root, path.parent / artifact["path"], build)
                if artifact.get("path") else {"url": artifact.get("uri")})}
            for artifact in run["artifacts"]
        ]
        projected = comparison_run(path.relative_to(root).parts[1], evidence, artifacts)
        projected["entry_ids"] = [
            entry["id"] for entry in catalog["entries"]
            if entry["model_id"] == projected["model_id"] and entry["recipe_id"] == run["recipe_id"]
        ]
        projected["evidence_ref"] = {"entry_id": projected["entry_ids"][0], "run_id": run["run_id"]}
        historical.append(projected)
    ids = {run["id"] for run in historical}
    catalog["comparison"]["runs"] = [
        run for run in catalog["comparison"]["runs"] if run["id"] not in ids
    ] + historical
    return catalog
