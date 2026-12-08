"""Replay a recorded deployment-wide GPU total, never current recipe/inventory."""
import hashlib
import json
import re
from pathlib import Path


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("gpu_allocation source contains duplicate JSON keys")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError("gpu_allocation source contains nonfinite JSON")


def validate_gpu_allocation(directory, run):
    allocation = run.get("gpu_allocation")
    if "gpu_allocation" not in run:
        return
    if (not isinstance(allocation, dict)
            or set(allocation) != {"total_gpus", "scope", "source"}
            or type(allocation["total_gpus"]) is not int
            or allocation["total_gpus"] <= 0
            or allocation["scope"] != "deployment"):
        raise ValueError("gpu_allocation requires a positive integer deployment total")
    source = allocation["source"]
    if isinstance(source, dict) and source.get("kind") == "reviewed-recipe":
        from recipe_allocation import derive_recipe_allocation
        derive_recipe_allocation(directory, run)
        return
    if isinstance(source, dict) and source.get("kind") == "tested-configuration":
        from configuration_allocation import derive_configuration_allocation
        try:
            derive_configuration_allocation(directory, run)
        except (KeyError, TypeError, AttributeError, IndexError) as exc:
            raise ValueError("gpu_allocation configuration: malformed or unsupported source") from exc
        return
    if (not isinstance(source, dict) or set(source) != {"artifact", "pointer"}
            or not isinstance(source["artifact"], str) or not source["artifact"]
            or not isinstance(source["pointer"], str)
            or not re.fullmatch(r"(/([^~/]|~[01])*)+", source["pointer"])):
        raise ValueError("gpu_allocation requires an artifact and JSON pointer")
    artifacts = [item for item in run.get("artifacts", [])
                 if isinstance(item, dict) and item.get("path") == source["artifact"]]
    if len(artifacts) != 1 or not artifacts[0].get("checksum"):
        raise ValueError("gpu_allocation source must be a checksummed local run artifact")
    artifact = artifacts[0]
    if Path(source["artifact"]).is_absolute():
        raise ValueError("gpu_allocation source must be run-relative")
    path = (directory / source["artifact"]).resolve()
    if not path.is_relative_to(directory.resolve()):
        raise ValueError("gpu_allocation source escapes the run directory")
    raw = path.read_bytes()
    if "sha256:" + hashlib.sha256(raw).hexdigest() != artifact["checksum"]:
        raise ValueError("gpu_allocation source checksum mismatch")
    value = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    try:
        for token in source["pointer"].split("/")[1:]:
            token = token.replace("~1", "/").replace("~0", "~")
            if isinstance(value, list):
                if not re.fullmatch(r"0|[1-9][0-9]*", token):
                    raise KeyError(token)
                value = value[int(token)]
            else:
                value = value[token]
    except (KeyError, IndexError, TypeError):
        raise ValueError("gpu_allocation source pointer does not resolve") from None
    if type(value) is not int or value != allocation["total_gpus"]:
        raise ValueError("gpu_allocation total differs from recorded integer source")
