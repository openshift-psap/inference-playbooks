#!/usr/bin/env python3
"""Discover merged PRs and trusted Forge comments, then import their evidence."""
import argparse
import json
import os
import re
import subprocess
from pathlib import Path

from fetch_forge_evidence import Client, import_parent, verify_pr_revision
from forge_admission import admitted_execution, load_admissions
from forge_report_selection import origin, selected_run


def github(endpoint, paginated=False):
    command = ['gh', 'api', endpoint]
    if paginated:
        command.extend(['--paginate', '--slurp'])
    value = json.loads(subprocess.run(command, check=True, capture_output=True, text=True).stdout)
    return [item for page in value for item in page] if paginated else value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pr-number', type=int)
    parser.add_argument('--before')
    parser.add_argument('--head', default='HEAD')
    parser.add_argument('--repo', type=Path, default=Path.cwd())
    parser.add_argument('--insecure', action='store_true')
    args = parser.parse_args()
    repository = os.environ['GITHUB_REPOSITORY']
    if args.pr_number:
        numbers = {args.pr_number}
    else:
        if not args.before or set(args.before) == {'0'}:
            raise ValueError('initial push needs explicit PR backfill')
        commits = subprocess.run(['git', 'rev-list', f'{args.before}..{args.head}'], check=True,
                                 capture_output=True, text=True).stdout.splitlines()
        numbers = {p['number'] for commit in commits
                   for p in github(f'repos/{repository}/commits/{commit}/pulls', True)
                   if p.get('merged_at') and p['base']['ref'] == 'main'}
    tracking_uri = os.environ['MLFLOW_TRACKING_URI']
    default_workspace = os.environ.get('MLFLOW_WORKSPACE', 'forge-sandbox')
    admissions, checked_inputs = None, {}
    for number in sorted(numbers):
        pr = github(f'repos/{repository}/pulls/{number}')
        if not pr.get('merged_at') or pr['base']['ref'] != 'main':
            raise ValueError(f'PR {number} is not merged to main')
        # Evidence PRs must not ingest themselves and create a recursive loop.
        if pr['head']['ref'].startswith('automation/forge-evidence'):
            continue
        comments = github(f'repos/{repository}/issues/{number}/comments', True)
        selected = selected_run(comments, tracking_uri, default_workspace)
        if selected is None:
            print(f'PR {number}: no trusted successful Forge comment; no import')
            continue
        revision = pr['head']['sha']
        subprocess.run(['git', 'fetch', 'origin', f'refs/pull/{number}/head'], check=True)
        repo = args.repo.resolve()
        if admissions is None:
            admissions = load_admissions(repo)
        run_id, comment_id, workspace = selected
        client = Client(tracking_uri, workspace, os.environ['MLFLOW_USERNAME'],
                        os.environ['MLFLOW_PASSWORD'], args.insecure)
        # Preserve metadata-only receipt hits even when a later merge of main
        # advanced the PR head after testing. Never relabel existing evidence.
        key = origin(client.uri), workspace, run_id
        known = getattr(admissions, 'known_sources', {}).get(key)
        if known is not None:
            if known[0] != number:
                raise ValueError('indexed Forge execution PR/revision attribution mismatch')
            revision = verify_pr_revision(repo, known[1], pr['head']['sha'])
        if admitted_execution(repo, admissions, client, run_id, revision, number, checked_inputs):
            print(f'PR {number}: selected execution already indexed; imported=0 indexed=1')
            continue
        import_parent(client, repo, run_id, revision, number, comment_id,
                      require_parent=True, admissions=admissions,
                      pr_head_revision=pr['head']['sha'] if known is None else None)
        print(f'PR {number}: selected execution imported; imported=1 indexed=0')


if __name__ == '__main__':
    main()
