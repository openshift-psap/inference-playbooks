#!/usr/bin/env python3
"""Run cfn-lint, except the exact provider-required stage TagResource warning.

No resource-wide or rule-wide suppression: any changed grant or other finding
still fails. See docs/importer-service-recovery.md for the provider discrepancy.
Requires cfn-lint and PyYAML in the invoking environment.
"""
import json
from pathlib import Path
import subprocess
import sys

import yaml

ROOT = Path(__file__).resolve().parents[2]
IDENTITY = 'infra/github-oidc/forge-import-webhook-deploy-role.yaml'


class Loader(yaml.SafeLoader):
    pass


def intrinsic(loader, tag, node):
    value = (loader.construct_sequence(node, deep=True)
             if isinstance(node, yaml.SequenceNode) else loader.construct_scalar(node))
    return {tag if tag == 'Ref' else 'Fn::' + tag: value}


Loader.add_multi_constructor('!', intrinsic)


def expected_exception(finding, identity):
    path = finding.get('Location', {}).get('Path', [])
    prefix = ['Resources', 'CloudFormationExecutionRole', 'Properties',
              'Policies', 0, 'PolicyDocument', 'Statement']
    if (finding.get('Filename') != IDENTITY or finding.get('Rule', {}).get('Id') != 'W3037'
            or finding.get('Level') != 'Warning' or path[:7] != prefix
            or len(path) != 11 or path[8:] != ['Fn::If', 1, 'Action']
            or not isinstance(path[7], int)):
        return False
    policies = identity['Resources']['CloudFormationExecutionRole']['Properties']['Policies']
    if policies[0]['PolicyName'] != 'service-stack-resources':
        return False
    entries = policies[0]['PolicyDocument']['Statement']
    if not 0 <= path[7] < len(entries):
        return False
    return entries[path[7]] == {'Fn::If': [
        'HasForgeApiId',
        {'Sid': 'ApiGatewayStageCreateTag', 'Effect': 'Allow',
         'Action': 'apigateway:TagResource',
         'Resource': {'Fn::Sub': 'arn:${AWS::Partition}:apigateway:${AWS::Region}::/apis/${ForgeApiId}/stages'},
         'Condition': {'StringEquals': {'aws:RequestedRegion': {'Ref': 'AWS::Region'}}}},
        {'Ref': 'AWS::NoValue'},
    ]}


def main():
    templates = [IDENTITY, *[str(path.relative_to(ROOT)) for path in
                            sorted((ROOT / 'infra/forge-import-webhook').glob('*template.yaml'))]]
    result = subprocess.run(['cfn-lint', '--format', 'json', *templates],
                            cwd=ROOT, text=True, capture_output=True)
    if result.stderr:
        print(result.stderr, file=sys.stderr)
    findings = json.loads(result.stdout)
    identity = yaml.load((ROOT / IDENTITY).read_text(), Loader=Loader)
    remaining = [finding for finding in findings if not expected_exception(finding, identity)]
    for finding in findings:
        if expected_exception(finding, identity):
            print('Reviewed W3037 exception: bound ApiGatewayStageCreateTag.Action only.')
    if remaining:
        print(json.dumps(remaining, indent=2))
    return 1 if remaining or (result.returncode and not findings) else 0


if __name__ == '__main__':
    sys.exit(main())
