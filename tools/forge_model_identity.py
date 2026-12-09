"""Exact, declaration-based Forge KPI identity checks shared by intake and replay."""
import re
from pathlib import PurePosixPath


def compatible_model_declarations(tested, current, checkpoint):
    """Permit only new, explicitly separate quantizations of an unchanged model."""
    tested, current = dict(tested), dict(current)
    for model in (tested, current):
        model.pop('presentation', None)
    if tested == current:
        return True
    before = tested.pop('quantizations', [])
    after = current.pop('quantizations', [])
    if tested != current or not isinstance(before, list) or not isinstance(after, list):
        return False
    # Local paths cannot prove which declared repository is in use.
    if not isinstance(checkpoint, str) or not re.fullmatch(r'[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+', checkpoint):
        return False
    identities = {tested.get('huggingface_id')}
    names = set()
    for item in before:
        if not isinstance(item, dict) or not isinstance(item.get('name'), str) or item['name'] in names:
            return False
        names.add(item['name'])
        identities.add(item.get('huggingface_id'))
    if checkpoint not in identities:
        return False
    retained = []
    for item in after:
        if item in before:
            retained.append(item)
            continue
        if not isinstance(item, dict):
            return False
        name, identity = item.get('name'), item.get('huggingface_id')
        if (not isinstance(name, str) or not name or name in names or
                not isinstance(identity, str) or
                not re.fullmatch(r'[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+', identity) or
                identity in identities):
            return False
        names.add(name)
        identities.add(identity)
    return retained == before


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


def tested_model_identity(recipe, model):
    """Canonical serving identity; presentation and unrelated variants are not inputs."""
    try:
        checkpoint = checkpoint_identity(recipe, model)
    except ValueError:
        # An ambiguous local path cannot prove a particular declared variant.
        # Retain all candidates instead of guessing which checkpoint was loaded.
        checkpoint = None
    declaration = {key: model[key] for key in
                   ('model_id', 'huggingface_id', 'model_type', 'architectures') if key in model}
    variants = [
        {key: item[key] for key in ('name', 'huggingface_id') if key in item}
        for item in model.get('quantizations', [])
        if checkpoint is None or item.get('huggingface_id', model.get('huggingface_id')) == checkpoint
    ]
    declaration['quantizations'] = sorted(variants, key=lambda item: (item.get('name', ''), item.get('huggingface_id', '')))
    return {'serving_model': recipe['serving']['model'], 'declaration': declaration}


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
