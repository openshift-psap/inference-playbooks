#!/usr/bin/env python3
"""Publish mergeability of open pull requests against the base branch.

Runs from the default branch and treats pull request heads as data: it fetches
the head refs, trial-merges them with ``git merge-tree``, and executes nothing
from the pull requests. Each head gets a ``mergeability`` commit status and a
conflicting pull request gets one sticky comment listing the paths. None of it
is required for merging; the merge queue stays the gate.
"""
import argparse
import json
import subprocess
import sys

CONTEXT = 'mergeability'
MARKER = '<!-- mergeability-probe -->'
MAX_PATHS = 20
MAX_DESCRIPTION = 140
PAGE_SIZE = 100


def gh_api(endpoint, method='GET', fields=None):
    """Call the GitHub CLI and return decoded JSON, or None for an empty body."""
    command = ['gh', 'api', '-X', method, endpoint]
    for key, value in (fields or {}).items():
        command.extend(['-f', f'{key}={value}'])
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        detail = result.stderr.strip() or result.stdout.strip() or 'no error output'
        raise RuntimeError(f'gh api {endpoint} failed: {detail}')
    if not result.stdout.strip():
        return None
    return json.loads(result.stdout)


def list_pull_requests(repository, api=None):
    """Return every open pull request, one page at a time."""
    api = api or gh_api
    pulls, page = [], 1
    while True:
        batch = api(f'repos/{repository}/pulls?state=open&per_page={PAGE_SIZE}&page={page}')
        if not isinstance(batch, list):
            raise RuntimeError('pull request list is not an array')
        pulls.extend(batch)
        if len(batch) < PAGE_SIZE:
            return pulls
        page += 1


def probe_targets(pulls, authors=None):
    """Keep open, non-draft pull requests, optionally limited to chosen authors."""
    wanted = {author.lower() for author in authors} if authors else None
    targets = []
    for pull in pulls:
        if not isinstance(pull, dict) or pull.get('draft'):
            continue
        owner = pull.get('user')
        login = owner.get('login') if isinstance(owner, dict) else None
        if wanted is not None and (not isinstance(login, str) or login.lower() not in wanted):
            continue
        number = pull.get('number')
        head = pull.get('head')
        sha = head.get('sha') if isinstance(head, dict) else None
        if isinstance(number, bool) or not isinstance(number, int) or number < 1:
            continue
        if not isinstance(sha, str) or not sha:
            continue
        targets.append({'number': number, 'head': sha})
    return targets


def trial_merge(repo, base, head):
    """Return the paths a trial merge conflicts on, or [] when it is clean."""
    result = subprocess.run(
        ['git', '-C', str(repo), 'merge-tree', '--write-tree', '--name-only', '--no-messages',
         base, head],
        capture_output=True, text=True,
    )
    if result.returncode == 0:
        return []
    if result.returncode != 1:
        raise RuntimeError(f'git merge-tree failed: {result.stderr.strip()}')
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if not lines or len(lines[0].split()) != 1:
        raise RuntimeError('git merge-tree produced unexpected output')
    return sorted(lines[1:])


def description(paths, base_sha):
    """Describe the outcome within the commit status length limit."""
    if not paths:
        return f'Merges cleanly with {base_sha[:12]}'
    text = f'{len(paths)} conflicting file(s) with {base_sha[:12]}'
    return text[:MAX_DESCRIPTION]


def comment_body(base_sha, paths):
    """Build the sticky comment; the marker makes it findable for later edits."""
    shown = paths[:MAX_PATHS]
    listed = '\n'.join(f'- `{path}`' for path in shown) or '- (paths unavailable)'
    if len(paths) > MAX_PATHS:
        listed += f'\n- … and {len(paths) - MAX_PATHS} more'
    return '\n'.join([
        MARKER,
        '## Merge conflict with the base branch',
        '',
        f'`{base_sha}` no longer merges cleanly into this branch. The merge queue'
        ' cannot build a group from it, so it is worth resolving before you'
        ' promote the pull request.',
        '',
        listed,
        '',
        'This comment updates itself and is removed when the conflict clears.'
        ' No branch was modified and no workflow was started for this pull request.',
    ])


def publish_status(repository, sha, state, text, api=None, dry_run=False):
    """Publish the mergeability status on a head commit, skipping a no-op update."""
    api = api or gh_api
    if dry_run:
        return 'dry-run'
    current = api(f'repos/{repository}/commits/{sha}/status')
    seen = None
    if isinstance(current, dict):
        for status in current.get('statuses') or []:
            if isinstance(status, dict) and status.get('context') == CONTEXT:
                seen = status.get('state')
                break
    if seen == state:
        return 'unchanged'
    api(f'repos/{repository}/statuses/{sha}', 'POST', {
        'state': state, 'context': CONTEXT, 'description': text,
    })
    return 'published'


def find_comment(repository, number, api=None):
    """Return the existing probe comment id, if the bot posted one."""
    api = api or gh_api
    comments = api(f'repos/{repository}/issues/{number}/comments?per_page=100')
    if not isinstance(comments, list):
        raise RuntimeError('comment list is not an array')
    for comment in comments:
        if not isinstance(comment, dict):
            continue
        body = comment.get('body')
        user = comment.get('user')
        if isinstance(body, str) and body.startswith(MARKER):
            if isinstance(user, dict) and user.get('type') == 'Bot':
                return comment.get('id')
    return None


def sync_comment(repository, number, body, api=None, dry_run=False):
    """Create, update, or delete the sticky conflict comment."""
    api = api or gh_api
    if dry_run:
        return 'dry-run'
    existing = find_comment(repository, number, api)
    if body is None:
        if existing is not None:
            api(f'repos/{repository}/issues/comments/{existing}', 'DELETE')
            return 'removed'
        return 'none'
    if existing is None:
        api(f'repos/{repository}/issues/{number}/comments', 'POST', {'body': body})
        return 'created'
    api(f'repos/{repository}/issues/comments/{existing}', 'PATCH', {'body': body})
    return 'updated'


def probe(repository, repo, base='origin/main', remote='origin', authors=None,
          api=None, dry_run=False):
    """Publish mergeability for every target pull request; return per-PR results."""
    api = api or gh_api
    base_sha = subprocess.check_output(
        ['git', '-C', str(repo), 'rev-parse', base], text=True).strip()
    results = []
    for target in probe_targets(list_pull_requests(repository, api), authors):
        number = target['number']
        try:
            ref = f'refs/probe/pr-{number}'
            subprocess.run(
                ['git', '-C', str(repo), 'fetch', '--no-tags', '--quiet', remote,
                 f'refs/pull/{number}/head:{ref}'],
                check=True, capture_output=True, text=True,
            )
            paths = trial_merge(repo, base, ref)
            head = subprocess.check_output(
                ['git', '-C', str(repo), 'rev-parse', f'{ref}^{{commit}}'], text=True).strip()
            state = 'failure' if paths else 'success'
            status = publish_status(repository, head, state, description(paths, base_sha),
                                    api, dry_run)
            body = comment_body(base_sha, paths) if paths else None
            comment = sync_comment(repository, number, body, api, dry_run)
        except (RuntimeError, subprocess.CalledProcessError) as error:
            results.append({'number': number, 'error': str(error)})
            print(f'#{number}: probe failed: {error}', flush=True)
            continue
        results.append({'number': number, 'head': head, 'conflicts': paths,
                        'status': status, 'comment': comment})
        outcome = f'{len(paths)} conflict(s)' if paths else 'clean'
        print(f'#{number}: {outcome}; status {status}; comment {comment}', flush=True)
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repository', required=True, help='owner/repository')
    parser.add_argument('--repo', default='.', help='local clone used for trial merges')
    parser.add_argument('--base', default='origin/main', help='base ref to merge into each head')
    parser.add_argument('--remote', default='origin')
    parser.add_argument('--authors', default='',
                        help='comma-separated logins; empty probes every open pull request')
    parser.add_argument('--dry-run', action='store_true', help='report without publishing')
    args = parser.parse_args(argv)
    authors = [author.strip() for author in args.authors.split(',') if author.strip()]
    try:
        results = probe(args.repository, args.repo, args.base, args.remote, authors or None,
                        dry_run=args.dry_run)
    except (RuntimeError, ValueError, subprocess.CalledProcessError) as error:
        print(f'Mergeability probe failed: {error}', file=sys.stderr)
        return 1
    return 1 if any('error' in result for result in results) else 0


if __name__ == '__main__':
    raise SystemExit(main())
