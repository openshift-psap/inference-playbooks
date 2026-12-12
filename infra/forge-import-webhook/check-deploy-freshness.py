#!/usr/bin/env python3
"""Check that the approved importer revision is still current for deployment."""
import re
import subprocess
import sys

import yaml


WORKFLOW = '.github/workflows/deploy-forge-import-webhook.yml'
WATCH_PATTERN = re.compile(r'[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*(?:/\*\*)?')


def git(*args):
    return subprocess.check_output(['git', *args])


def watched_pathspecs(approved):
    workflow = yaml.load(git('show', f'{approved}:{WORKFLOW}'), Loader=yaml.BaseLoader)
    paths = workflow['on']['push']['paths']
    if not isinstance(paths, list) or WORKFLOW not in paths:
        raise ValueError('the deployment workflow must watch itself')
    pathspecs = []
    for path in paths:
        # The workflow uses only literal repo paths and recursive directory
        # patterns. Refuse additional Actions glob syntax instead of silently
        # translating it with different Git matching rules.
        if (not isinstance(path, str) or not WATCH_PATTERN.fullmatch(path)
                or {'.', '..'} & set(path.split('/'))):
            raise ValueError('unsupported importer deployment path pattern')
        magic = 'glob' if path.endswith('/**') else 'literal'
        pathspecs.append(f':(top,{magic}){path}')
    return pathspecs


def verify(approved):
    if not re.fullmatch(r'[0-9a-f]{40}', approved):
        raise ValueError('invalid approved commit SHA')
    if git('rev-parse', '--is-shallow-repository').strip() != b'false':
        raise ValueError('complete Git history is required')
    if git('rev-parse', '--verify', 'HEAD').strip().decode('ascii') != approved:
        raise ValueError('checkout does not match the approved commit')
    main = git('rev-parse', '--verify', 'refs/importer-deploy/main^{commit}').strip().decode('ascii')
    if subprocess.run(['git', 'merge-base', '--is-ancestor', approved, main]).returncode:
        raise ValueError('cannot verify that the approved commit is an ancestor of main')

    paths = watched_pathspecs(approved)
    # Walk main's first-parent history, including the changes each merge
    # brought to main. Topic-branch syncs can otherwise count changes that
    # were already part of the approved main revision. Disabling rename
    # detection checks both paths; NUL-delimited names remain bytes.
    changed = git('log', '--first-parent', '--full-history', '--diff-merges=first-parent', '--no-renames',
                  '--format=', '--name-only', '-z', f'{approved}..{main}', '--', *paths)
    # A net diff also catches merges that keep a first parent's different
    # inputs when the approved commit is in a non-first-parent history.
    if changed or git('diff', '--no-renames', '--name-only', '-z', approved, main, '--', *paths):
        raise ValueError('deployment inputs changed; approve the newer relevant main-push run')
    print(f'Approved commit {approved} is current for deployment at main snapshot {main}.')


if __name__ == '__main__':
    try:
        verify(sys.argv[1])
    except (IndexError, KeyError, OSError, ValueError, TypeError,
            subprocess.CalledProcessError, yaml.YAMLError) as error:
        sys.exit(f'Importer deployment refused: {error}')
