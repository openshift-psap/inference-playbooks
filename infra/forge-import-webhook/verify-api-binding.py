#!/usr/bin/env python3
"""Verify API Gateway statements in the named CloudFormation execution policy."""
import fnmatch
import json
import re
import sys
from pathlib import Path

import yaml


IDENTITY = Path(__file__).resolve().parents[1] / 'github-oidc' / 'forge-import-webhook-deploy-role.yaml'


def expected_policy(api_id, partition, region):
    values = {'ForgeApiId': api_id, 'AWS::Partition': partition, 'AWS::Region': region}

    class BoundIdentityLoader(yaml.SafeLoader):
        pass

    def intrinsic(loader, tag, node):
        if tag == 'If':
            condition, bound, _ = loader.construct_sequence(node, deep=True)
            if condition == 'HasForgeApiId':
                return bound
        if tag == 'Ref':
            return values.get(loader.construct_scalar(node))
        if tag == 'Sub':
            return re.sub(r'\$\{([^}]+)\}', lambda match: values.get(match[1], match[0]),
                          loader.construct_scalar(node))
        return None

    BoundIdentityLoader.add_multi_constructor('!', intrinsic)
    identity = yaml.load(IDENTITY.read_text(encoding='utf-8'), Loader=BoundIdentityLoader)
    policies = identity['Resources']['CloudFormationExecutionRole']['Properties']['Policies']
    return next(policy['PolicyDocument'] for policy in policies
                if policy['PolicyName'] == 'service-stack-resources')


def api_statements(policy):
    statements = []
    for statement in policy['Statement']:
        if statement is None:  # AWS::NoValue for a bootstrap-only statement.
            continue
        action = statement.get('Action', [])
        if isinstance(action, str):
            action = [action]
        if 'NotAction' not in statement and not any(
                fnmatch.fnmatchcase('apigateway', name.lower().split(':', 1)[0]) for name in action):
            continue
        canonical = dict(statement)
        for field in ('Action', 'Resource'):
            value = canonical.get(field)
            if isinstance(value, str):
                canonical[field] = [value]
            elif isinstance(value, list):
                canonical[field] = sorted(value)
        statements.append(json.dumps(canonical, sort_keys=True))
    return sorted(statements)


if __name__ == '__main__':
    reviewed = api_statements(expected_policy(*sys.argv[1:]))
    applied = api_statements(json.load(sys.stdin))
    if not reviewed or applied != reviewed:
        sys.exit('The execution role policy does not match the reviewed API Gateway scope.')
