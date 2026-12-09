"""One targeted retry for hosted macOS acquisition failure; API metadata only."""
import json
import os
import re
import subprocess
from pathlib import Path

WORKFLOW = '.github/workflows/contributor-macos.yml'
JOB = 'contributor-bundles-macos'
ACQUISITION_ERROR = 'The job was not acquired by Runner of type hosted even after multiple attempts'
CAPACITY_NOTICE = 'Due to capacity constraints, jobs targeting macOS arm64 runners may experience longer queue times.'


def api(path, method='GET'):
    result = subprocess.check_output(['gh', 'api', '--method', method, path], text=True)
    return json.loads(result) if result.strip() else None


def pages(get, path, key=None):
    result = []
    for page in range(1, 101):
        data = get(f'{path}?per_page=100&page={page}')
        rows = data[key] if key else data
        result.extend(rows)
        if len(rows) < 100:
            return result
    raise ValueError('Pagination exceeded bound; refusing an incomplete decision')


def acquisition_failure(job, annotations):
    messages = {row.get('message') for row in annotations}
    return (job.get('name') == JOB
            and job.get('status') == 'completed'
            and job.get('conclusion') == 'cancelled'
            and job.get('runner_id') == 0
            and job.get('runner_name') == ''
            and job.get('steps') == []
            and 'macos-15' in job.get('labels', [])
            and ACQUISITION_ERROR in messages and CAPACITY_NOTICE in messages)


def current_revision(get, root, run):
    if run['event'] == 'pull_request':
        prs = run.get('pull_requests', [])
        # Missing association (possible for forks) is not permission to guess.
        if len(prs) != 1:
            return False
        pr = get(f"{root}/pulls/{int(prs[0]['number'])}")
        return (pr['state'] == 'open'
                and pr['head']['sha'] == run['head_sha']
                and pr['base']['repo']['full_name'] == run['repository']['full_name'])
    if run['event'] in ('push', 'schedule', 'workflow_dispatch'):
        # Only recover default-branch maintenance runs, not obsolete/manual refs.
        repo = get(root)
        branch = repo['default_branch']
        if run['head_branch'] != branch:
            return False
        from urllib.parse import quote
        head = get(f"{root}/git/ref/heads/{quote(branch, safe='')}")
        return head['object']['sha'] == run['head_sha']
    return False


def recover(event, repository, get=api, post=None):
    """Return a human-readable decision; fail closed on API/schema errors."""
    if post is None:
        post = lambda path: api(path, 'POST')
    source = event['workflow_run']
    root = f'repos/{repository}'
    run_id = int(source['id'])
    run_path = f'{root}/actions/runs/{run_id}'
    run = get(run_path)
    workflow = get(f'{root}/actions/workflows/contributor-macos.yml')
    if (run.get('repository', {}).get('full_name') != repository
            or run.get('workflow_id') != workflow['id']
            or run.get('path') != WORKFLOW
            or run.get('status') != 'completed'
            or run.get('conclusion') != 'failure'
            or run.get('run_attempt') != source['run_attempt']):
        return 'No retry: source identity/status/attempt changed or is not eligible.'
    attempt = int(run['run_attempt'])
    jobs = pages(get, f'{run_path}/attempts/{attempt}/jobs', 'jobs')
    matches = [job for job in jobs if job['name'] == JOB]
    if len(matches) != 1:
        return 'No retry: expected exactly one native macOS job.'
    job = matches[0]
    # The check-run ID is an independent API identity, not the Actions job ID.
    check_url = job.get('check_run_url', '')
    check = re.fullmatch(
        rf'https://api\.github\.com/{re.escape(root)}/check-runs/([1-9][0-9]*)',
        check_url,
    )
    if not check:
        return 'No retry: cannot verify the job check-run identity.'
    annotations = pages(get, f'{root}/check-runs/{check[1]}/annotations')
    if not acquisition_failure(job, annotations):
        return 'No retry: not a confirmed macOS acquisition failure; original result retained.'
    # The selector/tests must also pass. Never retry around a genuine failure.
    if any(other['conclusion'] not in ('success', 'skipped')
           for other in jobs if other['id'] != job['id']):
        return 'No retry: another job did not pass; investigate its original result.'
    link = f'https://github.com/{repository}/actions/runs/{run_id}'
    if attempt != 1:
        return (f'macOS infrastructure unavailable; tests not executed. Automatic retry '
                f'budget exhausted (attempt {attempt}). [Inspect and manually rerun the job]({link}).')
    if not current_revision(get, root, run):
        return 'No retry: PR/ref is closed, superseded, or cannot be verified.'
    # A manual rerun or newer completion may have raced metadata collection.
    latest = get(run_path)
    if latest['run_attempt'] != attempt or latest['status'] != 'completed':
        return 'No retry: another attempt has already started.'
    post(f"{root}/actions/jobs/{int(job['id'])}/rerun")
    return (f'macOS infrastructure unavailable; tests not executed on attempt 1. '
            f'Requested the single automatic retry of job {job["id"]}. '
            f'[Follow the actual test result]({link}); this recovery is not a test pass.')


def main():
    if os.environ['GITHUB_EVENT_NAME'] != 'workflow_run':
        raise SystemExit('Recovery requires a workflow_run event')
    event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())
    message = recover(event, os.environ['GITHUB_REPOSITORY'])
    print(message)
    with Path(os.environ['GITHUB_STEP_SUMMARY']).open('a') as summary:
        summary.write(f'## Native macOS infrastructure recovery\n\n{message}\n')


if __name__ == '__main__':
    main()
