"""Count explicit, fixed GPU resource reservations in supported final manifests.

This is configured allocation, never inventory or a parallelism estimate.
Unknown controller expansion and dynamic allocation are deliberately unsupported.
"""
import re


GPU_RESOURCES = {'nvidia': 'nvidia.com/gpu', 'amd': 'amd.com/gpu'}


def gpu_resource_for_profile(profile):
    accelerators = profile.get('accelerators', {}) if isinstance(profile, dict) else {}
    vendor = accelerators.get('vendor', 'nvidia') if isinstance(accelerators, dict) else 'nvidia'
    if not isinstance(vendor, str) or vendor.lower() not in GPU_RESOURCES:
        raise ValueError(f'unsupported GPU vendor in hardware profile: {vendor!r}')
    return GPU_RESOURCES[vendor.lower()]


class UnknownAllocation(ValueError):
    pass


def positive(value, label):
    if type(value) is not int or value < 1:
        raise UnknownAllocation(f'{label} must be an explicit positive integer')
    return value


def pod_gpus(pod):
    if not isinstance(pod, dict) or pod.get('resourceClaims'):
        raise UnknownAllocation('missing pod template or unsupported resource claims')
    if pod.get('initContainers'):
        raise UnknownAllocation('init-container scheduling is unsupported')
    containers = pod.get('containers')
    if not isinstance(containers, list) or not containers:
        raise UnknownAllocation('explicit containers required')
    total = 0
    for container in containers:
        if not isinstance(container, dict):
            raise UnknownAllocation('container object required')
        resources = container.get('resources', {})
        if not isinstance(resources, dict):
            raise UnknownAllocation('resource object required')
        if resources.get('claims'):
            raise UnknownAllocation('resource claims are unsupported')
        requests, limits = resources.get('requests', {}), resources.get('limits', {})
        if not isinstance(requests, dict) or not isinstance(limits, dict):
            raise UnknownAllocation('resource requests/limits objects required')
        keys = set(requests) | set(limits)
        if any(('gpu' in key.lower() or 'mig' in key.lower())
               and key not in {'nvidia.com/gpu', 'amd.com/gpu'} for key in keys):
            raise UnknownAllocation('unsupported GPU resource type')
        for key in ('nvidia.com/gpu', 'amd.com/gpu'):
            if key not in keys:
                continue
            value = limits.get(key, requests.get(key))
            if isinstance(value, str) and re.fullmatch(r'[1-9][0-9]*', value):
                value = int(value)
            value = positive(value, key)
            if key in requests and str(requests[key]) != str(value):
                raise UnknownAllocation('GPU request/limit mismatch')
            total += value
    return total


def deployment_total(documents):
    """Return total for explicit Deployment/LWS/single-pod LLMI topologies."""
    total, found = 0, False
    for document in documents:
        if not isinstance(document, dict):
            raise UnknownAllocation('manifest object required')
        kind, spec = document.get('kind'), document.get('spec', {})
        if kind in {'ConfigMap', 'PersistentVolumeClaim'}:
            continue
        if not isinstance(spec, dict):
            raise UnknownAllocation('explicit workload spec required')
        replicas = positive(spec.get('replicas', 1), 'replicas')
        if kind == 'Deployment' and document.get('apiVersion') == 'apps/v1':
            count = replicas * pod_gpus(spec.get('template', {}).get('spec'))
        elif kind == 'LeaderWorkerSet' and document.get('apiVersion') == 'leaderworkerset.x-k8s.io/v1':
            group = spec.get('leaderWorkerTemplate', {})
            size = positive(group.get('size'), 'leaderWorkerTemplate.size')
            worker = group.get('workerTemplate', {}).get('spec')
            leader = group.get('leaderTemplate', {}).get('spec', worker)
            count = replicas * (pod_gpus(leader) + (size - 1) * pod_gpus(worker))
        elif kind == 'LLMInferenceService' and document.get('apiVersion') == 'serving.kserve.io/v1alpha2':
            if ('scaling' in spec or spec.get('worker') or spec.get('prefill') or spec.get('baseRefs')
                    or any(value != 1 for key, value in spec.get('parallelism', {}).items()
                           if key != 'tensor')):
                raise UnknownAllocation('LLMInferenceService controller-expanded topology is unsupported')
            count = replicas * pod_gpus(spec.get('template'))
        else:
            raise UnknownAllocation(f'unsupported allocation topology: {kind}')
        found = True
        total += count
    if not found or total < 1:
        raise UnknownAllocation('no explicit GPU serving allocation')
    return total


def declared_allocation(recipe, overrides):
    """Override replaces the declaration; absent declarations remain unknown."""
    deployment = recipe.get('deployment', {})
    if 'gpu_allocation' not in overrides and 'gpu_allocation' not in deployment:
        return None
    allocation = overrides.get('gpu_allocation', deployment.get('gpu_allocation'))
    if not isinstance(allocation, dict) or set(allocation) != {'total_gpus'}:
        raise ValueError('gpu_allocation requires only total_gpus')
    positive(allocation['total_gpus'], 'gpu_allocation.total_gpus')
    return allocation


def validate_declaration(recipe, overrides, documents):
    allocation = declared_allocation(recipe, overrides)
    if allocation is None:
        return
    declared = positive(allocation.get('total_gpus'), 'deployment.gpu_allocation.total_gpus')
    actual = deployment_total(documents)
    if declared != actual:
        raise ValueError(f'deployment.gpu_allocation.total_gpus {declared} differs from final manifest total {actual}')


def runtime_allocation(runtime):
    """Typed, public-safe evidence; unknown topologies yield no claimed total."""
    try:
        total = deployment_total([runtime['launch']])
        observations = {}
        for phase in ('pods_before', 'pods_after'):
            pods = runtime[phase]['items']
            counts = [pod_gpus(pod['spec']) for pod in pods]
            if not counts or sum(counts) != total:
                raise ValueError('runtime GPU allocation differs from configured deployment')
            observations[phase] = counts
    except UnknownAllocation:
        return None
    return {'deployment': {'total_gpus': total}, 'observations': observations}
