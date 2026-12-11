"""GitHub OIDC deployment workflow and identity-role contract."""
import fnmatch
import importlib.util
import re
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / '.github' / 'workflows' / 'deploy-forge-import-webhook.yml'
IDENTITY = ROOT / 'infra' / 'github-oidc' / 'forge-import-webhook-deploy-role.yaml'
SERVICE = ROOT / 'infra' / 'forge-import-webhook' / 'template.yaml'
BOOTSTRAP = ROOT / 'infra' / 'forge-import-webhook' / 'bootstrap-template.yaml'
BUILD = ROOT / 'infra' / 'forge-import-webhook' / 'build.py'
DOCS = ROOT / 'docs' / 'forge-import-webhook-aws.md'

DEPLOY_PATHS = {
    'infra/forge-import-webhook/**',
    'tools/forge_import_webhook/**',
    'tools/forge_import_check.py',
    'tools/forge_report_selection.py',
    '.github/workflows/deploy-forge-import-webhook.yml',
}
ENVIRONMENT = 'forge-import-webhook-production'


def load_yaml(path):
    class Loader(yaml.SafeLoader):
        pass

    def intrinsic(loader, node):
        if isinstance(node, yaml.SequenceNode):
            return loader.construct_sequence(node, deep=True)
        if isinstance(node, yaml.MappingNode):
            return loader.construct_mapping(node, deep=True)
        return loader.construct_scalar(node)

    for tag in ('!Ref', '!Sub', '!GetAtt', '!If', '!Equals', '!Not', '!Select',
                '!Join', '!FindInMap', '!Base64', '!GetAZs', '!ImportValue'):
        Loader.add_constructor(tag, intrinsic)
    return yaml.load(path.read_text(), Loader=Loader)


def workflow():
    return load_yaml(WORKFLOW)


def trigger(document):
    # PyYAML resolves the YAML 1.1 ``on`` key to boolean True.
    return document.get(True) or document.get('on')


def steps(document):
    for job in document['jobs'].values():
        yield from job.get('steps', [])


def actions(statement):
    value = statement['Action']
    return {value} if isinstance(value, str) else set(value)


def statements(role):
    for policy in role['Properties']['Policies']:
        yield from policy['PolicyDocument']['Statement']


def test_workflow_triggers_only_on_main_pushes_to_deploy_inputs():
    document = workflow()
    events = trigger(document)
    assert set(events) == {'push'}
    push = events['push']
    assert push['branches'] == ['main']
    assert set(push['paths']) == DEPLOY_PATHS
    assert 'schedule' not in document
    assert 'workflow_dispatch' not in document
    assert document['concurrency']['cancel-in-progress'] is False


def test_deploy_paths_cover_every_bundled_first_party_input():
    spec = importlib.util.spec_from_file_location('forge_import_build', BUILD)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    required = {path.relative_to(ROOT).as_posix() for path in module.TOOLS}
    required.add(module.PACKAGE.relative_to(ROOT).as_posix() + '/**')
    required.update({
        'infra/forge-import-webhook/build.py',
        'infra/forge-import-webhook/requirements.txt',
        'infra/forge-import-webhook/template.yaml',
        'infra/forge-import-webhook/bootstrap-template.yaml',
    })
    assert {Path(path).name for path in module.TOOLS} == {
        'forge_import_check.py', 'forge_report_selection.py'}

    def covered(path):
        return any(path == pattern or fnmatch.fnmatchcase(path, pattern)
                   for pattern in DEPLOY_PATHS)

    assert all(covered(path) for path in required), sorted(
        path for path in required if not covered(path))


def test_package_first_party_import_closure_is_packaged():
    import ast

    spec = importlib.util.spec_from_file_location('forge_import_build', BUILD)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    packaged = {'forge_import_webhook'}
    packaged |= {Path(path).stem for path in module.TOOLS}
    sources = list((ROOT / 'tools' / 'forge_import_webhook').glob('*.py'))
    sources += [ROOT / 'tools' / 'forge_import_check.py',
                ROOT / 'tools' / 'forge_report_selection.py']
    imported = set()
    for path in sources:
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split('.')[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                imported.add(node.module.split('.')[0])
    first_party = {name for name in imported
                   if name.startswith(('forge_', 'ingest_', 'recipe_', 'fetch_'))}
    assert first_party <= packaged, sorted(first_party - packaged)


def test_workflow_uses_oidc_without_static_keys_and_scopes_deploy_permissions():
    document = workflow()
    text = WORKFLOW.read_text()
    assert 'AWS_ACCESS_KEY_ID' not in text
    assert 'AWS_SECRET_ACCESS_KEY' not in text
    assert 'aws-access-key-id' not in text
    assert 'aws-secret-access-key' not in text
    assert 'secrets.' not in text
    assert 'pull_request_target' not in text

    assert document['permissions'] == {'contents': 'read'}
    package = document['jobs']['package']
    assert package['permissions'] == {'contents': 'read'}
    assert 'id-token' not in yaml.dump(package)
    deploy = document['jobs']['deploy']
    assert deploy['needs'] == 'package'
    assert deploy['environment'] == ENVIRONMENT
    assert deploy['permissions'] == {'contents': 'read', 'id-token': 'write'}
    assert 'refs/heads/main' in deploy['if']

    oidc = [step for step in deploy['steps']
            if step.get('uses', '').startswith('aws-actions/configure-aws-credentials@')]
    assert len(oidc) == 1
    assert oidc[0]['with']['role-to-assume'] == (
        '${{ vars.FORGE_WEBHOOK_DEPLOY_ROLE_ARN }}')
    assert oidc[0]['with']['aws-region'] == '${{ vars.FORGE_WEBHOOK_AWS_REGION }}'
    assert oidc[0]['with']['mask-aws-account-id'] is True

    for step in steps(document):
        uses = step.get('uses')
        if uses:
            assert re.fullmatch(r'[^@\s]+@[0-9a-f]{40}', uses), uses
        if uses and uses.startswith('actions/checkout@'):
            assert step['with']['persist-credentials'] is False


def test_workflow_deploys_both_stacks_only_through_the_role():
    document = workflow()
    text = WORKFLOW.read_text()
    deploy_steps = document['jobs']['deploy']['steps']
    scripts = '\n'.join(step.get('run', '') for step in deploy_steps)
    assert scripts.count('aws cloudformation deploy') == 2
    assert scripts.count('--role-arn "$CFN_ROLE_ARN"') == 2
    assert 'bootstrap-template.yaml' in scripts
    assert 'template.yaml' in scripts
    assert '--capabilities CAPABILITY_NAMED_IAM' in scripts
    assert 'LambdaPermissionsBoundaryArn="$LAMBDA_BOUNDARY_ARN"' in scripts
    assert 'FORGE_WEBHOOK_LAMBDA_BOUNDARY_ARN' in text
    assert 'aws cloudformation delete-stack' not in text
    assert '--profile' not in text
    assert 'GitHubAppSlug=psap-playbooks-evidence' in scripts
    assert 'ServiceVersion="$CODE_SHA"' in scripts
    assert 'LambdaCodeKey="forge-import-webhook/$CODE_SHA.zip"' in scripts
    assert 's3://$ARTIFACT_BUCKET/forge-import-webhook/$CODE_SHA.zip' in scripts
    assert 'aws s3 cp' in scripts
    assert '"$GITHUB_REPOSITORY"' in scripts


def test_workflow_refuses_to_redeploy_an_older_main_revision():
    document = workflow()
    scripts = '\n'.join(step.get('run', '') for step in steps(document))
    # A rerun keeps the original SHA; deploying after main advanced would roll
    # production back without a reviewed change.
    assert 'commits/main' in scripts
    assert '$head" != "$GITHUB_SHA' in scripts


def test_workflow_clears_a_removed_alarm_topic():
    document = workflow()
    scripts = '\n'.join(step.get('run', '') for step in steps(document))
    # Passing the empty value explicitly removes a topic that was cleared from
    # the variable instead of silently keeping the previous stack parameter.
    assert 'AlarmTopicArn="${ALARM_TOPIC_ARN:-}"' in scripts
    assert 'parameters+=(AlarmTopicArn=' not in scripts


def test_identity_trusts_the_environment_subject_and_not_a_branch():
    identity = load_yaml(IDENTITY)
    role = identity['Resources']['GitHubDeployRole']
    trust = role['Properties']['AssumeRolePolicyDocument']['Statement']
    assert len(trust) == 1
    statement = trust[0]
    assert statement['Action'] == 'sts:AssumeRoleWithWebIdentity'
    assert statement['Principal']['Federated'] == 'GitHubOidcProviderArn'
    conditions = statement['Condition']['StringEquals']
    assert conditions['token.actions.githubusercontent.com:aud'] == 'sts.amazonaws.com'
    assert conditions['token.actions.githubusercontent.com:sub'] == (
        'repo:${GitHubRepository}:environment:${EnvironmentName}')
    assert 'ref:refs/heads/main' not in conditions[
        'token.actions.githubusercontent.com:sub']
    assert identity['Parameters']['EnvironmentName']['Default'] == ENVIRONMENT
    assert identity['Parameters']['GitHubOidcProviderArn']['Description'].startswith(
        'Existing IAM OIDC provider')


def test_deploy_role_cannot_manage_iam_or_its_own_trust():
    identity = load_yaml(IDENTITY)
    role = identity['Resources']['GitHubDeployRole']
    deploy_actions = set()
    for statement in statements(role):
        deploy_actions |= actions(statement)
    assert 'iam:PassRole' in deploy_actions
    assert not {action for action in deploy_actions
                if action.startswith('iam:') and action != 'iam:PassRole'}
    assert 'cloudformation:CreateStack' in deploy_actions
    # GetTemplateSummary has no resource type, so it is a separate
    # account-scoped read rather than a stack-ARN statement.
    assert 'cloudformation:GetTemplateSummary' in deploy_actions
    assert 'cloudformation:DeleteStack' not in deploy_actions
    for statement in statements(role):
        if 'cloudformation:GetTemplateSummary' in actions(statement):
            assert statement['Resource'] == '*'
            assert statement['Condition']['StringEquals'][
                'aws:RequestedRegion'] == 'AWS::Region'

    for statement in statements(role):
        if 'iam:PassRole' in actions(statement):
            assert statement['Resource'] == 'CloudFormationExecutionRole.Arn'
            assert statement['Condition']['StringEquals']['iam:PassedToService'] == (
                'cloudformation.amazonaws.com')
        if 'cloudformation:CreateStack' in actions(statement):
            assert statement['Resource'] == [
                'arn:${AWS::Partition}:cloudformation:${AWS::Region}:${AWS::AccountId}:stack/${ArtifactStackName}/*',
                'arn:${AWS::Partition}:cloudformation:${AWS::Region}:${AWS::AccountId}:stack/${ServiceStackName}/*',
            ]


def test_execution_role_is_cloudformation_only_and_cannot_touch_identity_roles():
    identity = load_yaml(IDENTITY)
    parameters = identity['Parameters']
    service_stack = parameters['ServiceStackName']['Default']
    identity_prefix = parameters['IdentityRolePrefix']['Default']
    assert not identity_prefix.startswith(service_stack + '-')

    execution = identity['Resources']['CloudFormationExecutionRole']
    trust = execution['Properties']['AssumeRolePolicyDocument']['Statement'][0]
    assert trust['Principal']['Service'] == 'cloudformation.amazonaws.com'
    assert trust['Action'] == 'sts:AssumeRole'

    roles = [
        'arn:${AWS::Partition}:iam::${AWS::AccountId}:role/${ServiceStackName}-receiver-role',
        'arn:${AWS::Partition}:iam::${AWS::AccountId}:role/${ServiceStackName}-worker-role',
    ]
    managed = []
    passed = []
    for statement in statements(execution):
        if 'iam:PassRole' in actions(statement):
            passed.append(statement)
        if 'iam:CreateRole' in actions(statement):
            managed.append(statement)
    assert len(passed) == 1
    assert passed[0]['Resource'] == roles
    assert passed[0]['Condition']['StringEquals']['iam:PassedToService'] == (
        'lambda.amazonaws.com')
    assert len(managed) == 1
    assert managed[0]['Resource'] == roles
    assert managed[0]['Condition']['StringEquals']['iam:PermissionsBoundary'] == (
        'LambdaPermissionsBoundary')
    assert managed[0]['Condition']['StringEquals'][
        'aws:RequestTag/forge-import-managed'] == 'true'

    all_actions = set()
    for statement in statements(execution):
        all_actions |= actions(statement)
    assert 'iam:UpdateAssumeRolePolicy' not in all_actions
    assert 'iam:AttachRolePolicy' not in all_actions
    assert 'iam:CreatePolicy' not in all_actions
    # CloudFormation removes the boundary itself when a function role is
    # replaced; granting that action would let it strip the boundary from any
    # role that carries the managed tag.
    assert 'iam:DeleteRolePermissionsBoundary' not in all_actions

    assert execution['Properties']['RoleName'] == '${IdentityRolePrefix}-cfn-execution'
    assert identity['Resources']['GitHubDeployRole']['Properties']['RoleName'] == (
        '${IdentityRolePrefix}-github-deploy')

    for statement in statements(execution):
        if 'cloudformation:CreateStack' in actions(statement):
            raise AssertionError('execution role must not manage CloudFormation')


def test_generated_lambda_roles_are_named_and_have_a_permissions_boundary():
    service = load_yaml(SERVICE)
    roles = service['Resources']
    for resource, name in [('ReceiverRole', 'receiver'),
                           ('WorkerRole', 'worker')]:
        properties = roles[resource]['Properties']
        assert properties['RoleName'] == '${AWS::StackName}-' + name + '-role'
        assert properties['PermissionsBoundary'] == 'LambdaPermissionsBoundaryArn'
        tags = {tag['Key']: tag['Value'] for tag in properties['Tags']}
        assert tags['forge-import-managed'] == 'true'

    assert service['Parameters']['LambdaPermissionsBoundaryArn'][
        'AllowedPattern'] == '^arn:aws[a-zA-Z-]*:iam::[0-9]{12}:policy/.+$'


def test_permissions_boundary_caps_runtime_permissions():
    identity = load_yaml(IDENTITY)
    boundary = identity['Resources']['LambdaPermissionsBoundary']
    assert boundary['Type'] == 'AWS::IAM::ManagedPolicy'
    assert boundary['Properties']['ManagedPolicyName'] == (
        '${IdentityRolePrefix}-lambda-boundary')
    # AWS::IAM::ManagedPolicy does not accept Tags; a template that carries
    # them fails validation before any resource is updated.
    assert 'Tags' not in boundary['Properties']
    allowed = set()
    for statement in boundary['Properties']['PolicyDocument']['Statement']:
        assert statement['Effect'] == 'Allow'
        resources = statement['Resource']
        resources = resources if isinstance(resources, list) else [resources]
        assert '*' not in resources
        allowed |= actions(statement)
    assert allowed == {
        'logs:CreateLogStream', 'logs:PutLogEvents',
        'secretsmanager:GetSecretValue',
        'dynamodb:GetItem', 'dynamodb:UpdateItem',
        'sqs:SendMessage', 'sqs:ReceiveMessage', 'sqs:DeleteMessage',
        'sqs:GetQueueAttributes', 'sqs:ChangeMessageVisibility',
    }


def test_execution_role_resources_are_named_or_explicitly_broad_for_aws_limits():
    identity = load_yaml(IDENTITY)
    execution = identity['Resources']['CloudFormationExecutionRole']
    broad = []
    for statement in statements(execution):
        value = statement['Resource']
        resources = value if isinstance(value, list) else [value]
        if '*' in resources:
            broad.append(statement)
    assert len(broad) == 3
    assert any(actions(item) == {'logs:DescribeLogGroups'} for item in broad)
    assert any(actions(item) == {'secretsmanager:GetRandomPassword'}
               for item in broad)
    mappings = [item for item in broad
                if actions(item) == {'lambda:CreateEventSourceMapping'}]
    assert len(mappings) == 1
    assert mappings[0]['Condition']['ArnLike']['lambda:FunctionArn'] == (
        'arn:${AWS::Partition}:lambda:${AWS::Region}:${AWS::AccountId}:function:${ServiceStackName}-worker')


def test_execution_role_uses_exact_service_resource_names():
    identity = load_yaml(IDENTITY)
    execution = identity['Resources']['CloudFormationExecutionRole']
    resources = set()
    for statement in statements(execution):
        value = statement['Resource']
        values = value if isinstance(value, list) else [value]
        resources |= set(values)
    assert 'arn:${AWS::Partition}:lambda:${AWS::Region}:${AWS::AccountId}:function:${ServiceStackName}-receiver' in resources
    assert 'arn:${AWS::Partition}:lambda:${AWS::Region}:${AWS::AccountId}:function:${ServiceStackName}-worker' in resources
    assert 'arn:${AWS::Partition}:sqs:${AWS::Region}:${AWS::AccountId}:${ServiceStackName}-imports' in resources
    assert 'arn:${AWS::Partition}:sqs:${AWS::Region}:${AWS::AccountId}:${ServiceStackName}-dlq' in resources
    assert 'arn:${AWS::Partition}:dynamodb:${AWS::Region}:${AWS::AccountId}:table:${ServiceStackName}-idempotency' not in resources
    assert 'arn:${AWS::Partition}:dynamodb:${AWS::Region}:${AWS::AccountId}:table/${ServiceStackName}-idempotency' in resources
    assert 'arn:${AWS::Partition}:cloudwatch:${AWS::Region}:${AWS::AccountId}:alarm:${ServiceStackName}-receiver-errors' in resources
    assert 'arn:${AWS::Partition}:cloudwatch:${AWS::Region}:${AWS::AccountId}:alarm:${ServiceStackName}-queue-age' in resources
    assert 'arn:${AWS::Partition}:s3:::forge-import-webhook-artifacts-${AWS::AccountId}-${AWS::Region}' in resources
    assert 'arn:${AWS::Partition}:s3:::forge-import-webhook-artifacts-${AWS::AccountId}-${AWS::Region}/*' not in resources

    for statement in statements(execution):
        if 'apigateway:POST' in actions(statement):
            assert 'apigateway:Request/ApiName' in str(statement.get('Condition', {})) or \
                any('routes' in item or 'integrations' in item or 'stages' in item
                    or 'deployments' in item for item in (
                        statement['Resource'] if isinstance(statement['Resource'], list)
                        else [statement['Resource']]))


def test_execution_role_covers_exactly_the_stack_alarms():
    service = load_yaml(SERVICE)
    expected = {
        'ReceiverErrorsAlarm': '${AWS::StackName}-receiver-errors',
        'WorkerErrorsAlarm': '${AWS::StackName}-worker-errors',
        'WebhookFailureAlarm': '${AWS::StackName}-receiver-webhook-failed',
        'WorkerRecordRetryAlarm': '${AWS::StackName}-worker-record-retry',
        'QueueAgeAlarm': '${AWS::StackName}-queue-age',
        'DeadLetterAlarm': '${AWS::StackName}-dlq-not-empty',
    }
    alarms = {name: resource['Properties']['AlarmName']
              for name, resource in service['Resources'].items()
              if resource['Type'] == 'AWS::CloudWatch::Alarm'}
    assert alarms == expected

    identity = load_yaml(IDENTITY)
    execution = identity['Resources']['CloudFormationExecutionRole']
    alarm_arns = {
        'arn:${AWS::Partition}:cloudwatch:${AWS::Region}:${AWS::AccountId}:alarm:'
        + name.replace('${AWS::StackName}', '${ServiceStackName}')
        for name in alarms.values()
    }
    for action in ('cloudwatch:PutMetricAlarm', 'cloudwatch:DeleteAlarms',
                   'cloudwatch:DescribeAlarms'):
        allowed = [statement for statement in statements(execution)
                   if statement['Effect'] == 'Allow'
                   and any(fnmatch.fnmatchcase(action, pattern) for pattern in actions(statement))]
        assert len(allowed) == 1
        assert set(allowed[0]['Resource']) == alarm_arns


def test_worker_processes_one_queue_record_per_invocation():
    service = load_yaml(SERVICE)
    mapping = next(resource for resource in service['Resources'].values()
                   if resource['Type'] == 'AWS::Lambda::EventSourceMapping')
    # A batch shares the function timeout, so one slow import would let the
    # records behind it expire before they are handled.
    assert mapping['Properties']['BatchSize'] == 1



def test_templates_stay_within_the_inline_change_set_limit():
    # aws cloudformation deploy sends TemplateBody inline below 51,200 bytes.
    # Above that it uploads to an S3 template bucket the deploy role does not
    # control; fail here instead of failing mid-deployment.
    assert SERVICE.stat().st_size <= 51_200
    assert BOOTSTRAP.stat().st_size <= 51_200


def test_identity_and_bootstrap_agree_on_the_artifact_bucket():
    bucket = 'forge-import-webhook-artifacts-${AWS::AccountId}-${AWS::Region}'
    assert bucket in IDENTITY.read_text()
    assert bucket in BOOTSTRAP.read_text()


def test_execution_role_can_read_only_the_packaged_artifact_objects():
    identity = load_yaml(IDENTITY)
    execution = identity['Resources']['CloudFormationExecutionRole']
    reads = [statement for statement in statements(execution)
             if 's3:GetObject' in actions(statement)]
    assert len(reads) == 1
    # CloudFormation resolves the Lambda code URL through the task role, so
    # without this read the deploy fails after the package is uploaded.
    assert reads[0]['Action'] == 's3:GetObject'
    assert reads[0]['Resource'].endswith('/${ArtifactPrefix}*')
    assert 'forge-import-webhook-artifacts-${AWS::AccountId}-${AWS::Region}' in (
        reads[0]['Resource'])


def test_identity_tags_are_iam_safe():
    identity = load_yaml(IDENTITY)
    pattern = re.compile(r'^[\w\s_.:/=+\-@]*$')
    for resource in identity['Resources'].values():
        properties = resource.get('Properties', {})
        for tag in properties.get('Tags', []):
            assert pattern.fullmatch(tag['Key']), tag
            assert pattern.fullmatch(tag['Value']), tag
            assert '#' not in tag['Value']


def test_runbook_has_no_local_deployment_commands():
    text = DOCS.read_text()
    assert '--template-file' not in text
    assert 'aws cloudformation delete-stack' not in text
    assert 'aws s3 cp' not in text
    assert 'sam deploy' not in text
    assert 'No local `aws cloudformation deploy`' in text
    assert 'deploy-forge-import-webhook.yml' in text
    assert ENVIRONMENT in text
    assert 'infra/github-oidc/forge-import-webhook-deploy-role.yaml' in text
    assert 'FORGE_WEBHOOK_LAMBDA_BOUNDARY_ARN' in text
    assert 'forge-import-identity-lambda-boundary' in text
    assert 'prevent_self_review' in text
    assert 'forge-import-managed' in text
    for path in DEPLOY_PATHS:
        assert path in text
