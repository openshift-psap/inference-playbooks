#!/usr/bin/env python3
"""Container entry point: run pinned Forge locally and return data, never upload it."""
from __future__ import annotations

import argparse
import base64
import copy
from contextlib import chdir, contextmanager, nullcontext
import hashlib
import importlib.util
from ipaddress import ip_address
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import traceback
import uuid
from pathlib import Path
from urllib.parse import urlparse

import yaml

from contributor_bundle import (FORGE_REVISION, WORKLOADS, checksum, json_bytes, json_load, relative,
                                replay, shareable, validate_harness_invocation, validate_request, write_archive)
from recipe_evidence import load_unique_yaml, load_unique_yaml_all
from contributor_security import UIDAdmissionRejected, admit_manifest, check_runtime_uids
from monitor_contributor import Progress
from private_images import (request_binding, public_image, resolve_private, replace_serving_images,
                            sanitize_runtime, assert_no_private_tokens)


@contextmanager
def restricted_output(path):
    """Capture Python, logging handlers and inherited child-process descriptors."""
    sys.stdout.flush()
    sys.stderr.flush()
    saved = [os.dup(fd) for fd in (1, 2)]
    try:
        with path.open('w') as log:
            os.dup2(log.fileno(), 1)
            os.dup2(log.fileno(), 2)
            try:
                yield
            finally:
                sys.stdout.flush()
                sys.stderr.flush()
                log.flush()
    finally:
        for fd, original in zip((1, 2), saved):
            os.dup2(original, fd)
            os.close(original)


def oc(*args):
    # Credentials/cluster responses are never logged or added to the shareable bundle.
    return subprocess.run(['oc', *args], check=True, capture_output=True, timeout=60).stdout


def admission_probe(pod):
    result = subprocess.run(['oc', 'create', '--dry-run=server', '-n', pod['metadata']['namespace'],
                             '-f', '-', '-o', 'json'], input=json_bytes(pod), capture_output=True, timeout=60)
    if result.returncode:
        message = result.stderr.decode(errors='replace')
        if 'runAsUser' in message and re.search(r'Forbidden|Invalid|denied', message):
            raise UIDAdmissionRejected(message)
        raise ValueError('Pod server-side admission probe failed: ' + message)
    return json_load(result.stdout)


def standalone_overrides(request, namespace):
    return {
        'inference_playbooks.recipe': str(Path(request['recipe_path']).parent.relative_to('models')),
        'inference_playbooks.manifest_path': str(Path(request['manifest_path']).relative_to(Path(request['recipe_path']).parent)),
        'inference_playbooks.namespace': namespace,
        'inference_playbooks.workload': WORKLOADS[request['workload']]['key'],
        'caliper.export.backend.mlflow.enabled': False,
        'caliper.export.notifications.enabled': False,
        'caliper.postprocess.s3.import.enabled': False,
        'caliper.postprocess.s3.export.enabled': False,
        'caliper.postprocess.analyze.enabled': False,
        'caliper.postprocess.visualize.enabled': False,
        'caliper.postprocess.kpi.dashboard_csv.enabled': False,
        'caliper.postprocess.kpi.artifacts_to_ai_data.enabled': False,
        'agentic.enabled': False,
        # Prevent cluster-name discovery/preset application from affecting execution.
        'ci_job.cluster': 'portable-contributor',
    }


def preflight(request, inputs: Path, namespace: str, context: str, private: Path):
    if not re.fullmatch(r'[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?', namespace) or not context:
        raise ValueError('explicit Kubernetes namespace required')
    config = load_unique_yaml(oc('config', 'view', '--raw', '--flatten', '--minify', '--context', context).decode())
    if any(user.get('user', {}).get('exec') for user in config.get('users', [])):
        raise ValueError('use a self-contained kubeconfig without external exec credential plugins')
    config['contexts'][0]['context']['namespace'] = namespace
    target = private / 'kubeconfig'
    target.write_text(yaml.safe_dump(config))
    target.chmod(0o600)
    os.environ['KUBECONFIG'] = str(target)
    oc('get', 'namespace', namespace, '-o', 'name')
    manifest = [d for d in load_unique_yaml_all((inputs / request['manifest_path']).read_text()) if d]
    primary = next(d for d in manifest if d['kind'] in {'Deployment', 'LeaderWorkerSet', 'LLMInferenceService'})
    kind = primary['kind']
    resource = {'Deployment': 'deployments.apps', 'LeaderWorkerSet': 'leaderworkersets.leaderworkerset.x-k8s.io',
                'LLMInferenceService': 'llminferenceservices.serving.kserve.io'}[kind]
    oc('api-resources', '--api-group=' + resource.split('.', 1)[1], '-o', 'name')
    for item in (resource, 'services', 'pods', 'jobs.batch', 'persistentvolumeclaims'):
        for verb in ('get', 'list', 'create', 'delete'):
            if oc('auth', 'can-i', verb, item, '-n', namespace).strip() != b'yes':
                raise ValueError('missing required namespace permission')
    nodes = json_load(oc('get', 'nodes', '-o', 'json'))
    capacities = [int(node.get('status', {}).get('allocatable', {}).get('nvidia.com/gpu', 0))
                  for node in nodes['items'] if not node.get('spec', {}).get('unschedulable')]
    if not any(capacities):
        raise ValueError('no visible NVIDIA GPU capacity; custom DRA allocation is not yet supported')
    spec = primary['spec']
    if kind == 'Deployment':
        roles = [spec['template']['spec']] * spec.get('replicas', 1)
    elif kind == 'LeaderWorkerSet':
        templates = spec['leaderWorkerTemplate']
        roles = ([templates['leaderTemplate']['spec']] +
                 [templates['workerTemplate']['spec']] * (templates['size'] - 1)) * spec.get('replicas', 1)
    else:
        if 'prefill' in spec:
            raise ValueError('LLMInferenceService P/D is not supported')
        roles = ([spec['template']] + [spec.get('worker', spec['template'])] *
                 (spec.get('parallelism', {}).get('pipeline', 1) - 1)) * spec.get('replicas', 1)
    requirements = [sum(int(c.get('resources', {}).get('limits', {}).get('nvidia.com/gpu', 0))
                        for c in role.get('containers', [])) for role in roles]
    if not requirements or min(requirements) < 1:
        raise ValueError('explicit NVIDIA GPU limits required for every serving role')
    for required in sorted(requirements, reverse=True):
        index = next((i for i, capacity in enumerate(capacities) if capacity >= required), None)
        if index is None:
            raise ValueError('visible schedulable-node GPU capacity cannot fit the declared serving roles')
        capacities[index] -= required
    def references(value):
        if isinstance(value, dict):
            if 'persistentVolumeClaim' in value:
                claim = value['persistentVolumeClaim']['claimName']
                pvc = json_load(oc('get', 'pvc', claim, '-n', namespace, '-o', 'json'))
                if pvc.get('status', {}).get('phase') != 'Bound':
                    raise ValueError('required model PVC is not Bound')
            if 'secretKeyRef' in value:
                oc('get', 'secret', value['secretKeyRef']['name'], '-n', namespace, '-o', 'name')
            for child in value.values():
                references(child)
        elif isinstance(value, list):
            for child in value:
                references(child)
    references(primary)
    facts = []
    for node in nodes['items']:
        labels = node.get('metadata', {}).get('labels', {})
        facts.append({'gpu_count': node.get('status', {}).get('allocatable', {}).get('nvidia.com/gpu'),
                      'labels': {k: v for k, v in labels.items() if k in {
                          'nvidia.com/gpu.product', 'nvidia.com/gpu.memory', 'nvidia.com/cuda.driver.major',
                          'nvidia.com/cuda.runtime.major', 'kubernetes.io/arch'}},
                      'node_info': {k: v for k, v in node.get('status', {}).get('nodeInfo', {}).items()
                                    if k in {'kernelVersion', 'osImage', 'containerRuntimeVersion', 'kubeletVersion'}}})
    return {'visible_nodes': facts, 'qualification': 'Observed capacity, not exclusive reservation or topology proof.'}


def snapshot_transport(bundle, request, inputs: Path, files: dict, forge: Path):
    """Replace Git transport only, not Forge's source/submission equivalence checks.

    Packages contain reviewed checksummed snapshots, not a Git checkout. The
    importer independently binds their exact closure to the real tested commit.
    Never fall back to disk/Git/network for a path absent from that inventory.
    """
    inputs, forge = inputs.resolve(), forge.resolve()
    def revision(root):
        if Path(root).resolve() == inputs:
            return request['tested_revision']
        if Path(root).resolve() == forge:
            installed = (forge / 'REVISION').read_text().strip()
            if installed == request['forge_revision'] == FORGE_REVISION:
                return installed
        raise ValueError('snapshot revision lookup outside pinned inputs/Forge')

    def git_bytes(root, commit, path):
        if Path(root).resolve() != inputs or commit != request['tested_revision'] or path not in request['inputs']:
            raise ValueError('snapshot lookup outside the requested input inventory')
        raw = files['inputs/' + relative(path)]
        if checksum(raw) != request['inputs'][path]:
            raise ValueError('snapshot input checksum mismatch')
        return raw

    def artifact_paths(root, commit, folder):
        if Path(root).resolve() != inputs or commit != request['tested_revision']:
            raise ValueError('snapshot inventory lookup outside tested inputs')
        if folder != inputs / Path(request['manifest_path']).parent:
            raise ValueError('snapshot inventory lookup outside selected platform')
        return sorted(inputs / name for name in request['inputs']
                      if Path(name).parent == folder.relative_to(inputs) and Path(name).suffix in {'.yaml', '.yml'})

    bundle._revision, bundle._git_bytes, bundle._git_artifact_paths = revision, git_bytes, artifact_paths


def install_chunked_guidellm_result_transfer(benchmark_module):
    """Transfer large GuideLLM exports in verified chunks over ``oc exec``."""
    original_oc = benchmark_module.oc
    chunk_size = 512 * 1024
    compress_code = (
        "import gzip, hashlib, os, shutil, sys\n"
        "source, destination = sys.argv[1:3]\n"
        "with open(source, 'rb') as source_file, gzip.open(destination, 'wb') as output_file:\n"
        "    shutil.copyfileobj(source_file, output_file)\n"
        "digest = hashlib.sha256()\n"
        "with open(destination, 'rb') as compressed_file:\n"
        "    for block in iter(lambda: compressed_file.read(1048576), b''):\n"
        "        digest.update(block)\n"
        "print(os.path.getsize(destination), digest.hexdigest())\n"
    )
    read_chunk_code = (
        "import base64, sys\n"
        "path, offset, length = sys.argv[1:4]\n"
        "with open(path, 'rb') as source_file:\n"
        "    source_file.seek(int(offset))\n"
        "    sys.stdout.write(base64.b64encode(source_file.read(int(length))).decode('ascii'))\n"
    )

    def chunked_oc(*args, **kwargs):
        destination = kwargs.get('stdout_dest')
        if destination is None or kwargs.get('text', True) is not False or not args or args[0] != 'exec':
            return original_oc(*args, **kwargs)
        try:
            separator = args.index('--')
            remote_command = args[separator + 1:]
            if len(remote_command) != 3 or remote_command[:2] != ('gzip', '-c'):
                return original_oc(*args, **kwargs)
            if Path(remote_command[2]).parent != Path('/results') or not remote_command[2].endswith('.json'):
                return original_oc(*args, **kwargs)
            namespace_index = args.index('-n', 1, separator)
            namespace = args[namespace_index + 1]
            pod = args[namespace_index + 2]
        except (ValueError, IndexError):
            return original_oc(*args, **kwargs)

        container = None
        for index in range(namespace_index + 3, separator - 1):
            if args[index] in {'-c', '--container'}:
                container = args[index + 1]
                break
        prefix = ('exec', '-n', namespace, pod)
        if container:
            prefix += ('-c', container)
        prefix += ('--',)

        def remote(*command):
            return original_oc(
                *prefix,
                *command,
                check=False,
                log_stdout=False,
                log_stderr=False,
                timeout_seconds=300,
                text=True,
            )

        remote_archive = f'/tmp/inference-playbooks-result-{uuid.uuid4().hex}.gz'
        metadata = remote(
            'python3', '-c', compress_code, remote_command[2], remote_archive
        )
        if metadata.returncode != 0:
            return metadata
        try:
            size_text, remote_digest = metadata.stdout.strip().split()
            compressed_size = int(size_text)
        except (ValueError, AttributeError):
            raise RuntimeError('Could not read compressed GuideLLM result metadata') from None
        if compressed_size < 1 or not re.fullmatch(r'[0-9a-f]{64}', remote_digest):
            raise RuntimeError('Compressed GuideLLM result metadata is invalid')

        target = Path(destination)
        partial = target.with_name(target.name + '.partial')
        partial.unlink(missing_ok=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        try:
            with partial.open('wb') as output_file:
                for offset in range(0, compressed_size, chunk_size):
                    length = min(chunk_size, compressed_size - offset)
                    block = None
                    last_error = 'no response'
                    for attempt in range(4):
                        try:
                            result = remote(
                                'python3', '-c', read_chunk_code,
                                remote_archive, str(offset), str(length),
                            )
                        except subprocess.TimeoutExpired:
                            last_error = 'oc exec timed out'
                        else:
                            if result.returncode != 0:
                                detail = ' '.join(str(result.stderr or '').split())
                                detail = re.sub(r'(?i)\bBearer\s+\S+', 'Bearer [redacted]', detail)
                                detail = re.sub(
                                    r'(?i)\b(password|token|secret)(\s*[=:]\s*)\S+',
                                    r'\1\2[redacted]', detail,
                                )
                                last_error = f'oc exec exited {result.returncode}'
                                if detail:
                                    last_error += f': {detail[:240]}'
                            else:
                                try:
                                    candidate = base64.b64decode(result.stdout, validate=True)
                                except Exception as error:
                                    last_error = f'invalid base64 response ({type(error).__name__})'
                                else:
                                    if len(candidate) == length:
                                        block = candidate
                                        break
                                    last_error = f'received {len(candidate)} decoded bytes; expected {length}'
                        if attempt < 3:
                            time.sleep(1 << attempt)
                    if block is None:
                        raise RuntimeError(
                            f'Could not retrieve compressed GuideLLM result chunk at offset {offset} '
                            f'after 4 attempts: {last_error}'
                        )
                    output_file.write(block)
                    digest.update(block)
            if partial.stat().st_size != compressed_size or digest.hexdigest() != remote_digest:
                raise RuntimeError('Compressed GuideLLM result size or SHA-256 did not match')
            partial.replace(target)
        except Exception:
            partial.unlink(missing_ok=True)
            raise
        # Forge consumes only the return code here; its normal gzip and JSON
        # validation still checks the reconstructed file immediately afterward.
        return metadata

    benchmark_module.oc = chunked_oc


def instrument(phase, request, private: Path, runtime: dict, inputs: Path, files: dict, forge: Path, progress: Progress, *, actual_image=None):
    """Observe the existing Forge flow; retain its deployment/benchmark/finalizers."""
    original_write, original_workload = phase._write_launch_manifest, phase._run_workload
    original_status_endpoint = phase.wait_recipe._status_endpoint
    guidellm_host_aliases = []

    def status_endpoint(primary):
        status = primary.get('status', {})
        if primary.get('kind') == 'LLMInferenceService':
            metadata = primary.get('metadata', {})
            namespace, name = metadata.get('namespace'), metadata.get('name')
            suffix = f'/{namespace}/{name}' if namespace and name else None

            def is_internal_service_address(address):
                if not isinstance(address, dict) or address.get('name') != 'gateway-internal':
                    return False
                url = address.get('url')
                if not isinstance(url, str) or not suffix:
                    return False
                try:
                    return urlparse(url).path.rstrip('/').endswith(suffix)
                except ValueError:
                    return False

            internal_urls = list(dict.fromkeys(
                address['url']
                for address in (status.get('addresses') or [])
                if is_internal_service_address(address)
            ))
            if len(internal_urls) == 1:
                # Keep the public listener hostname for TLS SNI and HTTP routing,
                # but resolve it to the reported in-cluster gateway Service. The
                # internal status URL's host is not accepted by this Gateway.
                public_url = status.get('url')
                internal = urlparse(internal_urls[0])
                public = urlparse(public_url) if isinstance(public_url, str) else None
                service_match = re.fullmatch(
                    r'([a-z0-9](?:[-a-z0-9]*[a-z0-9])?)\.'
                    r'([a-z0-9](?:[-a-z0-9]*[a-z0-9])?)\.svc(?:\.cluster\.local)?',
                    internal.hostname or '',
                )
                if (public and public.scheme == 'https' and public.hostname
                        and public.port in (None, 443) and internal.scheme == 'https'
                        and internal.port in (None, 443) and service_match):
                    service_name, service_namespace = service_match.groups()
                    service = json_load(oc('get', 'service', service_name, '-n', service_namespace, '-o', 'json'))
                    gateway_ip = service.get('spec', {}).get('clusterIP')
                    gateway_ports = {item.get('port') for item in service.get('spec', {}).get('ports', [])}
                    if not gateway_ip or gateway_ip == 'None' or 443 not in gateway_ports:
                        raise ValueError('reported internal gateway Service has no ClusterIP HTTPS listener')
                    ip_address(gateway_ip)
                    guidellm_host_aliases[:] = [{'ip': gateway_ip, 'hostnames': [public.hostname]}]
                    status = {**status, 'address': {'url': public_url}}
                else:
                    # Retain the controller-reported internal URL if this
                    # cluster does not expose the paired public Gateway address.
                    guidellm_host_aliases.clear()
                    status = {**status, 'address': {'url': internal_urls[0]}}
                primary = {**primary, 'status': status}
            elif not internal_urls and not status.get('address') and status.get('url'):
                guidellm_host_aliases.clear()
                # Fall back to status.url only when no internal route is reported.
                status = {**status, 'address': {'url': status['url']}}
                primary = {**primary, 'status': status}
        return original_status_endpoint(primary)

    phase.wait_recipe._status_endpoint = status_endpoint
    from projects.inference_playbooks.orchestration import manifest_bundle
    snapshot_transport(manifest_bundle, request, inputs, files, forge)
    runtime['input_transport'] = 'checksummed-snapshot'
    selected = request_binding(request, files)
    if selected.get('image_visibility') == 'private':
        if actual_image is None:
            raise ValueError('private execution image must be resolved before instrumentation')
        class ContributorPrivateImage(phase.PrivateImage):
            @classmethod
            def load(cls, binding, *, public_images=()):
                if binding != selected:
                    raise ValueError('Forge private binding differs from the contributor request')
                return cls(binding, actual_image, public_images=public_images)

            def artifact_scope(self):
                # Forge artifacts remain restricted local diagnostics. The
                # contributor exporter below owns typed projection and scanning.
                return nullcontext()

        phase.PrivateImage = ContributorPrivateImage
    created_resources = []
    original_create = phase._create_checked_bundle
    def create(src, namespace, metadata, created, **kwargs):
        original_create(src, namespace, metadata, created, **kwargs)
        created_resources.extend(created)
    phase._create_checked_bundle = create

    def hf_secret():
        found = set()
        def visit(value):
            if isinstance(value, dict):
                if value.get('name') == 'HF_TOKEN':
                    reference = value.get('valueFrom', {}).get('secretKeyRef', {})
                    if reference.get('key') == 'HF_TOKEN' and reference.get('name'):
                        found.add(reference['name'])
                for child in value.values():
                    visit(child)
            elif isinstance(value, list):
                for child in value:
                    visit(child)
        visit(runtime.get('launch', {}))
        if len(found) > 1:
            raise ValueError('ambiguous HF token Secret reference')
        return next(iter(found), '')

    original_guidellm = phase.run_guidellm_benchmark.run
    original_guidellm_renderer = phase.run_guidellm_benchmark.render_guidellm_shared_volume_job_from_parts
    install_chunked_guidellm_result_transfer(phase.run_guidellm_benchmark)

    def guidellm_renderer(**kwargs):
        job = original_guidellm_renderer(**kwargs)
        endpoint_host = urlparse(kwargs.get('endpoint_url', '')).hostname
        aliases = [alias for alias in guidellm_host_aliases if endpoint_host in alias['hostnames']]
        if aliases:
            job['spec']['template']['spec']['hostAliases'] = aliases
        return job

    phase.run_guidellm_benchmark.render_guidellm_shared_volume_job_from_parts = guidellm_renderer

    def guidellm(**kwargs):
        definition = WORKLOADS[request['workload']]['definition']
        progress.update('benchmarking', detail=f'GuideLLM concurrency windows: {definition["rates"]}; {definition["max_seconds"]}s per window.')
        kwargs['hf_token_secret'] = hf_secret()
        runtime['harness_invocation'] = {key: value for key, value in kwargs.items()
                                          if key not in {'endpoint_url', 'namespace', 'name'}}
        validate_harness_invocation(request, runtime['harness_invocation'])
        return original_guidellm(**kwargs)
    phase.run_guidellm_benchmark.run = guidellm

    from projects.aiperf.toolbox.run_aiperf_benchmark import main as aiperf
    original_aiperf, original_job = aiperf.run, aiperf.build_job_manifest
    def aiperf_run(**kwargs):
        progress.update('benchmarking', detail=f'AIPerf concurrency: {kwargs.get("concurrency")}.')
        runtime['harness_invocation'] = {key: value for key, value in kwargs.items()
                                          if key not in {'endpoint_url', 'namespace', 'name'}}
        validate_harness_invocation(request, runtime['harness_invocation'])
        return original_aiperf(**kwargs)
    def aiperf_job(**kwargs):
        job = original_job(**kwargs)
        secret = hf_secret()
        if secret:
            job['spec']['template']['spec']['containers'][0].setdefault('env', []).append({
                'name': 'HF_TOKEN', 'valueFrom': {'secretKeyRef': {'name': secret, 'key': 'HF_TOKEN'}}})
        return job
    aiperf.run, aiperf.build_job_manifest = aiperf_run, aiperf_job

    def write(name, manifest):
        if manifest['kind'] in {'Deployment', 'LeaderWorkerSet', 'LLMInferenceService'}:
            progress.update('deploying')
            if selected.get('image_visibility') == 'private':
                manifest = replace_serving_images(manifest, public_image(selected), actual_image)
            runtime['uid_admission'] = admit_manifest(manifest, manifest['metadata']['namespace'], admission_probe,
                                                      allow_uid_omission=False)
            runtime['launch'] = copy.deepcopy(manifest)
            # Namespaces and provider/controller metadata do not prove performance.
            runtime['launch']['metadata'] = {'name': manifest['metadata']['name']}
        return original_write(name, manifest)

    def snapshot(namespace):
        launch = runtime['launch']
        primary = next(resource for resource in created_resources if resource['kind'] == launch['kind'])
        pods = {'items': phase.wait_recipe.owned_pods(namespace, primary['metadata']['uid'])}
        sanitized = []
        for pod in pods['items']:
            containers = [c for c in pod['spec']['containers'] if c['name'] in {'vllm', 'vllm-leader', 'vllm-worker', 'main'}]
            names = {c['name'] for c in containers}
            sanitized.append({'kind': 'Pod', 'spec': {'containers': containers,
                               'volumes': pod['spec'].get('volumes', []),
                               'securityContext': pod['spec'].get('securityContext', {}),
                               'serviceAccountName': pod['spec'].get('serviceAccountName', 'default')},
                              'status': {'containerStatuses': [
                                  {k: s[k] for k in ('name', 'ready', 'imageID') if k in s}
                                  for s in pod.get('status', {}).get('containerStatuses', []) if s['name'] in names]}})
        return {'kind': 'List', 'items': sanitized}

    def workload(*args, **kwargs):
        namespace = args[1] if args else kwargs['namespace']
        endpoint = args[0] if args else kwargs['endpoint_url']
        runtime['_private_endpoints'] = [endpoint, urlparse(endpoint).hostname]
        runtime['pods_before'] = snapshot(namespace)
        check_runtime_uids(runtime['pods_before'], runtime['uid_admission'])
        from contributor_bundle import runtime_identity
        recipe = load_unique_yaml(files['inputs/' + request['recipe_path']].decode())
        runtime_identity({**runtime, '_recipe': recipe, 'pods_after': runtime['pods_before']}, request)
        ready = sum(status.get('ready') is True for pod in runtime['pods_before']['items']
                    for status in pod['status']['containerStatuses'])
        progress.update('benchmarking', serving_ready_containers=ready)
        try:
            original_workload(*args, **kwargs)
            runtime['pods_after'] = snapshot(namespace)
            check_runtime_uids(runtime['pods_after'], runtime['uid_admission'])
        finally:
            progress.update('finalizing')

    phase._write_launch_manifest, phase._run_workload = write, workload
    workload = WORKLOADS[request['workload']]
    workloads = private / 'workloads.yaml'
    workloads.write_text(yaml.safe_dump({workload['key']: workload['definition']}))
    phase.RHAIIS_WORKLOADS = workloads
    config = load_unique_yaml(phase.RHAIIS_CONFIG.read_text())
    config['benchmarks'][workload['harness']]['image'] = request['harness_image']
    config_path = private / 'benchmark-config.yaml'
    config_path.write_text(yaml.safe_dump(config))
    phase.RHAIIS_CONFIG = config_path


def export_native(value, endpoints, paths=None, prefix=''):
    """Source-side export redaction, never alter numeric metrics or importer inputs.

    Original bytes remain in private diagnostics. Record every redacted field and
    both byte checksums so a sanitized export is never described as unmodified.
    """
    if paths is None:
        paths = []
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            path = prefix + '/' + key
            # GuideLLM emits backend.api_key even when unset. Never export it,
            # including null/empty values; keep the privacy guard unchanged.
            if key in {'hostname', 'ip_address', 'nodeName', 'api_key'}:
                paths.append(path)
                continue
            result[key] = export_native(item, endpoints, paths, path)
        return result
    if isinstance(value, list):
        return [export_native(item, endpoints, paths, prefix + '/' + str(i)) for i, item in enumerate(value)]
    if isinstance(value, str):
        for endpoint in endpoints:
            if endpoint and endpoint in value:
                value = value.replace(endpoint, '${ENDPOINT}')
                paths.append(prefix)
    return value


def execute(request, inputs: Path, output: Path, namespace: str, context: str, forge: Path, timeout: int):
    files = {'inputs/' + relative(name): (inputs / relative(name)).read_bytes() for name in request['inputs']}
    validate_request(request, files)
    selected = request_binding(request, files)
    private_image = resolve_private(selected, os.environ) if selected.get('image_visibility') == 'private' else None
    if (forge / 'REVISION').read_text().strip() != request['forge_revision'] or request['forge_revision'] != FORGE_REVISION:
        raise ValueError('runner contains a different Forge revision')
    # Fresh output required: retries are distinct attempts, never overwritten evidence.
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise ValueError('output directory must be empty')
    outcome, runtime = 'failed', {}
    artifacts = output / 'private-diagnostics'
    artifacts.mkdir(mode=0o700)
    progress = Progress(output, request)
    with tempfile.TemporaryDirectory(prefix='contributor-') as tmp:
        private = Path(tmp)
        try:
            runtime['environment'] = preflight(request, inputs, namespace, context, private)
            overrides = standalone_overrides(request, namespace)
            metadata = artifacts / '000__ci_metadata'
            metadata.mkdir()
            (metadata / 'variable_overrides.yaml').write_text(yaml.safe_dump(overrides))
            os.environ.update(ARTIFACT_DIR=str(artifacts), FORGE_FOREIGN_TESTING_REPO_PATH=str(inputs),
                              PYTHONPATH=str(forge), CLUSTERLESS_MODE='false')
            # Forge registers DSL tasks relative to cwd but looks them up relative
            # to FORGE_HOME. Match its launcher before importing any toolbox.
            with chdir(forge), (restricted_output(artifacts / 'forge-output.txt') if private_image else nullcontext()):
                sys.path.insert(0, str(forge))
                sys.path.insert(0, str(forge / 'projects/inference_playbooks/orchestration'))
                spec = importlib.util.spec_from_file_location('portable_forge_cli', forge / 'projects/inference_playbooks/orchestration/cli.py')
                cli = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(cli)
                instrument(cli.test_phase, request, private, runtime, inputs, files, forge, progress,
                           actual_image=private_image)
                def deadline(_signal, _frame):
                    raise TimeoutError('benchmark attempt deadline exceeded')
                signal.signal(signal.SIGALRM, deadline)
                signal.alarm(timeout)
                try:
                    cli.main.main(args=['test'], standalone_mode=False)
                    outcome = 'succeeded'
                except SystemExit as error:
                    if error.code not in (None, 0):
                        raise
                    outcome = 'succeeded'
        except KeyboardInterrupt:
            outcome = 'interrupted'
        except SystemExit as error:
            outcome = 'interrupted' if type(error).__name__ == 'SignalInterrupt' else 'failed'
        except Exception:
            # Exception text and Forge logs can contain private endpoints/credentials.
            outcome = 'failed'
            (artifacts / 'execution-error.txt').write_text(traceback.format_exc())
            print('Execution failed; inspect private-diagnostics locally, not for sharing.', file=sys.stderr)
        finally:
            signal.alarm(0)
        tokens = set()
        if outcome == 'succeeded':
            progress.update('collecting')
            try:
                kpis = list(artifacts.glob('*__postprocessing/kpis/kpis.json'))
                if len(kpis) != 1:
                    raise ValueError('missing or ambiguous current KPI artifact')
                files['kpis.json'] = kpis[0].read_bytes()
                runtime['command'] = 'python /opt/forge/projects/inference_playbooks/orchestration/cli.py test'
                files['result.json'] = json_bytes(replay(request, files))
                patterns = ('**/*__run_guidellm_benchmark/artifacts/results/benchmarks*.json',
                            '**/*__run_aiperf_benchmark/artifacts/aiperf/profile_export_aiperf.json')
                raw = sorted({p for pattern in patterns for p in artifacts.glob(pattern)})
                if not raw:
                    raise ValueError('native benchmark exports missing')
                endpoints = runtime.pop('_private_endpoints', [])
                from gpu_topology import runtime_allocation
                allocation = runtime_allocation(runtime)
                if allocation is not None:
                    files['allocation.json'] = json_bytes(allocation)
                tokens = set()
                if private_image:
                    from contributor_bundle import runtime_identity
                    recipe = load_unique_yaml(files['inputs/' + request['recipe_path']].decode())
                    runtime_identity({**runtime, '_recipe': recipe}, request)
                    (artifacts / 'runtime-private.json').write_bytes(json_bytes(runtime))
                    runtime, tokens = sanitize_runtime(
                        runtime, selected, private_image,
                        public_images=[request[key] for key in ('harness_image', 'runner_image') if key in request])
                runtime['native_exports'] = []
                for index, path in enumerate(raw):
                    original = path.read_bytes()
                    redactions = []
                    if private_image:
                        from public_metrics import project_native
                        value = project_native(original, WORKLOADS[request['workload']]['harness'])
                    else:
                        value = export_native(json_load(original), endpoints, redactions)
                    shareable(value)
                    name = f'raw/harness-{index}.json'
                    files[name] = json_bytes(value)
                    provenance = {'path': name, 'original_checksum': checksum(original),
                                  'export_checksum': checksum(files[name])}
                    if private_image:
                        provenance['projection'] = value['_public_evidence']
                    else:
                        provenance['redacted_fields'] = sorted(set(redactions))
                    runtime['native_exports'].append(provenance)
                shareable(runtime)
                files['runtime.json'] = json_bytes(runtime)
                assert_no_private_tokens(files, tokens)
            except Exception:
                outcome = 'collection-failed'
                (artifacts / 'collection-error.txt').write_text(traceback.format_exc())
                print('Evidence collection/privacy check failed; private diagnostics remain local.', file=sys.stderr)
        if outcome != 'succeeded':
            progress.update('finished', outcome=outcome)
            print(json.dumps({'outcome': outcome, 'bundle': None}))
            return 1
        archive = output / 'evidence.tar.gz'
        digest = write_archive(archive, request, outcome, files, private_tokens=tokens)
        progress.update('finished', outcome=outcome)
        print(json.dumps({'outcome': outcome, 'bundle': str(archive), 'checksum': digest}))
    return 0 if outcome == 'succeeded' else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--request', type=Path, default=Path('/inputs/request.json'))
    parser.add_argument('--inputs', type=Path, default=Path('/inputs/playbooks'))
    parser.add_argument('--output', type=Path, default=Path('/outputs'))
    parser.add_argument('--forge', type=Path, default=Path('/opt/forge'))
    parser.add_argument('--namespace', required=True)
    parser.add_argument('--context', required=True)
    parser.add_argument('--timeout', type=int, default=21600)
    args = parser.parse_args()
    if args.timeout < 1:
        parser.error('timeout must be positive')
    try:
        return execute(json_load(args.request.read_bytes()), args.inputs, args.output,
                       args.namespace, args.context, args.forge, args.timeout)
    except (ValueError, KeyError, OSError) as error:
        print(f'Cannot start contributor run: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
