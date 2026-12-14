"""Select the lightweight gate only when every PR change stays under plans/.

Plan documents are not deployment, manifest, or benchmark inputs. A diff that
touches anything else -- including both sides of a rename and any deletion --
keeps the ordinary full validation path. Events other than ``pull_request``
always take the full path, so main-branch and manual runs never lose coverage.
"""
import json
import os
import subprocess
from pathlib import Path

from ci_baseline import github_pr_head, resolve_baseline

PLANS = 'plans/'


def plans_only(paths):
    """Return True only for a nonempty diff made entirely of plans/ paths."""
    changed = [path for path in paths if path]
    return bool(changed) and all(path.startswith(PLANS) for path in changed)


def changed_paths(repo, base, head):
    """List both sides of every change; --no-renames never hides a move out."""
    output = subprocess.check_output([
        'git', '-C', str(repo), 'diff', '--name-only', '--no-renames', '-z',
        base, head, '--',
    ])
    return [path for path in output.decode().split('\0') if path]


def select(repo, event_name, event, sha, ref, head_lookup=None):
    """Return (plans_only, reason) for the tested PR merge or a full fallback."""
    if event_name != 'pull_request':
        return False, 'Full CI: plans-only selection applies to pull-request diffs only.'
    comparison = resolve_baseline(repo, event_name, event, sha, ref, head_lookup)
    paths = changed_paths(repo, comparison['base'], comparison['head'])
    if plans_only(paths):
        return True, (f'Plans-only diff ({len(paths)} path(s) under {PLANS}): build, '
                      'manifest, benchmark, and deployment jobs are skipped.')
    return False, 'Full CI: the diff changes at least one non-plans path.'


def main():
    """Write the classification for workflow conditions and the step summary."""
    plans, reason = select(
        Path.cwd(), os.environ['GITHUB_EVENT_NAME'],
        json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text()),
        os.environ['GITHUB_SHA'], os.environ['GITHUB_REF'],
        head_lookup=lambda number: github_pr_head(
            Path.cwd(), os.environ['GITHUB_SERVER_URL'],
            os.environ['GITHUB_REPOSITORY'], number,
        ),
    )
    with Path(os.environ['GITHUB_OUTPUT']).open('a') as output:
        output.write(f'plans_only={str(plans).lower()}\n')
    with Path(os.environ['GITHUB_STEP_SUMMARY']).open('a') as summary:
        summary.write(f'## Change scope\n\n{reason}\n')
    print(reason)


if __name__ == '__main__':
    main()
