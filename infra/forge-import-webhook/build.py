#!/usr/bin/env python3
"""Build a deterministic Lambda zip for the Forge import webhook.

The build pins every dependency, installs only prebuilt manylinux wheels for
the python3.12 x86_64 runtime, copies the first-party modules, and writes a zip
with fixed timestamps and sorted entries. Running it twice over the same inputs
produces the same SHA-256, which the deploy commands use as the S3 key.
"""
import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
INFRA = Path(__file__).resolve().parent
PACKAGE = ROOT / 'tools' / 'forge_import_webhook'
TOOLS = [ROOT / 'tools' / 'forge_import_check.py', ROOT / 'tools' / 'forge_report_selection.py']
EXCLUDED = {'__pycache__', 'tests', 'test'}


def collect(staging, sources_only=False, requirements=INFRA / 'requirements.txt',
            platform='manylinux2014_x86_64', python_version='3.12'):
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    if not sources_only:
        subprocess.run([
            sys.executable, '-m', 'pip', 'install', '--quiet', '--upgrade',
            '--target', str(staging),
            '--platform', platform,
            '--python-version', python_version,
            '--implementation', 'cp',
            '--only-binary=:all:',
            '--no-compile',
            '--requirement', str(requirements),
        ], check=True)
    shutil.copytree(PACKAGE, staging / PACKAGE.name,
                    ignore=shutil.ignore_patterns(*EXCLUDED))
    for source in TOOLS:
        shutil.copy2(source, staging / source.name)
    return staging


def _entries(staging):
    for path in sorted(staging.rglob('*'), key=lambda item: item.as_posix()):
        relative = path.relative_to(staging)
        if path.is_dir():
            continue
        if any(part in EXCLUDED for part in relative.parts):
            continue
        if relative.suffix in {'.pyc', '.pyo'}:
            continue
        if any(part.endswith(('.dist-info', '.egg-info')) for part in relative.parts):
            continue
        if relative.parts and relative.parts[0] == 'bin':
            continue
        yield path, relative.as_posix()


def write_zip(staging, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination, 'w', compression=zipfile.ZIP_DEFLATED,
                         compresslevel=9) as archive:
        for path, name in _entries(staging):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o644 << 16
            archive.writestr(info, path.read_bytes())
    return destination


def digest(path):
    hasher = hashlib.sha256()
    with open(path, 'rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            hasher.update(chunk)
    return hasher.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, default=ROOT / '.build' / 'forge-import-webhook')
    parser.add_argument('--sources-only', action='store_true',
                        help='skip pip; useful for packaging tests without network access')
    parser.add_argument('--platform', default='manylinux2014_x86_64')
    parser.add_argument('--python-version', default='3.12')
    parser.add_argument('--requirements', type=Path, default=INFRA / 'requirements.txt')
    args = parser.parse_args()
    staging = args.out / 'staging'
    collect(staging, sources_only=args.sources_only, requirements=args.requirements,
            platform=args.platform, python_version=args.python_version)
    archive = write_zip(staging, args.out / 'forge-import-webhook.zip')
    size = archive.stat().st_size
    print(json.dumps({'artifact': str(archive), 'sha256': digest(archive), 'bytes': size},
                     indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
