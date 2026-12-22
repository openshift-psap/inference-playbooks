"""Pinned allocation regression inputs, independent of replaceable recipe evidence."""
import copy
import json
from pathlib import Path

import yaml

from catalog import evidence_attribution, source_link
from comparison import comparison_run
from configuration_allocation import derive_configuration_allocation
from gpu_allocation import validate_gpu_allocation
from recipe_allocation import derive_recipe_allocation
from render import merge_overrides


FIXTURE = Path(__file__).parent / "fixtures/historical-allocation.json"
SNAPSHOT = json.loads(FIXTURE.read_text())


def materialize(root):
    for relative, text in SNAPSHOT["files"].items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def historical_run(root, run_id):
    path = root / SNAPSHOT["runs"][run_id]
    run = yaml.safe_load(path.read_text())
    assert run["run_id"] == run_id
    return path.parent, run


def historical_catalog(original, root):
    """Project real pinned inputs with current code; leave the live catalog alone."""
    catalog = copy.deepcopy(original)
    build = {"source_sha": SNAPSHOT["source_revision"], "dirty": False}
    historical = []
    entries = {}
    for run_id in SNAPSHOT["runs"]:
        directory, run = historical_run(root, run_id)
        path = directory / "run.yaml"
        result_path = path.parent / run["result"]
        validate_gpu_allocation(path.parent, run)
        evidence = {
            "run": run, "result": json.loads(result_path.read_text()),
            "source": source_link(root, path, build),
            "result_source": source_link(root, result_path, build),
            "run_body": path.read_text(), "result_body": result_path.read_text(),
        }
        assert evidence["result"]["run_id"] == run_id
        source = run["gpu_allocation"]["source"]
        if source["kind"] == "reviewed-recipe":
            evidence["allocation_derivation"] = derive_recipe_allocation(directory, run)
            evidence["allocation_sources"] = {
                key: {**source_link(root, root / source[key]["path"], build),
                      "checksum": source[key]["checksum"]}
                for key in ("recipe", "manifest")
            }
        else:
            evidence["allocation_derivation"] = derive_configuration_allocation(directory, run)
        artifacts = [
            {**artifact, "source": (
                source_link(root, path.parent / artifact["path"], build)
                if artifact.get("path") else {"url": artifact.get("uri")})}
            for artifact in run["artifacts"]
        ]
        recipe_path = directory.parents[1] / "recipe.yaml"
        recipe = yaml.safe_load(recipe_path.read_text())
        assert recipe["recipe_id"] == run["recipe_id"]
        assert str(path.relative_to(recipe_path.parent)) in recipe["benchmark_runs"]
        projected = comparison_run(recipe["model_id"], evidence, artifacts)
        for platform in recipe["platforms"]:
            identity = [recipe["model_id"], recipe["recipe_id"], platform["stack"], platform["version"]]
            entry_id = json.dumps(identity, ensure_ascii=False, separators=(",", ":"))
            projected["entry_ids"].append(entry_id)
            if entry_id in entries:
                continue
            override = yaml.safe_load((recipe_path.parent / platform["overrides"]).read_text())
            entries[entry_id] = {
                "id": entry_id, "identity": identity, "model_id": recipe["model_id"],
                "recipe_id": recipe["recipe_id"], "source": source_link(root, recipe_path, build),
                "platform": {key: platform[key] for key in ("stack", "version")},
                "serving": merge_overrides(copy.deepcopy(recipe["serving"]), override),
                "evidence": [],
            }
        for entry_id in projected["entry_ids"]:
            entry = entries[entry_id]
            attribution = evidence_attribution(entry, evidence, set(projected["entry_ids"]))
            entry["evidence"].append({**evidence, "attribution": attribution})
            if projected["evidence_ref"] is None:
                projected["evidence_ref"] = {"entry_id": entry_id, "run_id": run_id}
                projected["tested"].update(platform=attribution["tested_platform"],
                                           engine=attribution["tested_engine"])
                projected["sources"]["tested_revision"] = attribution["tested_revision_source"]
        historical.append(projected)
    # A newer run can share a recipe/platform entry with the historical cohort.
    for entry in catalog["entries"]:
        if entry["id"] in entries:
            entries[entry["id"]]["evidence"].extend(
                item for item in entry["evidence"] if item["run"]["run_id"] not in SNAPSHOT["runs"])
        else:
            entries[entry["id"]] = entry
    catalog["entries"] = list(entries.values())
    catalog["comparison"]["runs"] = [
        run for run in catalog["comparison"]["runs"] if run["id"] not in SNAPSHOT["runs"]
    ] + historical
    return catalog
