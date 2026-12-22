"""Shared HTTP preview for the catalog browser regression suite."""
import functools
import http.server
import json
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from browser_catalog import browser_catalog

REPO = Path(__file__).resolve().parents[2]


def serve(directory, catalog):
    shutil.copytree(REPO / 'site', directory, dirs_exist_ok=True)
    (directory / 'catalog.json').write_text(json.dumps(catalog))
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(directory))
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}', catalog
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.fixture(scope='session')
def served(tmp_path_factory):
    yield from serve(tmp_path_factory.mktemp('scenario-site'), browser_catalog())


@pytest.fixture(scope='session')
def live_served(tmp_path_factory):
    """Only repository integration tests should need the complete published inventory."""
    directory = tmp_path_factory.mktemp('catalog-site')
    output = directory / 'catalog.json'
    subprocess.run([sys.executable, str(REPO / 'tools/catalog.py'), '--repo', str(REPO), '--out', str(output)], check=True)
    yield from serve(directory, json.loads(output.read_text()))
