#!/usr/bin/env python3
"""Trusted Forge report selection, shared by ingestion and the webhook worker.

This module deliberately depends only on the standard library so the AWS
webhook package can reuse the exact same selection interpretation without
pulling in YAML, JSON Schema, or Git tooling.
"""
import re
from datetime import datetime
from urllib.parse import parse_qs, urlparse


APPROVED_WORKSPACES = frozenset({'forge-sandbox', 'forge-inference-playbooks'})
TRUSTED_REPORT_BOT = 'psap-forge-bot[bot]'


def origin(uri):
    parsed = urlparse(uri)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('Forge origin must be HTTPS without credentials')
    return f'https://{parsed.netloc.lower()}'


def selected_run(comments, tracking_uri, default_workspace):
    """Select the latest trusted success report and its approved workspace."""
    reports = []
    for comment in comments:
        if comment.get('user', {}).get('login') != TRUSTED_REPORT_BOT:
            continue
        body = comment.get('body', '')
        if not re.search(r'\b(success|successful|succeeded|passed)\b', body, re.I):
            continue
        if re.search(r'\b(failed|failure|error|unsuccessful)\b', body, re.I):
            continue
        if re.search(r'\b(?:not|never)\s+(?:successful|succeeded|passed)\b', body, re.I):
            continue
        reports.append(comment)
    if not reports:
        return None
    report = max(reports, key=lambda c: (datetime.fromisoformat(c['created_at'].replace('Z', '+00:00')), c['id']))
    links = re.findall(r'\[(?:mlflow results|mlflow test results)\]\(([^)\n]*)\)', report['body'], re.I)
    if not links:
        raise ValueError('latest successful Forge report has no primary result link')
    runs = set()
    for url in links:
        parsed = urlparse(url)
        match = re.fullmatch(r'/experiments/[0-9]+/runs/([a-f0-9]{32})(?:/artifacts)?/?(?:\?[^#]*)?',
                             parsed.fragment)
        if (origin(url) != origin(tracking_uri) or parsed.query or
                parsed.path.rstrip('/') != urlparse(tracking_uri).path.rstrip('/') or not match):
            raise ValueError('latest successful Forge report has an invalid primary result link')
        query = parse_qs(parsed.fragment.partition('?')[2], keep_blank_values=True)
        workspaces = query.get('workspace', [default_workspace])
        if (len(workspaces) != 1 or not workspaces[0] or
                workspaces[0] not in APPROVED_WORKSPACES | {default_workspace}):
            raise ValueError('selected Forge report has an invalid or unapproved workspace')
        runs.add((match[1], workspaces[0]))
    if len(runs) != 1:
        raise ValueError('latest successful Forge report has ambiguous primary result links')
    run_id, workspace = runs.pop()
    return run_id, report['id'], workspace
