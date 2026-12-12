"""Synthetic tooling proof only; none of these metrics are model evidence."""
import copy
import hashlib
import io
import stat
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'tools'))

from contributor_bundle import (FORGE_REVISION, LEGACY_FORGE_REVISION, NAMESPACE_ONLY_FORGE_REVISIONS, checksum, json_bytes,
                                json_load, read_archive, relative, replay, shareable, validate_request, write_archive,
                                validate_harness_invocation)
from contributor_fixtures import build_source_repo, commit
from contributor_security import UIDAdmissionRejected, admit_manifest, check_runtime_uids, effective_uids
from import_contributor import import_bundle, upload_archive
from prepare_contributor import prepare
import prepare_contributor as preparation
import bootstrap_macos as macos_bootstrap
from recipe_evidence import load_unique_yaml
from run_contributor import execute, snapshot_transport, standalone_overrides
from validate import validate_benchmark_run


@pytest.fixture
def source(tmp_path):
    return build_source_repo(tmp_path)


@pytest.fixture
def evidence(source, tmp_path):
    repo, root, deployment = source
    request = prepare(repo, str((root / 'recipe.yaml').relative_to(repo)), 'vllm', 'v0.24.0',
                      'guidellm-8k1k', 'quay.io/example/runner@sha256:' + 'a' * 64,
                      'ghcr.io/vllm-project/guidellm@sha256:' + 'b' * 64, tmp_path / 'package')
    files = {'inputs/' + name: (repo / name).read_bytes() for name in request['inputs']}
    labels = {'benchmark_tool': 'guidellm', 'benchmark_key': 'IP-8k/1k',
              'model_name': 'example/model', 'served_model': 'example/model'}
    kpis = {'tests': [{'labels': labels, 'kpis': [
        {'kpi_id': 'playbooks_output_tok_per_sec', 'is_curve': True,
         'values': [[c, c * 10] for c in [1, 4, 16, 32, 64, 128]]}]}]}
    files['kpis.json'] = json_bytes(kpis)
    launch = copy.deepcopy(deployment)
    decisions = admit_manifest(launch, 'benchmark', copy.deepcopy)
    pods = {'kind': 'List', 'items': [{'kind': 'Pod', 'spec': copy.deepcopy(launch['spec']['template']['spec']),
            'status': {'containerStatuses': [{'name': 'vllm', 'ready': True, 'imageID': 'sha256:' + 'c' * 64}]}}]}
    files['runtime.json'] = json_bytes({'launch': launch, 'pods_before': pods, 'pods_after': pods,
                                      'harness_invocation': {'image': request['harness_image'], 'guidellm_args': [
                                          '--data=prompt_tokens=8000,output_tokens=1000',
                                          '--rate=1,4,16,32,64,128', '--max-seconds=300']},
                                      'uid_admission': decisions})
    files['result.json'] = json_bytes(replay(request, files))
    files['raw/harness-0.json'] = json_bytes({'synthetic_fixture': True, 'metrics': {'requests': 100}})
    runtime = json_load(files['runtime.json'])
    runtime['native_exports'] = [{'path': 'raw/harness-0.json',
                                 'original_checksum': checksum(files['raw/harness-0.json']),
                                 'export_checksum': checksum(files['raw/harness-0.json']), 'redacted_fields': []}]
    files['runtime.json'] = json_bytes(runtime)
    bundle = tmp_path / 'evidence.tar.gz'
    digest = write_archive(bundle, request, 'succeeded', files)
    return repo, root, request, files, bundle, digest


def test_prepare_is_pinned_scoped_and_portable(evidence, tmp_path):
    repo, root, request, files, bundle, digest = evidence
    assert request['forge_revision'] == '6a6165c63b480b58955b98d6a213716e4d92e87a'
    launcher = (tmp_path / 'package/run.sh').read_text()
    assert '--user "$(id -u):$(id -g)"' in launcher
    assert request['runner_image'] in launcher
    assert '--userns=keep-id' in launcher
    subprocess.run(['sh', '-n', str(tmp_path / 'package/run.sh')], check=True)
    subprocess.run(['sh', '-n', str(tmp_path / 'package/monitor.sh')], check=True)
    assert (tmp_path / 'package/monitor.py').read_bytes() == (REPO / 'tools/monitor_contributor.py').read_bytes()
    status = subprocess.run([str(tmp_path / 'package/monitor.sh'), str(tmp_path), '--watch'],
                            check=True, capture_output=True, text=True)
    assert 'Outcome: succeeded' in status.stdout
    assert 'AWS' not in launcher
    assert not (tmp_path / 'package/playbooks/.git').exists()
    assert read_archive(bundle, digest)[0]['request'] == request


def test_allocation_export_survives_import_and_offline_replay(evidence, tmp_path):
    from gpu_topology import runtime_allocation
    from import_contributor import replay_run
    repo, root, request, files, _, _ = evidence
    allocation = runtime_allocation(json_load(files['runtime.json']))
    assert allocation is not None
    files['allocation.json'] = json_bytes(allocation)
    bundle = tmp_path / 'allocation-evidence.tar.gz'
    digest = write_archive(bundle, request, 'succeeded', files)
    report = import_bundle(repo, bundle, digest, apply=True, reviewed=True)
    path = Path(report['destination']) / 'run.yaml'
    run = load_unique_yaml(path.read_text())
    assert run['gpu_allocation']['total_gpus'] == allocation['deployment']['total_gpus']
    assert (path.parent / 'allocation.json').read_bytes() == files['allocation.json']
    assert run['gpu_allocation']['source'] == {
        'artifact': 'allocation.json', 'pointer': '/deployment/total_gpus'}
    replay_run(repo, path, run)


def test_macos_runner_prepares_native_package(source, tmp_path, monkeypatch):
    repo, root, _ = source
    runner_sources = ('tools/prepare_contributor.py', 'tools/bootstrap_macos.py',
                      'benchmarks/runner/requirements.lock',
                      *(f'tools/{name}' for name in preparation.MACOS_RUNNER_MODULES))
    for name in runner_sources:
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((REPO / name).read_bytes())
    commit(repo)
    output = tmp_path / 'macos-package'
    monkeypatch.setattr(preparation, 'RELEASE_FILE', tmp_path / 'no-linux-release.json')
    harness_image = 'ghcr.io/vllm-project/guidellm@sha256:' + 'b' * 64
    arguments = ['prepare_contributor.py', str((root / 'recipe.yaml').relative_to(repo)),
                 '--repo', str(repo), '--stack', 'vllm', '--version', 'v0.24.0',
                 '--workload', 'guidellm-smoke', '--runner', 'macos-arm64', '--harness-image',
                 harness_image, '--output', str(output)]
    monkeypatch.setattr(sys, 'argv', arguments)
    assert preparation.main() == 0
    request = json_load((output / 'request.json').read_bytes())
    assert request['runner_mode'] == 'macos-arm64'
    assert 'runner_image' not in request
    assert (output / 'bootstrap_macos.py').read_bytes() == (REPO / 'tools/bootstrap_macos.py').read_bytes()
    launcher = (output / 'run.sh').read_text()
    assert 'python3.12' in launcher and 'bootstrap_macos.py' in launcher
    subprocess.run(['sh', '-n', str(output / 'run.sh')], check=True)
    assert (output / 'runner/requirements.lock').read_bytes() == (REPO / 'benchmarks/runner/requirements.lock').read_bytes()
    assert {path.name for path in (output / 'runner/tools').iterdir()} == set(preparation.MACOS_RUNNER_MODULES)

    (repo / 'tools/bootstrap_macos.py').write_text('uncommitted change\n')
    dirty_output = tmp_path / 'dirty-macos-package'
    with pytest.raises(ValueError, match='native runner input has uncommitted changes: tools/bootstrap_macos.py'):
        prepare(repo, str((root / 'recipe.yaml').relative_to(repo)), 'vllm', 'v0.24.0',
                'guidellm-smoke', None, harness_image, dirty_output, runner_mode='macos-arm64')
    assert not dirty_output.exists()


def test_macos_request_remains_importable(evidence, tmp_path):
    repo, _, request, files, _, _ = evidence
    native_request = copy.deepcopy(request)
    native_request.pop('runner_image')
    native_request['runner_mode'] = 'macos-arm64'
    validate_request(native_request, files)
    native_request['runner_image'] = request['runner_image']
    with pytest.raises(ValueError, match='unsupported request format'):
        validate_request(native_request, files)
    native_request.pop('runner_image')
    bundle = tmp_path / 'native-macos.tar.gz'
    digest = write_archive(bundle, native_request, 'succeeded', files)
    assert read_archive(bundle, digest)[0]['request'] == native_request
    assert import_bundle(repo, bundle, digest)['applied'] is False


def test_macos_bootstrap_rejects_other_platforms_and_bad_downloads(tmp_path, monkeypatch):
    monkeypatch.setattr(macos_bootstrap.sys, 'platform', 'linux')
    with pytest.raises(ValueError, match='Apple Silicon macOS and Python 3.12'):
        macos_bootstrap.check_platform()

    payload = b'fixed archive bytes'
    monkeypatch.setattr(macos_bootstrap.urllib.request, 'urlopen', lambda *_args, **_kwargs: io.BytesIO(payload))
    archive = tmp_path / 'valid.tar.gz'
    macos_bootstrap.download('https://example.test/archive', archive, hashlib.sha256(payload).hexdigest())
    assert archive.read_bytes() == payload
    invalid = tmp_path / 'invalid.tar.gz'
    with pytest.raises(ValueError, match='checksum mismatch'):
        macos_bootstrap.download('https://example.test/archive', invalid, '0' * 64)
    assert not invalid.exists()


def test_macos_runner_forwards_sighup_to_child(monkeypatch):
    handlers = {}
    forwarded = []

    class Child:
        def poll(self):
            return None

        def send_signal(self, signum):
            forwarded.append(signum)

        def wait(self):
            handlers[macos_bootstrap.signal.SIGHUP](macos_bootstrap.signal.SIGHUP, None)
            return 0

    def set_signal(signum, handler):
        previous = handlers.get(signum)
        handlers[signum] = handler
        return previous

    monkeypatch.setattr(macos_bootstrap.subprocess, 'Popen', lambda *_args, **_kwargs: Child())
    monkeypatch.setattr(macos_bootstrap.signal, 'signal', set_signal)

    assert macos_bootstrap.run_child(['runner'], {}) == 0
    assert forwarded == [macos_bootstrap.signal.SIGHUP]


def test_macos_bootstrap_isolates_kubeconfig_and_host_environment(tmp_path, monkeypatch):
    package = tmp_path / 'native package'
    (package / 'runner/tools').mkdir(parents=True)
    (package / 'playbooks').mkdir()
    bootstrap = package / 'bootstrap_macos.py'
    monkeypatch.setattr(macos_bootstrap, '__file__', str(bootstrap))
    monkeypatch.setattr(macos_bootstrap, 'check_platform', lambda: None)
    python, forge, oc = tmp_path / 'python', tmp_path / 'forge', tmp_path / 'oc'
    monkeypatch.setattr(macos_bootstrap, 'install_runtime', lambda _work, _runner: (python, forge, oc))
    for name in macos_bootstrap.PROXY_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('HTTPS_PROXY', 'http://proxy.example.test')
    monkeypatch.setenv('AWS_ACCESS_KEY_ID', 'must-not-be-forwarded')
    kubeconfig = tmp_path / 'selected.kubeconfig'
    kubeconfig.write_text('synthetic credentials')
    output = tmp_path / 'outputs'
    launched = {}

    def run_child(command, environment):
        launched.update(command=command, environment=environment)
        private = Path(environment['KUBECONFIG'])
        assert private.read_text() == 'synthetic credentials'
        assert stat.S_IMODE(private.stat().st_mode) == 0o400
        return 0

    monkeypatch.setattr(macos_bootstrap, 'run_child', run_child)
    assert macos_bootstrap.main([str(kubeconfig), 'context', 'benchmark', str(output)]) == 0
    assert stat.S_IMODE(output.stat().st_mode) == 0o700
    assert launched['command'][0] == str(python)
    assert launched['environment']['HTTPS_PROXY'] == 'http://proxy.example.test'
    assert 'AWS_ACCESS_KEY_ID' not in launched['environment']


def test_archive_is_reproducible(evidence, tmp_path):
    _, _, request, files, bundle, digest = evidence
    other = tmp_path / 'other.tar.gz'
    assert write_archive(other, request, 'succeeded', files) == digest
    assert other.read_bytes() == bundle.read_bytes()


def test_import_dry_run_apply_replay_idempotence(evidence):
    repo, root, request, files, bundle, digest = evidence
    before = (root / 'recipe.yaml').read_bytes()
    report = import_bundle(repo, bundle, digest)
    assert report['completeness'] == 'full-sweep'
    assert not (root / 'results').exists()
    assert (root / 'recipe.yaml').read_bytes() == before
    with pytest.raises(ValueError, match='--reviewed'):
        import_bundle(repo, bundle, digest, apply=True)
    report = import_bundle(repo, bundle, digest, apply=True, reviewed=True)
    assert report['applied'] and not report['maturity_changed']
    recipe = yaml.safe_load((root / 'recipe.yaml').read_text())
    assert recipe['maturity'] == 'contributed'
    assert (root / 'recipe.yaml').read_text().startswith('# retain authored comment')
    path = root / recipe['benchmark_runs'][0]
    run = yaml.safe_load(path.read_text())
    assert validate_benchmark_run(repo, path, run)[0] == []
    snapshot = {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}
    import_bundle(repo, bundle, digest, apply=True, reviewed=True)
    assert snapshot == {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}
    normalized = path.parent / 'result.json'
    result = json_load(normalized.read_bytes())
    result['metrics']['output_tok_s'] = 99999
    normalized.write_bytes(json_bytes(result))
    assert 'raw KPI replay' in str(validate_benchmark_run(repo, path, run)[0])


@pytest.mark.parametrize('change', ['model', 'manifest', 'profile', 'override', 'recipe'])
def test_changed_current_inputs_reject_before_writes(evidence, change):
    repo, root, _, _, bundle, digest = evidence
    targets = {'model': repo / 'models/test/model.yaml', 'manifest': root / 'manifests/vllm-v0.24.0/deployment.yaml',
               'profile': repo / 'hardware-profiles/test.yaml', 'override': root / 'platforms/vllm.yaml',
               'recipe': root / 'recipe.yaml'}
    target = targets[change]
    data = yaml.safe_load(target.read_text())
    data['unexpected_change'] = True
    target.write_text(yaml.safe_dump(data))
    with pytest.raises(ValueError):
        import_bundle(repo, bundle, digest, apply=True, reviewed=True)
    assert not (root / 'results').exists()


@pytest.mark.parametrize('change', ['image', 'not-ready', 'after-image', 'argv', 'launch', 'labels', 'result', 'platform', 'input', 'private'])
def test_tampered_evidence_rejects_before_writes(evidence, tmp_path, change):
    repo, root, request, files, _, _ = evidence
    runtime = json_load(files['runtime.json'])
    if change == 'image':
        runtime['pods_before']['items'][0]['spec']['containers'][0]['image'] = 'docker.io/example/wrong:v1'
    elif change == 'not-ready':
        runtime['pods_before']['items'][0]['status']['containerStatuses'][0]['ready'] = False
    elif change == 'after-image':
        runtime['pods_after']['items'][0]['status']['containerStatuses'][0]['imageID'] = 'sha256:' + 'd' * 64
    elif change == 'argv':
        runtime['pods_before']['items'][0]['spec']['containers'][0]['args'].append('--other')
    elif change == 'launch':
        runtime['launch']['spec']['replicas'] = 99
    elif change == 'labels':
        document = json_load(files['kpis.json'])
        document['tests'][0]['labels']['served_model'] = 'example/wrong'
        files['kpis.json'] = json_bytes(document)
    elif change == 'result':
        document = json_load(files['result.json'])
        document['metrics']['output_tok_s'] = 123
        files['result.json'] = json_bytes(document)
    elif change == 'platform':
        request['platform']['version'] = 'wrong'
    elif change == 'input':
        files['inputs/' + request['recipe_path']] = b'{}'
    elif change == 'private':
        files['raw/harness-0.json'] = b'{"authorization":"Bearer secret"}'
    files['runtime.json'] = json_bytes(runtime)
    bundle = tmp_path / 'tampered.tar.gz'
    digest = write_archive(bundle, request, 'succeeded', files)
    with pytest.raises((ValueError, KeyError)):
        import_bundle(repo, bundle, digest, apply=True, reviewed=True)
    assert not (root / 'results').exists()


@pytest.mark.parametrize('outcome', ['failed', 'interrupted', 'collection-failed'])
def test_diagnostic_outcomes_not_importable(evidence, tmp_path, outcome):
    repo, root, request, files, _, _ = evidence
    path = tmp_path / 'diagnostic.tar.gz'
    digest = write_archive(path, request, outcome, files)
    with pytest.raises(ValueError, match='diagnostic-only'):
        import_bundle(repo, path, digest, apply=True, reviewed=True)
    assert not (root / 'results').exists()


@pytest.mark.parametrize('name', ['../escape', '/absolute', 'a/../b', 'a//b', './a', 'a\\b', 'a\nb'])
def test_noncanonical_paths(name):
    with pytest.raises(ValueError, match='bundle path'):
        relative(name)


@pytest.mark.parametrize('mode', ['symlink', 'hardlink', 'device', 'executable', 'duplicate'])
def test_unsafe_archive_members(evidence, tmp_path, mode):
    _, _, _, _, _, _ = evidence
    path = tmp_path / 'unsafe.tar.gz'
    with tarfile.open(path, 'w:gz') as archive:
        info = tarfile.TarInfo('evil.json')
        info.mode = 0o600
        if mode == 'symlink':
            info.type, info.linkname = tarfile.SYMTYPE, '/outside'
        elif mode == 'hardlink':
            info.type, info.linkname = tarfile.LNKTYPE, '/outside'
        elif mode == 'device':
            info.type = tarfile.CHRTYPE
        elif mode == 'executable':
            info.mode = 0o755
        archive.addfile(info, io.BytesIO(b''))
        if mode == 'duplicate':
            archive.addfile(info, io.BytesIO(b''))
    with pytest.raises(ValueError, match='archive member'):
        read_archive(path, checksum(path.read_bytes()))


def test_checksum_and_inventory(evidence, tmp_path):
    _, _, request, files, bundle, digest = evidence
    with pytest.raises(ValueError, match='checksum mismatch'):
        read_archive(bundle, 'sha256:' + '0' * 64)
    with pytest.raises(ValueError, match='duplicate JSON'):
        json_load(b'{"a":1,"a":2}')
    shareable({'env': [{'name': 'HF_TOKEN', 'valueFrom': {'secretKeyRef': {'name': 'local-secret', 'key': 'token'}}}]})
    with pytest.raises(ValueError, match='literal credential'):
        shareable({'env': [{'name': 'HF_TOKEN', 'value': 'never-export-this'}]})


def test_standalone_disables_every_internal_integration(evidence):
    _, _, request, _, _, _ = evidence
    overrides = standalone_overrides(request, 'benchmark')
    required = {
        'caliper.export.backend.mlflow.enabled', 'caliper.export.notifications.enabled',
        'caliper.postprocess.s3.import.enabled', 'caliper.postprocess.s3.export.enabled',
        'caliper.postprocess.analyze.enabled', 'caliper.postprocess.visualize.enabled',
        'caliper.postprocess.kpi.dashboard_csv.enabled',
        'caliper.postprocess.kpi.artifacts_to_ai_data.enabled', 'agentic.enabled',
    }
    assert all(key in overrides and overrides[key] is False for key in required)
    for key, value in overrides.items():
        if key.endswith('.enabled'):
            assert value is False
    assert overrides['ci_job.cluster'] == 'portable-contributor'
    assert overrides['inference_playbooks.recipe'] == 'test/recipes/test-recipe'
    assert overrides['inference_playbooks.manifest_path'] == 'manifests/vllm-v0.24.0/deployment.yaml'


def test_pin_is_consistent_with_image_and_guide():
    containerfile = (REPO / 'benchmarks/runner/Containerfile').read_text()
    assert f'forge-revision="{FORGE_REVISION}"' in containerfile
    assert f"revision = '{FORGE_REVISION}'" in containerfile
    assert macos_bootstrap.FORGE_REVISION == FORGE_REVISION
    assert macos_bootstrap.FORGE_SHA256 == '611e915b8deb908b36006b1fad39631493ecc5f8d8a824b2e116397f9cb643d2'
    assert macos_bootstrap.OC_VERSION == '4.19.0'
    assert macos_bootstrap.OC_SHA256 == 'b58c16cd2a7be6253c74f7727871e816dc8bcba1969cc3848e1727d2cb6a93ce'
    assert FORGE_REVISION in (REPO / 'docs/contributor-benchmarks.md').read_text()


def test_published_runner_default_matches_release_metadata():
    release = json_load(preparation.RELEASE_FILE.read_bytes())
    assert release['version'] == 'v0.2.2'
    assert release['tag'] == 'ghcr.io/openshift-psap/inference-playbooks-runner:v0.2.2'
    assert release['forge_revision'] == FORGE_REVISION
    assert preparation.released_runner_image() == release['image']
    assert release['schema_version'] == 2
    assert set(release['platforms']) == {'amd64', 'arm64'}
    assert release['image'].startswith('ghcr.io/openshift-psap/inference-playbooks-runner@sha256:')
    assert release['image'].split('@', 1)[1] in (REPO / 'docs/contributor-benchmarks.md').read_text()


@pytest.mark.parametrize('key,value', [('schema_version', True), ('version', 'latest'),
                                     ('tag', 'quay.io/example/wrong:v0.1'), ('image', 'quay.io/example/runner:v0.1'),
                                     ('forge_revision', '0' * 40), ('source_revision', None)])
def test_published_runner_default_rejects_inconsistent_metadata(tmp_path, monkeypatch, key, value):
    release = json_load(preparation.RELEASE_FILE.read_bytes())
    release['forge_revision'] = FORGE_REVISION
    release[key] = value
    path = tmp_path / 'release.json'
    path.write_bytes(json_bytes(release))
    monkeypatch.setattr(preparation, 'RELEASE_FILE', path)
    with pytest.raises(ValueError, match='runner release'):
        preparation.released_runner_image()


@pytest.mark.parametrize('override', [False, True])
def test_prepare_cli_uses_published_digest_unless_overridden(source, tmp_path, monkeypatch, override):
    repo, root, _ = source
    release = json_load(preparation.RELEASE_FILE.read_bytes())
    release['forge_revision'] = FORGE_REVISION
    release_path = tmp_path / 'release.json'
    release_path.write_bytes(json_bytes(release))
    monkeypatch.setattr(preparation, 'RELEASE_FILE', release_path)
    output = tmp_path / 'cli-package'
    arguments = ['prepare_contributor.py', str((root / 'recipe.yaml').relative_to(repo)),
                 '--repo', str(repo), '--stack', 'vllm', '--version', 'v0.24.0',
                 '--workload', 'guidellm-smoke', '--harness-image',
                 'ghcr.io/vllm-project/guidellm@sha256:' + 'b' * 64, '--output', str(output)]
    expected = preparation.released_runner_image()
    if override:
        expected = 'quay.io/example/custom-runner@sha256:' + 'c' * 64
        arguments += ['--runner-image', expected]
        monkeypatch.setattr(preparation, 'RELEASE_FILE', tmp_path / 'absent.json')
    monkeypatch.setattr(sys, 'argv', arguments)
    assert preparation.main() == 0
    request = json_load((output / 'request.json').read_bytes())
    assert request['runner_image'] == expected
    assert expected in (output / 'run.sh').read_text()


def test_unknown_forge_pin_is_rejected(evidence):
    _, _, request, files, _, _ = evidence
    request['forge_revision'] = '0' * 40
    with pytest.raises(ValueError, match='unsupported Forge revision'):
        validate_request(request, files)


@pytest.mark.parametrize('revision', sorted((NAMESPACE_ONLY_FORGE_REVISIONS - {FORGE_REVISION}) | {LEGACY_FORGE_REVISION}))
def test_current_runner_refuses_legacy_request_before_preflight(evidence, tmp_path, revision):
    _, _, request, _, _, _ = evidence
    request['forge_revision'] = revision
    forge = tmp_path / 'forge'
    forge.mkdir()
    (forge / 'REVISION').write_text(FORGE_REVISION)
    output = tmp_path / 'outputs'
    with pytest.raises(ValueError, match='different Forge revision'):
        execute(request, tmp_path / 'package/playbooks', output, 'benchmark', 'fixture', forge, 60)
    assert not output.exists()


def test_snapshot_transport_is_bounded_and_checksummed(evidence, tmp_path):
    _, _, request, files, _, _ = evidence
    inputs, forge = tmp_path / 'inputs', tmp_path / 'forge'
    inputs.mkdir()
    forge.mkdir()
    (forge / 'REVISION').write_text(FORGE_REVISION)
    bundle = SimpleNamespace()
    snapshot_transport(bundle, request, inputs, files, forge)
    assert bundle._revision(inputs) == request['tested_revision']
    assert bundle._revision(forge) == FORGE_REVISION
    assert bundle._git_bytes(inputs, request['tested_revision'], request['recipe_path']) == files['inputs/' + request['recipe_path']]
    assert bundle._git_artifact_paths(inputs, request['tested_revision'], inputs / Path(request['manifest_path']).parent) == [inputs / request['manifest_path']]
    with pytest.raises(ValueError, match='outside'):
        bundle._revision(tmp_path)
    for root, revision, path in [(tmp_path, request['tested_revision'], request['recipe_path']),
                                  (inputs, '0' * 40, request['recipe_path']),
                                  (inputs, request['tested_revision'], 'models/unrequested.yaml')]:
        with pytest.raises(ValueError, match='outside'):
            bundle._git_bytes(root, revision, path)
    with pytest.raises(ValueError, match='outside selected platform'):
        bundle._git_artifact_paths(inputs, request['tested_revision'], inputs)
    files['inputs/' + request['recipe_path']] += b'\n# changed\n'
    with pytest.raises(ValueError, match='checksum'):
        bundle._git_bytes(inputs, request['tested_revision'], request['recipe_path'])
    (forge / 'REVISION').write_text(LEGACY_FORGE_REVISION)
    with pytest.raises(ValueError, match='outside'):
        bundle._revision(forge)


@pytest.mark.parametrize('change', ['service', 'extra-file', 'llmisvc-hostpath'])
def test_prepare_rejects_incompatible_forge_bundles(source, tmp_path, change):
    repo, root, manifest = source
    path = root / 'manifests/vllm-v0.24.0/deployment.yaml'
    if change == 'service':
        path.write_text(path.read_text() + '---\napiVersion: v1\nkind: Service\nmetadata:\n  name: test\n')
    elif change == 'extra-file':
        (path.parent / 'extra.yml').write_text('kind: Service\n')
    else:
        manifest = {'apiVersion': 'serving.kserve.io/v1alpha2', 'kind': 'LLMInferenceService',
                    'metadata': {'name': 'test'}, 'spec': {'model': {'uri': 'pvc://models/model'},
                    'template': {'volumes': [{'name': 'model', 'hostPath': {'path': '/models'}}]}}}
        path.write_text(yaml.safe_dump(manifest))
    commit(repo)
    with pytest.raises(ValueError, match='serving resource|self-contained|hostPath'):
        prepare(repo, str((root / 'recipe.yaml').relative_to(repo)), 'vllm', 'v0.24.0',
                'guidellm-8k1k', 'quay.io/example/runner@sha256:' + 'a' * 64,
                'ghcr.io/vllm-project/guidellm@sha256:' + 'b' * 64, tmp_path / 'incompatible')
    assert not (tmp_path / 'incompatible').exists()


@pytest.mark.parametrize('change', ['name', 'uid', 'env', 'label'])
@pytest.mark.parametrize('revision', sorted(NAMESPACE_ONLY_FORGE_REVISIONS))
def test_new_pin_rejects_old_launch_rewrites(evidence, tmp_path, change, revision):
    repo, _, request, files, _, _ = evidence
    request['forge_revision'] = revision
    runtime = json_load(files['runtime.json'])
    launch = runtime['launch']
    if change == 'name':
        launch['metadata']['name'] = 'test-run'
    elif change == 'uid':
        del launch['spec']['template']['spec']['securityContext']['runAsUser']
    elif change == 'env':
        launch['spec']['template']['spec']['containers'][0]['env'] = [{'name': 'HOME', 'value': '/tmp'}]
    else:
        launch['spec']['template']['metadata']['labels']['forge.openshift.io/run'] = 'test'
    files['runtime.json'] = json_bytes(runtime)
    path = tmp_path / 'rewrite.tar.gz'
    digest = write_archive(path, request, 'succeeded', files)
    with pytest.raises(ValueError, match='namespace-only'):
        import_bundle(repo, path, digest)


@pytest.mark.parametrize('revision', sorted(NAMESPACE_ONLY_FORGE_REVISIONS - {FORGE_REVISION}))
def test_previous_namespace_only_pin_remains_importable_and_replayable(evidence, tmp_path, revision):
    repo, _, request, files, _, _ = evidence
    request['forge_revision'] = revision
    path = tmp_path / 'previous.tar.gz'
    digest = write_archive(path, request, 'succeeded', files)
    assert import_bundle(repo, path, digest, apply=True, reviewed=True)['applied']
    run_path = next(repo.glob('models/*/recipes/*/results/*/run.yaml'))
    assert validate_benchmark_run(repo, run_path, yaml.safe_load(run_path.read_text()))[0] == []


def test_legacy_pin_bundle_remains_importable_and_replayable(evidence, tmp_path):
    repo, _, request, files, _, _ = evidence
    request['forge_revision'] = LEGACY_FORGE_REVISION
    runtime = json_load(files['runtime.json'])
    runtime['launch']['metadata']['name'] = 'legacy-test-run'
    def probe(pod):
        if 'runAsUser' in pod['spec']['securityContext']:
            raise UIDAdmissionRejected('runAsUser rejected')
        pod['spec']['securityContext']['runAsUser'] = 1000123000
        return pod
    runtime['uid_admission'] = admit_manifest(runtime['launch'], 'benchmark', probe)
    for key in ('pods_before', 'pods_after'):
        runtime[key]['items'][0]['spec']['securityContext']['runAsUser'] = 1000123000
    files['runtime.json'] = json_bytes(runtime)
    path = tmp_path / 'legacy.tar.gz'
    digest = write_archive(path, request, 'succeeded', files)
    assert import_bundle(repo, path, digest, apply=True, reviewed=True)['applied']
    run_path = next(repo.glob('models/*/recipes/*/results/*/run.yaml'))
    assert validate_benchmark_run(repo, run_path, yaml.safe_load(run_path.read_text()))[0] == []


def test_maintainer_upload_is_conditional_checksums_and_retry(tmp_path, monkeypatch):
    path = tmp_path / 'bundle.tar.gz'
    path.write_bytes(b'example')
    digest = checksum(path.read_bytes())
    import base64
    encoded = base64.b64encode(bytes.fromhex(digest[7:])).decode()
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout=json_bytes({'ChecksumSHA256': encoded}))
    monkeypatch.setattr(subprocess, 'run', run)
    uri = upload_archive(path, 's3://evidence/accepted', digest)
    assert uri == f's3://evidence/accepted/{digest[7:]}.tar.gz'
    assert calls[0][calls[0].index('--if-none-match') + 1] == '*'
    def existing(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=1 if 'put-object' in argv else 0,
                               stdout=json_bytes({'ChecksumSHA256': encoded}))
    monkeypatch.setattr(subprocess, 'run', existing)
    assert upload_archive(path, 's3://evidence/accepted', digest) == uri


def test_upload_failure_never_creates_references(evidence, monkeypatch):
    repo, root, _, _, bundle, digest = evidence
    before = (root / 'recipe.yaml').read_bytes()
    import import_contributor
    monkeypatch.setattr(import_contributor, 'upload_archive', lambda *args: (_ for _ in ()).throw(ValueError('storage failure')))
    with pytest.raises(ValueError, match='storage failure'):
        import_bundle(repo, bundle, digest, apply=True, reviewed=True, s3_prefix='s3://evidence/accepted')
    assert (root / 'recipe.yaml').read_bytes() == before
    assert not (root / 'results').exists()


def test_source_side_redaction_preserves_metrics_and_records_paths():
    from run_contributor import export_native
    paths = []
    value = {'endpoint': 'http://private.benchmark.svc.cluster.local:8000',
             'hostname': 'private-host', 'metrics': {'output_tokens': 1234, 'ttft_ms': 1.25}}
    exported = export_native(value, [value['endpoint']], paths)
    assert exported == {'endpoint': '${ENDPOINT}', 'metrics': value['metrics']}
    assert sorted(paths) == ['/endpoint', '/hostname']
    shareable(exported)


@pytest.mark.parametrize('api_key', [None, '', 'synthetic-secret-never-share'])
def test_native_guidellm_api_key_is_removed_not_allowlisted(api_key):
    from run_contributor import export_native
    value = {'config': {'backend': {'api_key': api_key}},
             'metrics': {'output_tokens': 1234, 'ttft_ms': 1.25}}
    before = copy.deepcopy(value)
    paths = []
    exported = export_native(value, [], paths)
    assert exported == {'config': {'backend': {}}, 'metrics': value['metrics']}
    assert paths == ['/config/backend/api_key']
    assert value == before
    shareable(exported)
    with pytest.raises(ValueError, match='sensitive evidence field'):
        shareable(value)


def test_input_closure_cannot_drop_an_override(evidence, tmp_path):
    repo, root, request, files, _, _ = evidence
    key = next(name for name in request['inputs'] if '/platforms/' in name)
    del request['inputs'][key]
    del files['inputs/' + key]
    bundle = tmp_path / 'omitted.tar.gz'
    digest = write_archive(bundle, request, 'succeeded', files)
    with pytest.raises(ValueError, match='input closure'):
        import_bundle(repo, bundle, digest, apply=True, reviewed=True)
    assert not (root / 'results').exists()


def test_large_native_artifact_is_not_rejected_by_byte_size(evidence, tmp_path):
    repo, _, request, files, _, _ = evidence
    files['raw/harness-0.json'] = json_bytes({'native_payload': 'x' * (33 * 1024 * 1024)})
    runtime = json_load(files['runtime.json'])
    runtime['native_exports'][0]['original_checksum'] = checksum(files['raw/harness-0.json'])
    runtime['native_exports'][0]['export_checksum'] = checksum(files['raw/harness-0.json'])
    files['runtime.json'] = json_bytes(runtime)
    path = tmp_path / 'large.tar.gz'
    digest = write_archive(path, request, 'succeeded', files)
    assert read_archive(path, digest)[1]['raw/harness-0.json'] == files['raw/harness-0.json']
    assert import_bundle(repo, path, digest)['completeness'] == 'full-sweep'


def test_large_native_structure_is_importable_and_privacy_scanned(evidence, tmp_path):
    repo, _, request, files, _, _ = evidence
    requests = [{'metrics': [1] * 115} for _ in range(2000)]
    deep = {'metric': 1}
    for _ in range(128):
        deep = {'nested': deep}
    native = {'benchmarks': [{'requests': {'successful': requests}}], 'deep': deep}
    files['raw/harness-0.json'] = json_bytes(native)
    runtime = json_load(files['runtime.json'])
    runtime['native_exports'][0]['original_checksum'] = checksum(files['raw/harness-0.json'])
    runtime['native_exports'][0]['export_checksum'] = checksum(files['raw/harness-0.json'])
    files['runtime.json'] = json_bytes(runtime)
    bundle = tmp_path / 'large-structure.tar.gz'
    digest = write_archive(bundle, request, 'succeeded', files)
    assert import_bundle(repo, bundle, digest)['completeness'] == 'full-sweep'
    requests[-1]['password'] = 'synthetic-secret'
    with pytest.raises(ValueError, match='sensitive evidence field'):
        shareable([None] * 1_000_001 + [native])


def test_deep_evidence_is_privacy_scanned():
    leaf = {'metric': 1}
    value = leaf
    for _ in range(128):
        value = [value]
    shareable(value)
    leaf['password'] = 'synthetic-secret'
    with pytest.raises(ValueError, match='sensitive evidence field'):
        shareable(value)


def test_cyclic_yaml_privacy_walk_is_bounded(monkeypatch):
    value = load_unique_yaml('&cycle [*cycle]')
    with pytest.raises(ValueError, match='cyclic evidence structure'):
        shareable(value)
    shareable('vllm serve example/model --host 0.0.0.0 --port 8000')
    with pytest.raises(ValueError, match='IP'):
        shareable('vllm serve example/model --host 10.20.30.40')
    scans = []
    monkeypatch.setattr('contributor_bundle.safe_artifact', scans.append)
    shareable(load_unique_yaml('items: [&shared [safe], *shared]'))
    assert scans == ['safe']


def test_partial_import_can_be_resumed_without_rewriting_evidence(evidence):
    repo, root, _, _, bundle, digest = evidence
    report = import_bundle(repo, bundle, digest, apply=True, reviewed=True)
    directory = Path(report['destination'])
    (directory / 'result.json').unlink()
    import_bundle(repo, bundle, digest, apply=True, reviewed=True)
    assert (directory / 'result.json').is_file()


def test_historical_replay_does_not_block_later_assessment_or_relabel_evidence(evidence):
    repo, root, _, _, bundle, digest = evidence
    report = import_bundle(repo, bundle, digest, apply=True, reviewed=True)
    path = Path(report['destination']) / 'run.yaml'
    run = yaml.safe_load(path.read_text())
    recipe = yaml.safe_load((root / 'recipe.yaml').read_text())
    recipe['maturity'] = 'validated'
    (root / 'recipe.yaml').write_text(yaml.safe_dump(recipe))
    assert validate_benchmark_run(repo, path, run)[0] == []
    manifest = root / 'manifests/vllm-v0.24.0/deployment.yaml'
    manifest.write_text(manifest.read_text().replace('v0.24.0', 'v0.25.0'))
    assert validate_benchmark_run(repo, path, run)[0] == []
    assert run['environment']['image_digest'] == 'sha256:' + 'c' * 64
    with pytest.raises(ValueError):
        import_bundle(repo, bundle, digest)


def test_admission_preserves_authored_uid_and_does_not_persist_probe(source):
    _, _, manifest = source
    before = copy.deepcopy(manifest)
    calls = []
    def probe(pod):
        calls.append(copy.deepcopy(pod))
        assert pod['kind'] == 'Pod'
        assert pod['metadata']['namespace'] == 'benchmark'
        return copy.deepcopy(pod)
    decisions = admit_manifest(manifest, 'benchmark', probe)
    assert manifest == before
    assert len(calls) == 1
    assert decisions[0]['mode'] == 'preserve'
    assert decisions[0]['admitted_uids'] == {'vllm': 65534}


def test_admission_omits_uid_only_when_api_demonstrates_nonroot_assignment(source):
    _, _, manifest = source
    calls = []
    def probe(pod):
        calls.append(copy.deepcopy(pod))
        if 'runAsUser' in pod['spec']['securityContext']:
            raise UIDAdmissionRejected('runAsUser outside namespace range')
        admitted = copy.deepcopy(pod)
        admitted['spec']['securityContext']['runAsUser'] = 1000720000
        return admitted
    decisions = admit_manifest(manifest, 'benchmark', probe)
    assert len(calls) == 2
    assert 'runAsUser' not in manifest['spec']['template']['spec']['securityContext']
    assert manifest['spec']['template']['spec']['securityContext']['runAsNonRoot'] is True
    assert decisions[0]['mode'] == 'platform-assigned'
    assert decisions[0]['admitted_uids'] == {'vllm': 1000720000}
    actual = {'items': [{'spec': {**manifest['spec']['template']['spec'],
                                 'securityContext': {'runAsUser': 1000720000, 'runAsNonRoot': True}}}]}
    check_runtime_uids(actual, decisions)


@pytest.mark.parametrize('injected_uid', [None, 0, -1, True, '65534'])
def test_admission_refuses_unknown_or_root_fallback(source, injected_uid):
    _, _, manifest = source
    before = copy.deepcopy(manifest)
    def probe(pod):
        if 'runAsUser' in pod['spec']['securityContext']:
            raise UIDAdmissionRejected('runAsUser rejected')
        admitted = copy.deepcopy(pod)
        if injected_uid is not None:
            admitted['spec']['securityContext']['runAsUser'] = injected_uid
        return admitted
    with pytest.raises(ValueError, match='concrete non-root UID'):
        admit_manifest(manifest, 'benchmark', probe)
    assert manifest == before


def test_admission_does_not_fallback_on_auth_or_network_error(source):
    _, _, manifest = source
    calls = []
    def probe(pod):
        calls.append(pod)
        raise ValueError('permission denied or network unavailable')
    with pytest.raises(ValueError, match='permission denied'):
        admit_manifest(manifest, 'benchmark', probe)
    assert len(calls) == 1


def test_new_forge_admission_never_rewrites_rejected_uid(source):
    _, _, manifest = source
    before, calls = copy.deepcopy(manifest), []
    def probe(pod):
        calls.append(pod)
        raise UIDAdmissionRejected('runAsUser rejected')
    with pytest.raises(ValueError, match='update and commit the recipe'):
        admit_manifest(manifest, 'benchmark', probe, allow_uid_omission=False)
    assert len(calls) == 1 and manifest == before


def test_container_uid_overrides_pod_uid_and_root_is_rejected(source):
    _, _, manifest = source
    spec = manifest['spec']['template']['spec']
    spec['containers'][0]['securityContext'] = {'runAsUser': 12345, 'runAsNonRoot': True}
    assert effective_uids(spec) == {'vllm': 12345}
    spec['containers'][0]['securityContext']['runAsUser'] = 0
    with pytest.raises(ValueError, match='concrete non-root UID'):
        admit_manifest(manifest, 'benchmark', copy.deepcopy)


@pytest.mark.parametrize('change', ['root', 'different-uid', 'different-account', 'missing-uid'])
def test_actual_admitted_uid_must_match_probe_before_benchmark(source, change):
    _, _, manifest = source
    decisions = admit_manifest(manifest, 'benchmark', copy.deepcopy)
    pod = {'spec': copy.deepcopy(manifest['spec']['template']['spec'])}
    if change == 'root':
        pod['spec']['securityContext']['runAsUser'] = 0
    elif change == 'different-uid':
        pod['spec']['securityContext']['runAsUser'] = 12345
    elif change == 'different-account':
        pod['spec']['serviceAccountName'] = 'different'
    else:
        del pod['spec']['securityContext']['runAsUser']
    with pytest.raises(ValueError):
        check_runtime_uids({'items': [pod]}, decisions)


def test_import_rejects_missing_or_tampered_uid_evidence(evidence, tmp_path):
    repo, _, request, files, _, _ = evidence
    runtime = json_load(files['runtime.json'])
    runtime['uid_admission'][0]['authored_uid'] = 12345
    files['runtime.json'] = json_bytes(runtime)
    path = tmp_path / 'bad-uid.tar.gz'
    digest = write_archive(path, request, 'succeeded', files)
    with pytest.raises(ValueError, match='UID admission decision'):
        import_bundle(repo, path, digest)


@pytest.mark.parametrize('decisions', [None, {}, []])
def test_import_requires_uid_decisions(evidence, tmp_path, decisions):
    repo, _, request, files, _, _ = evidence
    runtime = json_load(files['runtime.json'])
    runtime['uid_admission'] = decisions
    files['runtime.json'] = json_bytes(runtime)
    path = tmp_path / 'missing-uid.tar.gz'
    digest = write_archive(path, request, 'succeeded', files)
    with pytest.raises(ValueError, match='UID admission decisions'):
        import_bundle(repo, path, digest)


@pytest.mark.parametrize('change', [None, 'openshift-ca', 'bad-openshift-ca', 'secret', 'root-ca', 'writable', 'mount-path', 'extra-source'])
def test_import_allows_only_standard_injected_service_account_mount(evidence, tmp_path, change):
    repo, _, request, files, _, _ = evidence
    runtime = json_load(files['runtime.json'])
    volume = {'name': 'kube-api-access-test', 'projected': {'defaultMode': 420, 'sources': [
        {'serviceAccountToken': {'expirationSeconds': 3607, 'path': 'token'}},
        {'configMap': {'name': 'kube-root-ca.crt', 'items': [{'key': 'ca.crt', 'path': 'ca.crt'}]}},
        {'downwardAPI': {'items': [{'fieldRef': {'apiVersion': 'v1', 'fieldPath': 'metadata.namespace'},
                                   'path': 'namespace'}]}}]}}
    mount = {'name': volume['name'], 'mountPath': '/var/run/secrets/kubernetes.io/serviceaccount', 'readOnly': True}
    if change in {'openshift-ca', 'bad-openshift-ca'}:
        volume['projected']['sources'].append({'configMap': {'name': 'openshift-service-ca.crt',
            'items': [{'key': 'service-ca.crt', 'path': 'service-ca.crt'}]}})
        if change == 'bad-openshift-ca':
            volume['projected']['sources'][-1]['configMap']['items'][0]['key'] = 'unexpected'
    elif change == 'secret':
        volume['projected']['sources'][0] = {'secret': {'name': 'unexpected'}}
    elif change == 'root-ca':
        volume['projected']['sources'][1]['configMap']['name'] = 'unexpected'
    elif change == 'writable':
        mount['readOnly'] = False
    elif change == 'mount-path':
        mount['mountPath'] = '/model'
    elif change == 'extra-source':
        volume['projected']['sources'].append({'secret': {'name': 'unexpected'}})
    for key in ('pods_before', 'pods_after'):
        for pod in runtime[key]['items']:
            pod['spec']['volumes'] = [volume]
            pod['spec']['containers'][0]['volumeMounts'] = [mount]
    files['runtime.json'] = json_bytes(runtime)
    path = tmp_path / 'admitted-mount.tar.gz'
    digest = write_archive(path, request, 'succeeded', files)
    if change in {None, 'openshift-ca'}:
        assert import_bundle(repo, path, digest)['applied'] is False
    else:
        with pytest.raises(ValueError, match='runtime serving configuration differs'):
            import_bundle(repo, path, digest)


@pytest.mark.parametrize('field', ['runner_image', 'harness_image'])
def test_request_private_image_endpoints_reject_at_prepare_and_intake(evidence, tmp_path, field):
    repo, root, request, files, _, _ = evidence
    request[field] = 'registry.example.internal/image@sha256:' + 'a' * 64
    with pytest.raises(ValueError, match='private endpoint'):
        prepare(repo, str((root / 'recipe.yaml').relative_to(repo)), 'vllm', 'v0.24.0',
                'guidellm-8k1k', request['runner_image'], request['harness_image'], tmp_path / 'private-package')
    bundle = tmp_path / 'private-request.tar.gz'
    digest = write_archive(bundle, request, 'succeeded', files)
    with pytest.raises(ValueError, match='private endpoint'):
        read_archive(bundle, digest)


@pytest.mark.parametrize('registry', ['localhost', 'quay.io/example'])
def test_request_privacy_guard_preserves_supported_runner_references(evidence, registry):
    _, _, request, files, _, _ = evidence
    request['runner_image'] = registry + '/runner@sha256:' + 'a' * 64
    validate_request(request, files)


@pytest.mark.parametrize('change', ['replace', 'omit', 'rename', 'extra'])
def test_replay_binds_native_artifacts_to_runtime_inventory(evidence, change):
    repo, _, _, _, bundle, digest = evidence
    report = import_bundle(repo, bundle, digest, apply=True, reviewed=True)
    path = Path(report['destination']) / 'run.yaml'
    run = yaml.safe_load(path.read_text())
    artifact = next(a for a in run['artifacts'] if a.get('path', '').startswith('raw-harness-'))
    if change == 'replace':
        (path.parent / artifact['path']).write_bytes(json_bytes({'different_execution': True}))
        artifact['checksum'] = checksum((path.parent / artifact['path']).read_bytes())
    elif change == 'omit':
        run['artifacts'].remove(artifact)
    else:
        name = 'raw-harness-99.json'
        (path.parent / name).write_bytes((path.parent / artifact['path']).read_bytes())
        if change == 'rename':
            artifact['path'] = name
        else:
            run['artifacts'].append({**artifact, 'path': name})
    errors = validate_benchmark_run(repo, path, run)[0]
    assert 'native export provenance' in str(errors)


@pytest.mark.parametrize('field', ['prompt_toks', 'output_toks'])
@pytest.mark.parametrize('value', ['1', 1, True, [], None])
def test_replay_rejects_mismatched_or_invalid_token_labels(evidence, field, value):
    _, _, request, files, _, _ = evidence
    document = json_load(files['kpis.json'])
    document['tests'][0]['labels'][field] = value
    files['kpis.json'] = json_bytes(document)
    with pytest.raises(ValueError, match='token'):
        replay(request, files)


def test_replay_accepts_matching_token_labels_and_historical_absence(evidence):
    _, _, request, files, _, _ = evidence
    assert replay(request, files)['completeness'] == 'full-sweep'
    document = json_load(files['kpis.json'])
    document['tests'][0]['labels'].update(prompt_toks='8000.0', output_toks=1000)
    files['kpis.json'] = json_bytes(document)
    assert replay(request, files)['completeness'] == 'full-sweep'


@pytest.mark.parametrize('prompt_tokens', [None, 128, '128.0', 1])
def test_aiperf_kpi_token_labels_match_requested_workload(evidence, prompt_tokens):
    _, _, request, files, _, _ = evidence
    request['workload'] = 'aiperf-smoke'
    labels = {'benchmark_tool': 'aiperf', 'benchmark_key': 'aiperf-smoke', 'model_name': 'example/model',
              'served_model': 'example/model', 'concurrency': '1', 'output_toks': 64}
    if prompt_tokens is not None:
        labels['prompt_toks'] = prompt_tokens
    files['kpis.json'] = json_bytes({'tests': [{'labels': labels, 'kpis': [
        {'kpi_id': 'aiperf_output_token_throughput_avg', 'is_curve': False, 'value': 100}]}]})
    if prompt_tokens == 1:
        with pytest.raises(ValueError, match='token labels'):
            replay(request, files)
    else:
        assert replay(request, files)['completeness'] == 'smoke'


@pytest.mark.parametrize('labels', [[], None, 1, 'invalid'])
def test_malformed_kpi_labels_report_validation_error_without_traceback(evidence, labels):
    repo, _, _, _, bundle, digest = evidence
    report = import_bundle(repo, bundle, digest, apply=True, reviewed=True)
    path = Path(report['destination']) / 'run.yaml'
    document = json_load((path.parent / 'kpis.json').read_bytes())
    document['tests'][0]['labels'] = labels
    (path.parent / 'kpis.json').write_bytes(json_bytes(document))
    errors = validate_benchmark_run(repo, path, yaml.safe_load(path.read_text()))[0]
    assert 'KPI labels must be a mapping' in str(errors)


@pytest.mark.parametrize('pod_uid,container_uid', [(65534, None), (65534, 12345), (None, 12345)])
def test_preserve_probe_rejects_mutated_authored_effective_uid(source, pod_uid, container_uid):
    _, _, manifest = source
    spec = manifest['spec']['template']['spec']
    if pod_uid is None:
        del spec['securityContext']['runAsUser']
    if container_uid is not None:
        spec['containers'][0]['securityContext'] = {'runAsUser': container_uid}
    before = copy.deepcopy(manifest)
    def probe(pod):
        pod = copy.deepcopy(pod)
        pod['spec']['containers'][0]['securityContext'] = {'runAsUser': 1000123000}
        return pod
    with pytest.raises(ValueError, match='authored effective UID'):
        admit_manifest(manifest, 'benchmark', probe, allow_uid_omission=False)
    assert manifest == before


def test_preserve_probe_accepts_platform_uid_when_no_uid_was_authored(source):
    _, _, manifest = source
    del manifest['spec']['template']['spec']['securityContext']['runAsUser']
    def probe(pod):
        pod = copy.deepcopy(pod)
        pod['spec']['securityContext']['runAsUser'] = 1000123000
        return pod
    assert admit_manifest(manifest, 'benchmark', probe, allow_uid_omission=False)[0]['admitted_uids'] == {'vllm': 1000123000}


def test_launcher_mounts_only_selected_kubeconfig(evidence, tmp_path):
    import json
    import os
    import shlex
    _, _, request, _, _, _ = evidence
    credentials = tmp_path / 'shared configs'
    credentials.mkdir()
    selected = credentials / 'selected.yaml'
    selected.write_text('synthetic credentials')
    (credentials / 'unrelated.yaml').write_text('must not be mounted')
    capture = tmp_path / 'engine-args.json'
    tools = tmp_path / 'fake-tools'
    tools.mkdir()
    engine = tools / 'podman'
    capture_script = ('import json,sys\nfrom pathlib import Path\n'
                      'if sys.argv[1:2] == ["info"]:\n    raise SystemExit(0)\n'
                      f'Path({str(capture)!r}).write_text(json.dumps(sys.argv[1:]))\n')
    engine.write_text('#!/bin/sh\nexec ' + shlex.join([sys.executable, '-c', capture_script]) + ' "$@"\n')
    engine.chmod(0o755)
    environment = {**os.environ, 'CONTAINER_ENGINE': str(engine)}
    subprocess.run([str(tmp_path / 'package/run.sh'), str(selected), 'context', 'benchmark',
                    str(tmp_path / 'run-output')], check=True, env=environment)
    arguments = json.loads(capture.read_text())
    mounts = [arguments[i + 1] for i, arg in enumerate(arguments) if arg == '-v']
    assert str(selected) + ':/credentials/kubeconfig:ro' in mounts
    assert not any(mount.startswith(str(credentials) + ':') for mount in mounts)
    assert 'KUBECONFIG=/credentials/kubeconfig' in arguments
    assert request['runner_image'] in arguments


@pytest.mark.parametrize('prefix', ['s3://evidence', 's3://evidence/', 's3://evidence//accepted',
                                    's3://evidence///accepted///'])
def test_s3_planning_and_upload_use_identical_keys(evidence, monkeypatch, prefix):
    import base64
    repo, _, _, _, bundle, digest = evidence
    encoded = base64.b64encode(bytes.fromhex(digest[7:])).decode()
    original_run = subprocess.run
    calls = []
    def run(argv, **kwargs):
        if argv[0] == 'aws':
            calls.append(argv)
            return SimpleNamespace(returncode=0, stdout=json_bytes({'ChecksumSHA256': encoded}))
        return original_run(argv, **kwargs)
    monkeypatch.setattr(subprocess, 'run', run)
    report = import_bundle(repo, bundle, digest, apply=True, reviewed=True, s3_prefix=prefix)
    path = Path(report['destination']) / 'run.yaml'
    run = yaml.safe_load(path.read_text())
    uri = next(a['uri'] for a in run['artifacts'] if 'uri' in a)
    assert uri == 's3://evidence/' + calls[0][calls[0].index('--key') + 1]
    assert validate_benchmark_run(repo, path, run)[0] == []


@pytest.mark.parametrize('phase', ['artifact', 'recipe'])
def test_interrupted_staging_preserves_final_files_and_import_can_retry(evidence, monkeypatch, phase):
    repo, root, _, _, bundle, digest = evidence
    original_recipe = (root / 'recipe.yaml').read_bytes()
    original_write = Path.write_bytes
    failed = []
    def write(path, data):
        if path.name == 'payload' and ((b'benchmark_runs:' in data) == (phase == 'recipe')) and not failed:
            failed.append(path)
            original_write(path, data[:len(data) // 2])
            raise OSError('synthetic interrupted staging write')
        return original_write(path, data)
    monkeypatch.setattr(Path, 'write_bytes', write)
    with pytest.raises(OSError, match='interrupted staging'):
        import_bundle(repo, bundle, digest, apply=True, reviewed=True)
    assert (root / 'recipe.yaml').read_bytes() == original_recipe
    assert not failed[0].exists()
    if phase == 'artifact':
        assert not list((root / 'results').glob('*/request.json'))
    report = import_bundle(repo, bundle, digest, apply=True, reviewed=True)
    assert report['applied']
    path = Path(report['destination']) / 'run.yaml'
    assert validate_benchmark_run(repo, path, yaml.safe_load(path.read_text()))[0] == []


def test_atomic_recipe_update_preserves_permissions(evidence):
    import stat
    repo, root, _, _, bundle, digest = evidence
    path = root / 'recipe.yaml'
    path.chmod(0o640)
    import_bundle(repo, bundle, digest, apply=True, reviewed=True)
    assert stat.S_IMODE(path.stat().st_mode) == 0o640


@pytest.mark.parametrize('matching', [True, False])
def test_atomic_artifact_publication_does_not_overwrite_racing_writer(tmp_path, monkeypatch, matching):
    import import_contributor as importer
    directory = tmp_path / 'results/run'
    directory.mkdir(parents=True)
    path = directory / 'result.json'
    original_link = importer.os.link
    existing = b'expected' if matching else b'conflicting'
    def link(source, target):
        target.write_bytes(existing)
        original_link(source, target)
    monkeypatch.setattr(importer.os, 'link', link)
    if matching:
        importer.atomic_write(path, b'expected')
    else:
        with pytest.raises(ValueError, match='immutable run'):
            importer.atomic_write(path, b'expected')
    assert path.read_bytes() == existing


def test_atomic_recipe_publication_preserves_concurrent_edit(tmp_path, monkeypatch):
    import import_contributor as importer
    path = tmp_path / 'recipe.yaml'
    path.write_text('original')
    original_write = Path.write_bytes
    def write(staged, data):
        result = original_write(staged, data)
        path.write_text('concurrent')
        return result
    monkeypatch.setattr(Path, 'write_bytes', write)
    with pytest.raises(ValueError, match='recipe changed during import'):
        importer.atomic_write(path, b'updated', original='original')
    assert path.read_text() == 'concurrent'


def test_atomic_recipe_replace_failure_preserves_original(evidence, monkeypatch):
    import import_contributor as importer
    repo, root, _, _, bundle, digest = evidence
    original = (root / 'recipe.yaml').read_bytes()
    def replace(*args):
        raise OSError('synthetic replace failure')
    with monkeypatch.context() as patch:
        patch.setattr(importer.os, 'replace', replace)
        with pytest.raises(OSError, match='replace failure'):
            import_bundle(repo, bundle, digest, apply=True, reviewed=True)
    assert (root / 'recipe.yaml').read_bytes() == original
    assert not list(root.glob('.contributor-import-*'))
    assert import_bundle(repo, bundle, digest, apply=True, reviewed=True)['applied']


def test_leftover_staging_outside_run_does_not_block_import(evidence):
    repo, root, _, _, bundle, digest = evidence
    leftover = root / 'results/.contributor-import-crashed/payload'
    leftover.parent.mkdir(parents=True)
    leftover.write_bytes(b'partial staged bytes')
    assert import_bundle(repo, bundle, digest, apply=True, reviewed=True)['applied']
    assert leftover.read_bytes() == b'partial staged bytes'


@pytest.mark.parametrize('args', [
    ['--data=output_tokens=1000,prompt_tokens=8000', '--rate=1.0,4,16,32,64,128', '--max-seconds=300.0'],
    ['--data', 'kind=synthetic_text,prompt_tokens=8000,output_tokens=1000', '--rate', '1,4,16,32,64,128',
     '--max-seconds', '300', '--rate-type', 'concurrent'],
])
def test_harness_workload_accepts_equivalent_guidellm_arguments(evidence, args):
    _, _, request, _, _, _ = evidence
    validate_harness_invocation(request, {'image': request['harness_image'], 'guidellm_args': args})


@pytest.mark.parametrize('change', ['data', 'rate', 'max-seconds', 'rate-type', 'missing', 'duplicate'])
def test_import_rejects_inconsistent_recorded_guidellm_workload(evidence, tmp_path, change):
    repo, _, request, files, _, _ = evidence
    runtime = json_load(files['runtime.json'])
    args = runtime['harness_invocation']['guidellm_args']
    replacements = {'data': '--data=prompt_tokens=1,output_tokens=2', 'rate': '--rate=999',
                    'max-seconds': '--max-seconds=1', 'rate-type': '--rate-type=throughput'}
    if change == 'missing':
        del runtime['harness_invocation']['guidellm_args']
    elif change == 'duplicate':
        args.append('--rate=999')
    else:
        args[:] = [arg for arg in args if not arg.startswith('--' + change + '=')]
        args.append(replacements[change])
    files['runtime.json'] = json_bytes(runtime)
    path = tmp_path / 'wrong-invocation.tar.gz'
    digest = write_archive(path, request, 'succeeded', files)
    with pytest.raises(ValueError, match='workload'):
        import_bundle(repo, path, digest)


@pytest.mark.parametrize('key', ['input_tokens', 'output_tokens', 'concurrency', 'request_count'])
@pytest.mark.parametrize('value', [None, True, 999])
def test_aiperf_recorded_workload_parameters_must_match(key, value):
    request = {'workload': 'aiperf-smoke', 'harness_image': 'quay.io/example/aiperf@sha256:' + 'a' * 64}
    invocation = {'image': request['harness_image'], 'input_tokens': '128', 'output_tokens': 64,
                  'concurrency': 1.0, 'request_count': 10}
    validate_harness_invocation(request, invocation)
    invocation[key] = value
    with pytest.raises(ValueError, match='workload'):
        validate_harness_invocation(request, invocation)


@pytest.mark.parametrize('failure', ['stream', 'timeout', 'empty', 'truncated', 'checksum'])
def test_guidellm_transfer_recovers_from_interruption(tmp_path, monkeypatch, failure):
    import gzip
    import time
    import run_contributor as runner

    payload = gzip.compress(b'{"benchmarks": [1, 2]}')
    calls = []

    def run(command, *, stdout, **kwargs):
        calls.append(command)
        if len(calls) == 1:
            if failure == 'timeout':
                raise subprocess.TimeoutExpired(command, 300)
            if failure == 'stream':
                stdout.write(b'partial')
                return subprocess.CompletedProcess(command, 1, stderr=b'error reading from error stream')
            if failure == 'empty':
                return subprocess.CompletedProcess(command, 0, stderr=b'')
            if failure == 'truncated':
                stdout.write(payload[:-4])
            else:
                damaged = bytearray(payload)
                damaged[-8] ^= 1
                stdout.write(damaged)
            return subprocess.CompletedProcess(command, 0, stderr=b'')
        stdout.write(payload)
        return subprocess.CompletedProcess(command, 0, stderr=b'')

    benchmark = SimpleNamespace(oc=lambda *args, **kwargs: pytest.fail('unexpected delegation'))
    monkeypatch.setattr(runner.subprocess, 'run', run)
    monkeypatch.setattr(time, 'sleep', lambda _: None)
    runner.install_guidellm_transfer_retry(benchmark)
    target = tmp_path / 'benchmarks-default.json.gz'
    result = benchmark.oc('exec', '-n', 'benchmark', 'job-pod', '-c', 'guidellm-sidecar',
                          '--', 'gzip', '-c', '/results/benchmarks-default.json', check=False,
                          log_stdout=False, stdout_dest=target, text=False)
    assert result.returncode == 0
    assert gzip.decompress(target.read_bytes()) == b'{"benchmarks": [1, 2]}'
    assert len(calls) == 2
    assert not list(tmp_path.glob('*.partial'))


def test_guidellm_transfer_exhaustion_keeps_error_and_cleans_partial(tmp_path, monkeypatch):
    import time
    import run_contributor as runner
    calls = []

    def run(command, *, stdout, **kwargs):
        calls.append(command)
        stdout.write(b'partial')
        return subprocess.CompletedProcess(command, 1, stderr=b'error reading from error stream')

    benchmark = SimpleNamespace(oc=lambda *args, **kwargs: 'original')
    monkeypatch.setattr(runner.subprocess, 'run', run)
    monkeypatch.setattr(time, 'sleep', lambda _: None)
    runner.install_guidellm_transfer_retry(benchmark)
    target = tmp_path / 'benchmarks-default.json.gz'
    target.write_bytes(b'previous')
    with pytest.raises(RuntimeError, match='error reading from error stream'):
        benchmark.oc('exec', '-n', 'benchmark', 'job-pod', '-c', 'guidellm-sidecar',
                     '--', 'gzip', '-c', '/results/benchmarks-default.json', check=False,
                     log_stdout=False, stdout_dest=target, text=False)
    assert target.read_bytes() == b'previous'
    assert len(calls) == 3
    assert not list(tmp_path.glob('*.partial'))
    assert benchmark.oc('get', 'pods', check=False) == 'original'
    assert benchmark.oc('exec', '-n', 'benchmark', 'job-pod', '-c', 'other-container',
                        '--', 'gzip', '-c', '/results/benchmarks-default.json', check=False,
                        log_stdout=False, stdout_dest=target, text=False) == 'original'


@pytest.mark.parametrize('scheme', ['Bearer', 'Basic'])
def test_guidellm_transfer_redacts_credentials_from_error(tmp_path, monkeypatch, scheme):
    import time
    import run_contributor as runner
    secret = 'syntheticcredential'

    def run(command, **kwargs):
        return subprocess.CompletedProcess(command, 1, stderr=f'Authorization: {scheme} {secret}'.encode())

    benchmark = SimpleNamespace(oc=lambda *args, **kwargs: None)
    monkeypatch.setattr(runner.subprocess, 'run', run)
    monkeypatch.setattr(time, 'sleep', lambda _: None)
    runner.install_guidellm_transfer_retry(benchmark)
    with pytest.raises(RuntimeError) as error:
        benchmark.oc('exec', '-n', 'benchmark', 'job-pod', '-c', 'guidellm-sidecar',
                     '--', 'gzip', '-c', '/results/benchmarks-default.json', check=False,
                     log_stdout=False, stdout_dest=tmp_path / 'result.gz', text=False)
    assert secret not in str(error.value)
