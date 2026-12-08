"""Exact, declaration-based Forge KPI identity checks shared by intake and replay."""
from pathlib import PurePosixPath


def kpi_labels(test):
    if not isinstance(test, dict):
        raise ValueError('KPI test must be a mapping')
    labels = test.get('labels', {})
    if not isinstance(labels, dict):
        raise ValueError('KPI labels must be a mapping')
    return labels


def checkpoint_identity(recipe, model):
    """Resolve local load paths only when the tested declarations are unambiguous."""
    checkpoint = recipe['serving']['model']
    if not (PurePosixPath(checkpoint).is_absolute() or checkpoint.startswith(('./', '../'))):
        return checkpoint
    candidates = {value for value in [
        model.get('huggingface_id'),
        *(item.get('huggingface_id') for item in model.get('quantizations', [])),
    ] if isinstance(value, str) and value}
    if len(candidates) != 1:
        raise ValueError('local serving path requires an unambiguous declared HF checkpoint')
    return candidates.pop()


def validate_model_identity(document, recipe, model):
    served_model = recipe['serving']['model']
    for test in document['tests']:
        labels = kpi_labels(test)
        if 'served_model' in labels:
            if labels['served_model'] != served_model:
                raise ValueError('KPI served model attribution disagrees with recipe')
            base = model.get('huggingface_id')
            if not isinstance(base, str) or not base or labels.get('model_name') != base:
                raise ValueError('KPI base model attribution disagrees with model declaration')
        elif (('model_name' in labels or 'quantization' in labels)
              and labels.get('model_name') != served_model
              and labels.get('model_name') != checkpoint_identity(recipe, model)):
            # Historical labels prove a checkpoint only when they match it exactly.
            # Unlabeled legacy tests retain the existing run-tag attribution policy.
            raise ValueError('KPI model attribution requires the exact served checkpoint')
        if 'quantization' not in labels:
            continue
        checkpoint = checkpoint_identity(recipe, model)
        quantization = labels['quantization']
        if not isinstance(quantization, str) or not quantization or not any(
                item.get('huggingface_id', model.get('huggingface_id')) == checkpoint
                and item.get('name') == quantization
                for item in model.get('quantizations', [])):
            raise ValueError('KPI quantization attribution disagrees with model declaration')
