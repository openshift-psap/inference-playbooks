"""Real, offline index assembly: Docker children must keep their exact bytes."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from contributor_bundle import FORGE_REVISION, json_bytes
from runner_release import (ARCHITECTURES, PACKAGE_ANNOTATIONS, digest_of, publish_index,
                            verify_child, verify_index, verify_published)

OCI = 'application/vnd.oci.image.manifest.v1+json'
DOCKER = 'application/vnd.docker.distribution.manifest.v2+json'


@pytest.mark.skipif(shutil.which('regctl') is None, reason='requires release tooling: regctl')
@pytest.mark.parametrize('media_types', [(DOCKER, DOCKER), (OCI, OCI), (DOCKER, OCI)])
def test_real_index_publication_preserves_children_and_annotations(tmp_path, media_types):
    # A local OCI layout exercises the real registry client's index construction
    # without network access, authentication, image builds or CPU emulation.
    blobs = tmp_path / 'blobs/sha256'
    blobs.mkdir(parents=True)
    (tmp_path / 'oci-layout').write_text('{"imageLayoutVersion":"1.0.0"}')
    (tmp_path / 'index.json').write_bytes(json_bytes({
        'schemaVersion': 2, 'mediaType': 'application/vnd.oci.image.index.v1+json',
        'manifests': [],
    }))

    def blob(data):
        raw = json_bytes(data)
        identity = digest_of(raw)
        (blobs / identity.split(':')[1]).write_bytes(raw)
        return raw, identity

    records, children = {}, {}
    for arch, media_type in zip(ARCHITECTURES, media_types):
        config, config_digest = blob({'architecture': arch, 'os': 'linux',
                                      'rootfs': {'type': 'layers', 'diff_ids': []}})
        docker = media_type == DOCKER
        child, _ = blob({
            'schemaVersion': 2, 'mediaType': media_type,
            'config': {'mediaType': ('application/vnd.docker.container.image.v1+json' if docker
                                    else 'application/vnd.oci.image.config.v1+json'),
                       'size': len(config), 'digest': config_digest},
            'layers': [{'mediaType': ('application/vnd.docker.image.rootfs.diff.tar.gzip' if docker
                                     else 'application/vnd.oci.image.layer.v1.tar+gzip'),
                        'size': 1, 'digest': 'sha256:' + '3' * 64}],
        })
        children[arch] = child
        records[arch] = verify_published(child, config_digest, config_digest, arch, FORGE_REVISION)

    reference = f'ocidir://{tmp_path}:candidate'
    publish_index(reference, records)
    index = subprocess.run(['regctl', 'manifest', 'get', reference, '--format', 'raw-body'],
                           capture_output=True, check=True).stdout
    document = json.loads(index)
    assert document['mediaType'] == 'application/vnd.oci.image.index.v1+json'
    assert document['annotations'] == PACKAGE_ANNOTATIONS
    verify_index(index, digest_of(index), records)
    assert {entry['platform']['architecture']: entry['mediaType'] for entry in document['manifests']} == \
        dict(zip(ARCHITECTURES, media_types))
    for arch in ARCHITECTURES:
        raw = (blobs / records[arch]['manifest_digest'].split(':')[1]).read_bytes()
        assert raw == children[arch]
        verify_child(raw, records[arch])
