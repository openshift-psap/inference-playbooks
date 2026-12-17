import json
from pathlib import Path

import jsonschema
import pytest

REPO = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((REPO / "schema/benchmark-run.schema.json").read_text())


def run(**extra):
    return {"schema_version": 1, "run_id": "recipe-port-run", "recipe_id": "x", "deployment_scope": "single-node",
            "hardware_profile": "hardware-profiles/p.yaml", "hardware_profile_revision": 1,
            "harness": "guidellm", "result": "result.json", "artifacts": [{"type": "raw-output", "path": "raw.json"}], **extra}


def test_a_run_may_record_the_crucible_run_that_produced_it():
    jsonschema.validate(run(crucible={"run_id": "playbook_recipe-port_01a2-1797026302", "playbook": "recipe-port"}),
                        SCHEMA)


@pytest.mark.parametrize("block", [
    {"playbook": "recipe-port"},
    {"run_id": "r1", "playbook": "recipe-port", "url": "https://crucible.example/runs/r1"},
    {"run_id": "has space", "playbook": "recipe-port"},
    {"run_id": "r1\n", "playbook": "recipe-port"},
    {"run_id": "r1", "playbook": "recipe-port\n"},
])
def test_a_crucible_block_carries_exactly_a_run_id_and_playbook(block):
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(run(crucible=block), SCHEMA)
