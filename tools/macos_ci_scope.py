"""Select native smoke coverage without GitHub's truncated path-filter diff."""
import json
import os
import subprocess
from pathlib import Path

from ci_baseline import github_pr_head, resolve_baseline


# Conservative directory coverage includes transitive Python imports, fixtures,
# schema/rendering inputs and runner locks. Synthetic recipes do not read the
# live models/ or hardware-profiles/ trees.
PREFIXES = ('tools/', 'tests/', 'benchmarks/', 'schema/', 'templates/',
            'engine-versions/', '.github/')
FILES = {'docs/contributor-benchmarks.md', '.pre-commit-config.yaml',
         'pyproject.toml', 'pytest.ini', 'setup.cfg', 'conftest.py',
         'requirements.txt', 'uv.lock'}


def relevant(path):
    return path.startswith(PREFIXES) or path in FILES


def select(repo, event_name, event, sha, ref, head_lookup=None):
    if event_name in ('schedule', 'workflow_dispatch'):
        return True, 'Full native coverage requested by schedule/manual dispatch.'
    comparison = resolve_baseline(repo, event_name, event, sha, ref, head_lookup)
    # --no-renames includes both old and new names, including moves OUT of scope.
    paths = subprocess.check_output([
        'git', '-C', str(repo), 'diff', '--name-only', '--no-renames', '-z',
        comparison['base'], comparison['head'], '--',
    ]).decode().split('\0')
    if any(relevant(path) for path in paths if path):
        return True, 'Native coverage required: shared tooling/runtime/test inputs changed.'
    return False, 'Native coverage not applicable to this diff; macOS tests were not run.'


def main():
    required, reason = select(
        Path.cwd(), os.environ['GITHUB_EVENT_NAME'],
        json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text()),
        os.environ['GITHUB_SHA'], os.environ['GITHUB_REF'],
        head_lookup=lambda number: github_pr_head(
            Path.cwd(), os.environ['GITHUB_SERVER_URL'],
            os.environ['GITHUB_REPOSITORY'], number,
        ),
    )
    with Path(os.environ['GITHUB_OUTPUT']).open('a') as output:
        output.write(f'required={str(required).lower()}\n')
    with Path(os.environ['GITHUB_STEP_SUMMARY']).open('a') as summary:
        summary.write(f'## Native macOS coverage\n\n{reason}\n')
    print(reason)


if __name__ == '__main__':
    main()
