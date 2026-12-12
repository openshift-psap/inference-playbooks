"""GitHub OIDC deployment workflow and identity-role contract."""
import fnmatch
import importlib.util
import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from forge_import_webhook.settings import WorkerSettings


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
    'infra/github-oidc/forge-import-webhook-deploy-role.yaml',
    '.github/workflows/deploy-forge-import-webhook.yml',
}
ENVIRONMENT = 'forge-import-webhook-production'
API_ID = 'a1bcdef2gh'
API_ARN = 'arn:${AWS::Partition}:apigateway:${AWS::Region}::/apis/'
TAG_ARN = ('arn:${AWS::Partition}:apigateway:${AWS::Region}::/tags/'
           'arn%3A${AWS::Partition}%3Aapigateway%3A${AWS::Region}%3A%3A%2Fv2%2Fapis%2F')

# A complete, legit worker environment with placeholder identifiers only;
# no secret values. Isolated from the process environment so each settings
# test controls every variable it asserts on.
WORKER_ENV = {
    'GITHUB_REPOSITORY': 'openshift-psap/inference-playbooks',
    'FORGE_INGEST_APP_SLUG': 'psap-playbooks-evidence',
    'GITHUB_APP_CLIENT_ID': 'Iv1.example0000',
    'APP_CREDENTIALS_SECRET_ARN': (
        'arn:aws:secretsmanager:us-east-1:123456789012:'
        'secret:forge-import-webhook-app-aaaa'),
    'DISPATCH_SECRET_ARN': (
        'arn:aws:secretsmanager:us-east-1:123456789012:'
        'secret:forge-import-webhook-dispatch-bbbb'),
    'QUEUE_URL': ('https://sqs.us-east-1.amazonaws.com/123456789012/'
                  'forge-import-webhook-production-imports'),
    'IDEMPOTENCY_TABLE': 'forge-import-webhook-production-idempotency',
    'IMPORT_WORKFLOW': 'benchmark-import-pr.yml',
    'MLFLOW_TRACKING_URI': 'https://mlflow.example.com',
}

WORKER_ENV_NAMES = (
    'GITHUB_REPOSITORY', 'FORGE_INGEST_APP_SLUG', 'GITHUB_APP_CLIENT_ID',
    'GITHUB_INSTALLATION_ID', 'APP_CREDENTIALS_SECRET_ARN',
    'DISPATCH_SECRET_ARN', 'QUEUE_URL', 'IDEMPOTENCY_TABLE',
    'IMPORT_WORKFLOW', 'DISPATCH_REF', 'MLFLOW_TRACKING_URI',
    'MLFLOW_WORKSPACE', 'MAX_PAYLOAD_BYTES', 'MAX_DISPATCH_ATTEMPTS',
    'RECONCILE_DELAY_SECONDS', 'DELIVERY_TTL_SECONDS', 'SERVICE_VERSION',
    'LOG_LEVEL', 'IMPORT_BUTTON_ENABLED',
)

# The workflow steps under test are executed verbatim under bash with a
# stubbed ``aws``; no network, live AWS account, or credentials are used.
STUB_AWS = '''#!/usr/bin/env bash
aws() { printf '%s\\n' "$*"; }
'''

STUB_STS = '''#!/usr/bin/env bash
aws() {
  case "$*" in
    *get-caller-identity*)
      printf '%s\\t%s\\n' "$STS_ACCOUNT" "$STS_ARN"
      ;;
    *)
      echo "::error::unexpected aws call: $*" >&2
      return 1
      ;;
  esac
}
'''

STUB_BINDING = '''#!/usr/bin/env bash
aws() {
  printf '%s\\n' "$*" >&2
  case "$1 $2" in
    "cloudformation describe-stacks") printf '%s\\n' "$STACK_OUTPUTS" ;;
    "iam get-role-policy") printf '%s\\n' "$APPLIED_POLICY" ;;
    *) return 1 ;;
  esac
}
'''

# Simulates the bootstrap stack lifecycle: deploy, status reads (counted via
# COUNT_FILE because the step captures each call in a command substitution),
# the previous-template retry, and the completion waiter.
STUB_BOOTSTRAP = '''#!/usr/bin/env bash
aws() {
  printf '%s\\n' "$*" >&2
  case "$1 $2" in
    "cloudformation deploy")
      return "${DEPLOY_RC:-0}"
      ;;
    "cloudformation describe-stacks")
      count=$(( $(cat "$COUNT_FILE" 2>/dev/null || echo 0) + 1 ))
      echo "$count" > "$COUNT_FILE"
      if [ "$count" -eq 1 ]; then
        printf '%s\\n' "${FIRST_STATUS:-CREATE_COMPLETE}"
      else
        printf '%s\\n' "${FINAL_STATUS:-CREATE_COMPLETE}"
      fi
      ;;
    "cloudformation update-stack")
      return "${RETRY_RC:-0}"
      ;;
    "cloudformation wait")
      return "${WAIT_RC:-0}"
      ;;
    *)
      echo "::error::unexpected aws call: $*" >&2
      return 1
      ;;
  esac
}
'''

DEPLOY_ENV = {
    'GITHUB_REPOSITORY': 'openshift-psap/inference-playbooks',
    'APP_CLIENT_ID': 'Iv1.example0000',
    'INSTALLATION_ID': '12345678',
    'APP_SECRET_ARN': ('arn:aws:secretsmanager:us-east-1:123456789012:'
                       'secret:forge-import-webhook-app-aaaa'),
    'MLFLOW_TRACKING_URI': 'https://mlflow.example.com',
    'MLFLOW_WORKSPACE': 'default',
    'ARTIFACT_BUCKET': 'forge-import-webhook-artifacts-123456789012-us-east-1',
    'FORGE_API_ID': API_ID,
    'CODE_SHA': '0123456789abcdef0123456789abcdef01234567',
    'LAMBDA_BOUNDARY_ARN': ('arn:aws:iam::123456789012:policy/'
                            'forge-import-identity-lambda-boundary'),
    'AWS_REGION': 'us-east-1',
    'CFN_ROLE_ARN': ('arn:aws:iam::123456789012:role/'
                     'forge-import-identity-cfn-execution'),
}


def run_deploy_step(name, *, cwd, env, harness):
    """Execute one parsed deploy step's real bash script with the harness."""
    document = workflow()
    script = next(step['run'] for step in document['jobs']['deploy']['steps']
                  if step.get('name') == name)
    return subprocess.run(
        ['bash', '-c', harness + script],
        cwd=str(cwd),
        env={'PATH': os.environ['PATH'], **env},
        capture_output=True, text=True)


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


def statements(role, *, bound_api=False):
    for policy in role['Properties']['Policies']:
        for statement in policy['PolicyDocument']['Statement']:
            if isinstance(statement, list):
                condition, bound, bootstrap = statement
                assert condition == 'HasForgeApiId'
                statement = bound if bound_api else bootstrap
            if statement != 'AWS::NoValue':
                yield statement


def api_statements(identity, *, bound_api):
    role = identity['Resources']['CloudFormationExecutionRole']
    return {item['Sid']: item for item in statements(role, bound_api=bound_api)
            if any(action.startswith('apigateway:') for action in actions(item))}


@pytest.fixture
def worker_env(monkeypatch):
    """Isolate the worker settings environment; returns monkeypatch."""
    for name in WORKER_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    for name, value in WORKER_ENV.items():
        monkeypatch.setenv(name, value)
    return monkeypatch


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


def test_identity_template_is_watched_as_one_exact_path():
    # An identity-source change must retrigger the approval-gated workflow,
    # but only the reviewed template file itself; a directory glob would
    # widen the trigger to unrelated identity material. The workflow still
    # never applies the identity template.
    document = workflow()
    push_paths = trigger(document)['push']['paths']
    identity_path = 'infra/github-oidc/forge-import-webhook-deploy-role.yaml'
    assert identity_path in push_paths
    assert not [path for path in push_paths
                if path.startswith('infra/github-oidc/') and '*' in path]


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
        'infra/forge-import-webhook/verify-api-binding.py',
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
    assert scripts.count('aws cloudformation deploy') == 3
    # Three phase deploys plus the bootstrap's previous-template retry: every stack
    # write passes the same approved CloudFormation execution role.
    assert scripts.count('--role-arn "$CFN_ROLE_ARN"') == 4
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
    assert 'ForgeApiId="$FORGE_API_ID"' in scripts


def test_bootstrap_precedes_and_gates_every_service_step():
    deploy_steps = workflow()['jobs']['deploy']['steps']
    by_name = {step['name']: step for step in deploy_steps}
    gate = "${{ steps.bootstrap.outputs.ready == 'true' && steps.settings.outputs.phase == 'service' }}"
    bootstrap = by_name['Deploy the artifact bucket and retained HTTP API']
    binding = by_name['Resolve bootstrap outputs and verify the API binding']
    assert 'if' not in bootstrap and 'if' not in binding
    assert not {'APP_SECRET_ARN', 'MLFLOW_TRACKING_URI'} & by_name[
        'Refuse missing bootstrap settings']['env'].keys()
    for name in ('Refuse missing service settings', 'Refuse an App secret outside the deployment identity',
                 'Download the built package', 'Upload the content-addressed Lambda package',
                 'Deploy or update the service stack', 'Record the public endpoint'):
        step = by_name[name]
        assert deploy_steps.index(bootstrap) < deploy_steps.index(binding) < deploy_steps.index(step)
        assert step['if'] == gate
    assert by_name['Deploy or update the service stack']['env']['FORGE_API_ID'] == (
        '${{ steps.bootstrap.outputs.api_id }}')


def test_bootstrap_step_retries_only_a_stalled_failed_stack(tmp_path):
    # The permissions-only recovery (review finding 4889104625): a failed
    # deploy exits without an in-run retry; only a deploy that exits 0 on an
    # empty changeset while the stack is still failed gets one rollback-
    # disabled previous-template update, and the final status gates the run.
    name = 'Deploy the artifact bucket and retained HTTP API'
    script = next(step['run'] for step in workflow()['jobs']['deploy']['steps']
                  if step.get('name') == name)
    assert 'delete-stack' not in script
    assert 'use-previous-template' in script
    assert '--disable-rollback' in script
    # The deploy role keeps no destructive stack permission for the retry.
    assert 'cloudformation:DeleteStack' not in IDENTITY.read_text()

    counter = tmp_path / 'describe-count'

    def run(**overrides):
        return run_deploy_step(name, cwd=ROOT, harness=STUB_BOOTSTRAP,
                               env={'COUNT_FILE': str(counter),
                                    'AWS_REGION': DEPLOY_ENV['AWS_REGION'],
                                    'CFN_ROLE_ARN': DEPLOY_ENV['CFN_ROLE_ARN'],
                                    **overrides})

    def calls(result):
        return [line for line in result.stderr.splitlines()
                if line.startswith('cloudformation')]

    # A fresh or unchanged successful stack completes without a retry, and
    # every call stays on the bootstrap stack: no API or service exec.
    for status in ('CREATE_COMPLETE', 'UPDATE_COMPLETE'):
        counter.unlink(missing_ok=True)
        result = run(FIRST_STATUS=status)
        assert result.returncode == 0, result.stdout + result.stderr
        assert not [line for line in calls(result) if 'update-stack' in line]
        for line in calls(result):
            assert '--stack-name forge-import-webhook-artifacts' in line
        deploy = next(line for line in calls(result) if 'deploy' in line)
        assert '--disable-rollback' in deploy
        assert '--no-fail-on-empty-changeset' in deploy

    # The stalled case: the deploy exits 0 on the empty changeset while the
    # stack is still failed; one previous-template retry runs and the final
    # status decides.
    counter.unlink(missing_ok=True)
    result = run(FIRST_STATUS='CREATE_FAILED', FINAL_STATUS='UPDATE_COMPLETE')
    assert result.returncode == 0, result.stdout + result.stderr
    retried = [line for line in calls(result) if 'update-stack' in line]
    assert len(retried) == 1
    assert '--use-previous-template' in retried[0]
    assert '--disable-rollback' in retried[0]
    assert any('wait stack-update-complete' in line for line in calls(result))
    for line in calls(result):
        assert '--stack-name forge-import-webhook-artifacts' in line

    # A failing retry propagates instead of looping or waiting.
    counter.unlink(missing_ok=True)
    result = run(FIRST_STATUS='CREATE_FAILED', RETRY_RC='1')
    assert result.returncode == 1
    assert not [line for line in calls(result) if 'wait' in line]

    # A retry that leaves the stack failed fails closed.
    counter.unlink(missing_ok=True)
    result = run(FIRST_STATUS='CREATE_FAILED', FINAL_STATUS='CREATE_FAILED')
    assert result.returncode == 1
    assert '::error::the bootstrap stack did not complete: CREATE_FAILED' in (
        result.stdout)

    # An unsupported status never retries and fails closed.
    counter.unlink(missing_ok=True)
    result = run(FIRST_STATUS='ROLLBACK_COMPLETE')
    assert result.returncode == 1
    assert '::error::the bootstrap stack did not complete: ROLLBACK_COMPLETE' in (
        result.stdout)
    assert not [line for line in calls(result) if 'update-stack' in line]

    # A real deploy failure exits immediately: no status read, no retry.
    counter.unlink(missing_ok=True)
    result = run(DEPLOY_RC='1')
    assert result.returncode == 1
    assert len(calls(result)) == 1
    assert 'deploy' in calls(result)[0]


def test_stage_proof_preserves_stage_identity_properties_and_parameter_refs():
    # Preserve intrinsic tags too: a literal "ForgeApiId" must not pass as !Ref.
    spec = importlib.util.spec_from_file_location(
        'template_lint', ROOT / 'infra/forge-import-webhook/lint-templates.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    full = yaml.load(SERVICE.read_text(), Loader=module.Loader)
    proof = yaml.load((SERVICE.parent / 'stage-proof-template.yaml').read_text(),
                      Loader=module.Loader)
    assert set(proof) == {'AWSTemplateFormatVersion', 'Description', 'Parameters', 'Resources'}
    assert set(proof['Resources']) == {'HttpApiStage'}
    assert proof['Parameters'] == {'ForgeApiId': full['Parameters']['ForgeApiId']}
    expected = dict(full['Resources']['HttpApiStage'])
    expected.pop('DependsOn')
    expected['Properties'] = dict(expected['Properties'])
    expected['Properties'].pop('RouteSettings')
    assert proof['Resources']['HttpApiStage'] == expected
    assert expected['Properties']['AutoDeploy'] is True


@pytest.mark.parametrize('phase', ['stage-proof', 'service', '', 'SERVICE', None])
def test_reviewed_phase_enum_fails_closed(tmp_path, phase):
    destination = tmp_path / SERVICE.relative_to(ROOT)
    destination.parent.mkdir(parents=True)
    text = SERVICE.read_text()
    text, replacements = re.subn(
        r'^    Phase: .*\n',
        '' if phase is None else f'    Phase: {json.dumps(phase)}\n',
        text, flags=re.MULTILINE)
    assert replacements == 1
    destination.write_text(text)
    output = tmp_path / 'outputs'
    result = run_deploy_step('Read the reviewed deployment settings', cwd=tmp_path,
                             env={'GITHUB_OUTPUT': str(output)}, harness='')
    assert (result.returncode == 0) == (phase in ('stage-proof', 'service'))
    if result.returncode == 0:
        assert f'phase={phase}' in output.read_text()


def test_phase_guards_and_preservation_flags():
    steps = workflow()['jobs']['deploy']['steps']
    by_name = {step['name']: step for step in steps}
    proof = by_name['Deploy the stage proof']
    assert proof['if'] == (
        "${{ steps.bootstrap.outputs.ready == 'true' && steps.settings.outputs.phase == 'stage-proof' }}")
    assert set(proof['env']) == {'AWS_REGION', 'CFN_ROLE_ARN', 'FORGE_API_ID'}
    assert proof['env']['FORGE_API_ID'] == '${{ steps.bootstrap.outputs.api_id }}'
    assert steps.index(by_name['Resolve bootstrap outputs and verify the API binding']) < (
        steps.index(by_name['Check the existing service stack before deployment'])) < steps.index(proof)
    for name in ('Deploy the stage proof', 'Deploy or update the service stack'):
        script = by_name[name]['run']
        assert '--disable-rollback' in script
        assert '--stack-name forge-import-webhook \\' in script
        assert 'delete-stack' not in script and 'update-stack' not in script
    assert 'not operational' in proof['run']


STUB_SERVICE_PREFLIGHT = r'''
aws() {
  printf '%s\n' "$*" >&2
  case "$1 $2" in
    "cloudformation describe-stacks")
      if [ -n "${ERROR:-}" ]; then
        printf '%s\n' "$ERROR" >&2
        return 1
      fi
      printf '%s\n' "$STATUS" ;;
    "cloudformation get-template") printf '%s\n' "$TEMPLATE" ;;
    *) return 99 ;;
  esac
}
'''


@pytest.mark.parametrize('phase', ['stage-proof', 'service'])
@pytest.mark.parametrize('status', [
    'CREATE_COMPLETE', 'UPDATE_COMPLETE', 'ROLLBACK_COMPLETE', 'CREATE_FAILED',
    'UPDATE_FAILED', 'ROLLBACK_FAILED', 'UPDATE_IN_PROGRESS', 'UNKNOWN',
])
def test_service_preflight_refuses_failed_or_busy_stacks(tmp_path, phase, status):
    result = run_deploy_step('Check the existing service stack before deployment',
                             cwd=tmp_path, harness=STUB_SERVICE_PREFLIGHT, env={
                                 'AWS_REGION': 'us-east-1', 'PHASE': phase, 'STATUS': status,
                                 'TEMPLATE': json.dumps({'Resources': {
                                     'HttpApiStage': {'Type': 'AWS::ApiGatewayV2::Stage'}}}),
                             })
    assert (result.returncode == 0) == (status in ('CREATE_COMPLETE', 'UPDATE_COMPLETE'))
    if status == 'ROLLBACK_COMPLETE':
        assert 'separate authorization for normal deletion' in result.stdout
    assert 'delete-stack' not in result.stderr and 'update-stack' not in result.stderr


def test_preflight_distinguishes_absence_from_denied_and_prevents_service_downgrade(tmp_path):
    env = {'AWS_REGION': 'us-east-1', 'PHASE': 'stage-proof', 'STATUS': 'CREATE_COMPLETE'}
    name = 'Check the existing service stack before deployment'
    for error, success in [
        ('An error occurred (ValidationError) when calling the DescribeStacks operation: '
         'Stack with id forge-import-webhook does not exist', True),
        # AWS CLI stderr from run 48878420013 includes a prefix and blank lines.
        ('\naws: [ERROR]: An error occurred (ValidationError) when calling the '
         'DescribeStacks operation: Stack with id forge-import-webhook does not exist\n\n', True),
        ('aws: [ERROR]: An error occurred (ValidationError) when calling the '
         'DescribeStacks operation: Stack with id another-stack does not exist', False),
        ('aws: [ERROR]: An error occurred (AccessDenied) when calling the '
         'DescribeStacks operation: Stack with id forge-import-webhook does not exist', False),
        ('AccessDenied: An error occurred (ValidationError) when calling the '
         'DescribeStacks operation: Stack with id forge-import-webhook does not exist', False),
        ('AccessDenied', False),
        ('Network unavailable', False),
    ]:
        result = run_deploy_step(name, cwd=tmp_path, harness=STUB_SERVICE_PREFLIGHT,
                                 env={**env, 'ERROR': error})
        assert (result.returncode == 0) == success
    for template in ({'Resources': {'WorkerFunction': {'Type': 'AWS::Lambda::Function'}}},
                     {'Resources': {'HttpApiStage': {'Type': 'AWS::Lambda::Function'}}}):
        result = run_deploy_step(name, cwd=tmp_path, harness=STUB_SERVICE_PREFLIGHT,
                                 env={**env, 'TEMPLATE': json.dumps(template)})
        assert result.returncode != 0
        assert 'refuses to replace' in result.stderr


@pytest.mark.parametrize('status,deploy_rc,success', [
    ('CREATE_COMPLETE', '0', True), ('UPDATE_COMPLETE', '0', True),
    ('CREATE_FAILED', '0', False), ('CREATE_FAILED', '1', False),
])
def test_stage_proof_deploy_requires_completion_without_retry(tmp_path, status, deploy_rc, success):
    result = run_deploy_step('Deploy the stage proof', cwd=tmp_path, harness=STUB_BOOTSTRAP,
                             env={**DEPLOY_ENV, 'COUNT_FILE': str(tmp_path / 'count'),
                                  'FIRST_STATUS': status, 'DEPLOY_RC': deploy_rc})
    assert (result.returncode == 0) == success
    assert 'update-stack' not in result.stderr
    assert ('not operational' in result.stdout) == success
    if deploy_rc == '1':
        assert 'describe-stacks' not in result.stderr


def test_cfn_lint_exception_is_only_the_exact_bound_stage_action():
    import copy
    spec = importlib.util.spec_from_file_location(
        'template_lint', ROOT / 'infra/forge-import-webhook/lint-templates.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    identity = yaml.load(IDENTITY.read_text(), Loader=module.Loader)
    entries = identity['Resources']['CloudFormationExecutionRole']['Properties'][
        'Policies'][0]['PolicyDocument']['Statement']
    index = next(i for i, entry in enumerate(entries)
                 if entry.get('Fn::If', [None, {}])[1].get('Sid') == 'ApiGatewayStageCreateTag')
    finding = {'Filename': module.IDENTITY, 'Level': 'Warning', 'Rule': {'Id': 'W3037'},
               'Location': {'Path': ['Resources', 'CloudFormationExecutionRole', 'Properties',
                                    'Policies', 0, 'PolicyDocument', 'Statement',
                                    index, 'Fn::If', 1, 'Action']}}
    assert module.expected_exception(finding, identity)
    for field, value in [('Action', 'apigateway:*'), ('Resource', '*'), ('Condition', {})]:
        changed = copy.deepcopy(identity)
        changed['Resources']['CloudFormationExecutionRole']['Properties']['Policies'][0][
            'PolicyDocument']['Statement'][index]['Fn::If'][1][field] = value
        assert not module.expected_exception(finding, changed)
    for field, value in [('Filename', 'other.yaml'), ('Rule', {'Id': 'E3001'}),
                         ('Location', {'Path': finding['Location']['Path'][:-1] + ['Resource']})]:
        assert not module.expected_exception({**finding, field: value}, identity)


@pytest.mark.parametrize(('reviewed', 'live', 'grant', 'ready'), [
    ('', API_ID, 'none', False),
    (API_ID, API_ID, 'exact', True),
    (API_ID, API_ID, 'none', None),
    (API_ID, API_ID, 'legacy_wildcard', None),
    (API_ID, API_ID, 'other_api', None),
    (API_ID, API_ID, 'extra_broad_sid', None),
    (API_ID, API_ID, 'bootstrap_create', None),
    (API_ID, API_ID, 'legacy_tag_path', None),
    (API_ID, API_ID, 'missing_tag_patch', None),
    (API_ID, API_ID, 'missing_stage_tag', None),
    (API_ID, API_ID, 'wildcard_stage_tag', None),
    (API_ID, API_ID, 'stage_tag_without_region', None),
    (API_ID, API_ID, 'broad_actions', None),
    (API_ID, API_ID, 'not_action', None),
    (API_ID, API_ID, 'bad_region_condition', None),
    (API_ID, 'different1', 'exact', None),
    (API_ID, '', 'exact', None),
    ('', '*/routes', 'none', None),
])
def test_workflow_binding_checks_the_stack_output_and_live_policy(tmp_path, reviewed, live, grant, ready):
    output_file = tmp_path / 'outputs'
    outputs = [{'OutputKey': 'ArtifactBucketName', 'OutputValue': DEPLOY_ENV['ARTIFACT_BUCKET']}]
    if live:
        outputs.append({'OutputKey': 'ApiId', 'OutputValue': live})
    identity = load_yaml(IDENTITY)
    applied = api_statements(identity, bound_api=True)
    if grant == 'extra_broad_sid':
        applied['LeftoverGatewayPolicy'] = {'Sid': 'LeftoverGatewayPolicy', 'Effect': 'Allow',
                                           'Action': 'apigateway:PATCH',
                                           'Resource': API_ARN + '*/routes/*'}
    elif grant == 'bootstrap_create':
        applied.update(api_statements(identity, bound_api=False))
    elif grant == 'legacy_tag_path':
        tags = applied['ApiGatewayTagEndpoints']
        tags['Resource'] = [arn.replace('%2Fv2%2Fapis%2F', '%2Fapis%2F')
                            for arn in tags['Resource']]
    elif grant == 'missing_tag_patch':
        applied['ApiGatewayTagEndpoints']['Action'].remove('apigateway:PATCH')
    elif grant == 'missing_stage_tag':
        applied.pop('ApiGatewayStageCreateTag')
    elif grant == 'wildcard_stage_tag':
        applied['ApiGatewayStageCreateTag']['Resource'] += '/*'
    elif grant == 'stage_tag_without_region':
        applied['ApiGatewayStageCreateTag'].pop('Condition')
    elif grant == 'broad_actions':
        applied['LegacyAdministrator'] = {'Sid': 'LegacyAdministrator', 'Effect': 'Allow',
                                          'Action': ['*'], 'Resource': '*'}
    elif grant == 'not_action':
        applied['AlmostAllServices'] = {'Sid': 'AlmostAllServices', 'Effect': 'Allow',
                                        'NotAction': 'iam:*', 'Resource': '*'}
    elif grant == 'bad_region_condition':
        applied['ApiGatewayApiLifecycle'].pop('Condition')
    elif grant == 'none':
        applied.clear()
    api_binding = {'legacy_wildcard': '*', 'other_api': 'different1'}.get(grant, API_ID)
    policy = json.dumps({'Statement': [
        {'Effect': 'Allow', 'Action': 'logs:GetLogEvents', 'Resource': '*'}, *applied.values(),
    ]})
    policy = (policy.replace('${ForgeApiId}', api_binding)
              .replace('${AWS::Region}', DEPLOY_ENV['AWS_REGION'])
              .replace('"AWS::Region"', json.dumps(DEPLOY_ENV['AWS_REGION']))
              .replace('${AWS::Partition}', 'aws'))
    result = run_deploy_step('Resolve bootstrap outputs and verify the API binding',
                             cwd=ROOT, harness=STUB_BINDING, env={
                                 **DEPLOY_ENV, 'GITHUB_OUTPUT': str(output_file),
                                 'REVIEWED_API_ID': reviewed, 'STACK_OUTPUTS': json.dumps(outputs),
                                 'APPLIED_POLICY': policy,
                             })
    assert 'cloudformation describe-stacks' in result.stderr
    if ready is None:
        assert result.returncode != 0
        assert not output_file.exists()
    elif ready:
        assert result.returncode == 0, result.stdout + result.stderr
        assert output_file.read_text().splitlines() == [
            f"bucket={DEPLOY_ENV['ARTIFACT_BUCKET']}", f'api_id={API_ID}', 'ready=true']
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert output_file.read_text() == 'ready=false\n'
        assert 'Bootstrap complete' in result.stdout
    assert ('iam get-role-policy --role-name forge-import-identity-cfn-execution '
            '--policy-name service-stack-resources' in result.stderr) == (
                reviewed == live == API_ID)


def test_bootstrap_outputs_parse_without_the_jq_binary(tmp_path):
    # GitHub runners do not guarantee the jq binary. A fail-fast jq stub
    # first on PATH proves the binary is never invoked: under
    # ``set -euo pipefail`` any invocation would fail the step and leak the
    # marker, so every passing case here parses with the Python stdlib only.
    marker = 'JQ-INVOKED-BY-REGRESSION'
    stub_dir = tmp_path / 'no-jq-bin'
    stub_dir.mkdir()
    stub = stub_dir / 'jq'
    stub.write_text(f'#!/usr/bin/env bash\necho {marker} >&2\nexit 97\n')
    stub.chmod(0o755)

    # Contract: no workflow step invokes jq as a command. The gh CLI's --jq
    # flag uses the gojq implementation built into the CLI, not this binary.
    invocation = re.compile(r'(?:^|\n)[ \t]*jq[ \t]|\$\([ \t]*jq[ \t]')
    for job in workflow()['jobs'].values():
        for step in job.get('steps', []):
            assert not invocation.search(step.get('run', '')), step.get('name')

    name = 'Resolve bootstrap outputs and verify the API binding'
    bucket = DEPLOY_ENV['ARTIFACT_BUCKET']
    valid = json.dumps([
        {'OutputKey': 'ArtifactBucketName', 'OutputValue': bucket},
        {'OutputKey': 'ApiId', 'OutputValue': API_ID},
    ])
    no_api_id = json.dumps([{'OutputKey': 'ArtifactBucketName',
                             'OutputValue': bucket}])
    bad_bucket = json.dumps([
        {'OutputKey': 'ArtifactBucketName', 'OutputValue': 'Artifacts!Wrong'},
        {'OutputKey': 'ApiId', 'OutputValue': API_ID},
    ])
    applied = api_statements(load_yaml(IDENTITY), bound_api=True)
    policy = json.dumps({'Statement': [
        {'Effect': 'Allow', 'Action': 'logs:GetLogEvents', 'Resource': '*'},
        *applied.values(),
    ]})
    policy = (policy.replace('${ForgeApiId}', API_ID)
              .replace('${AWS::Region}', DEPLOY_ENV['AWS_REGION'])
              .replace('"AWS::Region"', json.dumps(DEPLOY_ENV['AWS_REGION']))
              .replace('${AWS::Partition}', 'aws'))

    def run(label, stack_outputs, *, reviewed):
        result = run_deploy_step(name, cwd=ROOT, harness=STUB_BINDING, env={
            **DEPLOY_ENV,
            'PATH': str(stub_dir) + os.pathsep + os.environ['PATH'],
            'GITHUB_OUTPUT': str(tmp_path / f'outputs-{label}'),
            'REVIEWED_API_ID': reviewed,
            'STACK_OUTPUTS': stack_outputs,
            'APPLIED_POLICY': policy,
        })
        assert marker not in result.stdout + result.stderr, label
        return result

    # Complete happy path: the reviewed ID matches, the binding verifies, and
    # the outputs are ready for the service steps.
    result = run('bound', valid, reviewed=API_ID)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / 'outputs-bound').read_text().splitlines() == [
        f'bucket={bucket}', f'api_id={API_ID}', 'ready=true']

    # Without a reviewed ApiId yet, bootstrap completes and the service
    # deployment stays gated.
    result = run('unreviewed', valid, reviewed='')
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / 'outputs-unreviewed').read_text() == 'ready=false\n'

    # The fail-closed guards still fire without the binary: missing,
    # malformed, mismatched, and unparseable outputs all stop the step.
    for label, stack_outputs, reviewed, error in (
        ('missing-api', no_api_id, API_ID,
         'the bootstrap stack has no valid ApiId output'),
        ('bad-bucket', bad_bucket, API_ID,
         'the bootstrap stack has no valid ArtifactBucketName output'),
        ('mismatch', valid, 'different1',
         'the reviewed ApiId does not match the bootstrap stack'),
    ):
        result = run(label, stack_outputs, reviewed=reviewed)
        assert result.returncode == 1, result.stdout + result.stderr
        assert f'::error::{error}' in result.stdout

    result = run('invalid-json', '{not json', reviewed=API_ID)
    assert result.returncode != 0


FRESHNESS_STEP = 'Verify the approved importer revision is current'
FRESHNESS_SCRIPT = 'infra/forge-import-webhook/check-deploy-freshness.py'


def git_at(repo, *args):
    return subprocess.check_output(['git', '-C', str(repo), *args], text=True).strip()


def commit_at(repo, message):
    git_at(repo, 'add', '-A')
    git_at(repo, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
           'commit', '-qm', message)
    return git_at(repo, 'rev-parse', 'HEAD')


def put_file(repo, path, content):
    destination = repo / path
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(content)


@pytest.fixture
def importer_history(tmp_path):
    origin = tmp_path / 'origin'
    origin.mkdir()
    git_at(origin, 'init', '-q', '-b', 'main')
    put_file(origin, 'base.txt', 'main before the approved deployment\n')
    commit_at(origin, 'Base before importer deployment')
    for path in DEPLOY_PATHS:
        path = path.replace('/**', '/input with space\nand newline.txt')
        put_file(origin, path, 'original input\n')
    for path in (WORKFLOW.relative_to(ROOT).as_posix(), FRESHNESS_SCRIPT):
        put_file(origin, path, (ROOT / path).read_text())
    approved = commit_at(origin, 'Approved importer deployment')
    checkout = tmp_path / 'runner'
    git_at(tmp_path, 'clone', '-q', origin.as_uri(), str(checkout))
    git_at(checkout, 'checkout', '--detach', approved)
    return origin, checkout, approved


def freshness(checkout, approved):
    return run_deploy_step(FRESHNESS_STEP, cwd=checkout, env={'GITHUB_SHA': approved}, harness='')


def test_freshness_is_checked_before_oidc_with_a_pinned_full_checkout():
    steps = workflow()['jobs']['deploy']['steps']
    names = [step['name'] for step in steps]
    checkout = next(step for step in steps if 'actions/checkout@' in step.get('uses', ''))
    assert checkout['with']['ref'] == '${{ github.sha }}'
    assert checkout['with']['fetch-depth'] == 0
    assert names.index(FRESHNESS_STEP) < names.index('Assume the GitHub OIDC deployment role')


def test_freshness_allows_same_head_and_multiple_unrelated_main_merges(importer_history):
    origin, checkout, approved = importer_history
    assert freshness(checkout, approved).returncode == 0
    git_at(origin, 'branch', 'docs-topic', f'{approved}^')
    put_file(origin, '.coderabbit.yaml', 'unrelated policy change\n')
    commit_at(origin, 'Unrelated merge queue change')
    put_file(origin, 'other.txt', 'unrelated source change\n')
    put_file(origin, 'tools/forge_import_check.py.notes', 'not the exact watched file\n')
    put_file(origin, 'infra/forge-import-webhook-notes/overview.md', 'not the watched directory\n')
    commit_at(origin, 'Another unrelated merge queue change')
    git_at(origin, 'switch', 'docs-topic')
    put_file(origin, 'docs/importer operations\nnotes.md', 'unrelated documentation\n')
    commit_at(origin, 'Documentation on a branch behind main')
    git_at(origin, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
           'merge', '--no-ff', '-qm', 'Sync the topic with the already approved importer', approved)
    git_at(origin, 'switch', 'main')
    git_at(origin, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
           'merge', '--no-ff', '-qm', 'Unrelated documentation merge', 'docs-topic')
    fresh = freshness(checkout, approved)
    assert fresh.returncode == 0, fresh.stderr
    assert git_at(checkout, 'rev-parse', 'HEAD') == approved
    assert git_at(checkout, 'rev-parse', 'refs/remotes/origin/main') == approved
    assert git_at(checkout, 'rev-parse', 'refs/importer-deploy/main') == git_at(origin, 'rev-parse', 'HEAD')


@pytest.mark.parametrize('pattern', sorted(DEPLOY_PATHS))
def test_freshness_refuses_changes_in_every_watched_category(importer_history, pattern):
    origin, checkout, approved = importer_history
    path = pattern.replace('/**', '/input with space\nand newline.txt')
    put_file(origin, path, 'changed\n')
    commit_at(origin, 'Change deployment input')
    result = freshness(checkout, approved)
    assert result.returncode != 0
    assert 'deployment inputs changed' in result.stderr
    assert git_at(checkout, 'rev-parse', 'HEAD') == approved


@pytest.mark.parametrize('edit', ['rename', 'deletion', 'revert'])
def test_freshness_checks_removed_moved_and_reverted_deploy_inputs(importer_history, edit):
    origin, checkout, approved = importer_history
    path = 'tools/forge_import_check.py'
    if edit == 'rename':
        git_at(origin, 'mv', path, 'formerly watched.py')
    elif edit == 'deletion':
        (origin / path).unlink()
    else:
        put_file(origin, path, 'temporarily changed input\n')
        commit_at(origin, 'Change deployment input')
        put_file(origin, path, (checkout / path).read_text())
    commit_at(origin, edit)
    result = freshness(checkout, approved)
    assert result.returncode != 0
    assert 'deployment inputs changed' in result.stderr


def test_freshness_fails_closed_with_nonancestor_or_unavailable_main(importer_history):
    origin, checkout, approved = importer_history
    git_at(origin, 'switch', '--orphan', 'unrelated')
    put_file(origin, 'another-root', 'new history\n')
    unrelated = commit_at(origin, 'Main was replaced')
    git_at(origin, 'update-ref', 'refs/heads/main', unrelated)
    result = freshness(checkout, approved)
    assert result.returncode != 0
    assert 'not verify that the approved commit is an ancestor' in result.stderr

    git_at(origin, 'update-ref', '-d', 'refs/heads/main')
    deleted = freshness(checkout, approved)
    assert deleted.returncode != 0
    assert 'refs/heads/main' in deleted.stderr
    git_at(checkout, 'remote', 'set-url', 'origin', str(origin / 'missing'))
    assert freshness(checkout, approved).returncode != 0


def test_freshness_rejects_main_that_merges_the_approved_commit_without_its_inputs(importer_history):
    origin, checkout, approved = importer_history
    git_at(origin, 'switch', '-c', 'other-main', f'{approved}^')
    put_file(origin, 'unrelated.txt', 'other mainline\n')
    commit_at(origin, 'Advance alternative main')
    git_at(origin, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
           'merge', '-s', 'ours', '-qm', 'Keep alternative main inputs', 'main')
    git_at(origin, 'update-ref', 'refs/heads/main', git_at(origin, 'rev-parse', 'HEAD'))

    result = freshness(checkout, approved)
    assert result.returncode != 0
    assert 'deployment inputs changed' in result.stderr


def test_freshness_fails_closed_with_shallow_history(importer_history, tmp_path):
    origin, _, approved = importer_history
    shallow = tmp_path / 'shallow'
    git_at(tmp_path, 'clone', '-q', '--depth=1', origin.as_uri(), str(shallow))
    result = freshness(shallow, approved)
    assert result.returncode != 0
    assert 'complete Git history is required' in result.stderr


@pytest.mark.parametrize('bad_path', ["'!tools/**'", 'tools/*/runtime.py', '{}'])
def test_freshness_fails_closed_with_invalid_watched_paths(importer_history, bad_path):
    origin, checkout, _ = importer_history
    path = WORKFLOW.relative_to(ROOT).as_posix()
    put_file(origin, path, f'on:\n  push:\n    paths: [{path}, {bad_path}]\n')
    approved = commit_at(origin, 'Invalid deployment path filter')
    git_at(checkout, 'fetch', '-q', 'origin', 'main')
    git_at(checkout, 'checkout', '--detach', approved)
    result = freshness(checkout, approved)
    assert result.returncode != 0
    assert 'unsupported importer deployment path pattern' in result.stderr


def test_workflow_clears_a_removed_alarm_topic():
    document = workflow()
    scripts = '\n'.join(step.get('run', '') for step in steps(document))
    # Passing the empty value explicitly removes a topic that was cleared from
    # the variable instead of silently keeping the previous stack parameter.
    assert 'AlarmTopicArn="${ALARM_TOPIC_ARN:-}"' in scripts
    assert 'parameters+=(AlarmTopicArn=' not in scripts


def test_identity_trusts_the_immutable_environment_subject_and_not_a_branch():
    identity = load_yaml(IDENTITY)
    role = identity['Resources']['GitHubDeployRole']
    trust = role['Properties']['AssumeRolePolicyDocument']['Statement']
    assert len(trust) == 1
    statement = trust[0]
    assert statement['Action'] == 'sts:AssumeRoleWithWebIdentity'
    assert statement['Principal']['Federated'] == 'GitHubOidcProviderArn'
    conditions = statement['Condition']['StringEquals']
    # The provider and audience are unchanged.
    assert conditions['token.actions.githubusercontent.com:aud'] == 'sts.amazonaws.com'
    # The subject is constructed from the immutable prefix parameter and the
    # protected environment: exact StringEquals, no wildcard, no ref claim.
    assert conditions['token.actions.githubusercontent.com:sub'] == (
        '${GitHubOidcSubjectPrefix}:environment:${EnvironmentName}')
    assert 'ref:' not in conditions['token.actions.githubusercontent.com:sub']
    assert '*' not in conditions['token.actions.githubusercontent.com:sub']
    # The default prefix is the approved immutable subject, and the pattern
    # accepts only that shape — wildcards and the mutable name-only form are
    # rejected so neither can be baked back into the trust.
    prefix = identity['Parameters']['GitHubOidcSubjectPrefix']
    assert prefix['Default'] == (
        'repo:openshift-psap@55542927/inference-playbooks@1331212773')
    pattern = re.compile(prefix['AllowedPattern'])
    assert pattern.fullmatch(prefix['Default'])
    for rejected in (
            'repo:openshift-psap/inference-playbooks',
            'repo:openshift-psap@*/inference-playbooks@*',
            'repo:openshift-psap@55542927/inference-playbooks@*',
            'repo:*',
            'repo:openshift-psap@55542927/inference-playbooks@1331212773'
            ':ref:refs/heads/main'):
        assert not pattern.fullmatch(rejected), rejected
    # Exact resolution with the parameter defaults is the approved subject
    # applied to the live role on 2026-12-11.
    resolved = (f"{prefix['Default']}:environment:"
                f"{identity['Parameters']['EnvironmentName']['Default']}")
    assert resolved == (
        'repo:openshift-psap@55542927/inference-playbooks@1331212773'
        ':environment:forge-import-webhook-production')
    # The TrustSubject output is the same constructed source as the trust.
    assert identity['Outputs']['TrustSubject']['Value'] == (
        '${GitHubOidcSubjectPrefix}:environment:${EnvironmentName}')
    assert identity['Parameters']['EnvironmentName']['Default'] == ENVIRONMENT
    assert identity['Parameters']['GitHubOidcProviderArn']['Description'].startswith(
        'Existing IAM OIDC provider')


def test_deploy_role_cannot_manage_iam_or_its_own_trust():
    identity = load_yaml(IDENTITY)
    role = identity['Resources']['GitHubDeployRole']
    deploy_actions = set()
    for statement in statements(role):
        deploy_actions |= actions(statement)
    assert {action for action in deploy_actions if action.startswith('iam:')} == {
        'iam:PassRole', 'iam:GetRolePolicy'}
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
        if 'iam:GetRolePolicy' in actions(statement):
            assert statement['Resource'] == 'CloudFormationExecutionRole.Arn'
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
    assert len(broad) == 4
    assert any(actions(item) == {'logs:DescribeLogGroups'} for item in broad)
    assert any(actions(item) == {'secretsmanager:GetRandomPassword'}
               for item in broad)
    mappings = [item for item in broad
                if actions(item) == {'lambda:CreateEventSourceMapping'}]
    assert len(mappings) == 1
    assert mappings[0]['Condition']['ArnLike']['lambda:FunctionArn'] == (
        'arn:${AWS::Partition}:lambda:${AWS::Region}:${AWS::AccountId}:function:${ServiceStackName}-worker')


def test_missing_mapping_read_exception_does_not_broaden_mapping_writes():
    execution = load_yaml(IDENTITY)['Resources']['CloudFormationExecutionRole']
    policy = list(statements(execution))
    reads = [item for item in policy
             if 'lambda:GetEventSourceMapping' in actions(item) and item['Resource'] == '*']
    assert len(reads) == 1
    assert actions(reads[0]) == {'lambda:GetEventSourceMapping'}
    assert reads[0]['Condition'] == {
        'StringEquals': {'aws:RequestedRegion': 'AWS::Region'}}
    worker = ('arn:${AWS::Partition}:lambda:${AWS::Region}:${AWS::AccountId}:'
              'function:${ServiceStackName}-worker')
    for action in ('Create', 'Update', 'Delete'):
        grants = [item for item in policy
                  if f'lambda:{action}EventSourceMapping' in actions(item)]
        assert len(grants) == 1
        grant = grants[0]
        assert grant['Condition'] == {'ArnLike': {'lambda:FunctionArn': worker}}
        assert grant['Resource'] == (
            '*' if action == 'Create' else
            'arn:${AWS::Partition}:lambda:${AWS::Region}:${AWS::AccountId}:event-source-mapping:*')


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

def test_bootstrap_can_create_only_a_named_tagged_api():
    identity = load_yaml(IDENTITY)
    parameter = identity['Parameters']['ForgeApiId']
    assert parameter['Default'] == ''
    assert identity['Conditions']['HasForgeApiId'] == [['ForgeApiId', '']]
    assert re.fullmatch(parameter['AllowedPattern'], '')
    assert re.fullmatch(parameter['AllowedPattern'], API_ID)
    for value in ('*', 'other/path', 'None', 'nope', API_ID + '*'):
        assert re.fullmatch(parameter['AllowedPattern'], value) is None

    policy = api_statements(identity, bound_api=False)
    assert set(policy) == {'ApiGatewayBootstrapCreate', 'ApiGatewayBootstrapRootRead',
                           'ApiGatewayBootstrapTagOnCreate', 'ApiGatewayBootstrapTagRead'}
    create = policy['ApiGatewayBootstrapCreate']
    assert actions(create) == {'apigateway:POST'}
    assert create['Resource'] == API_ARN.rstrip('/')
    assert create['Condition']['StringEquals'] == {
        'aws:RequestedRegion': 'AWS::Region',
        'apigateway:Request/ApiName': '${ServiceStackName}-webhook',
        'aws:RequestTag/forge-import-managed': 'true',
    }
    tag_on_create = policy['ApiGatewayBootstrapTagOnCreate']
    assert actions(tag_on_create) == {'apigateway:POST'}
    target = (tag_on_create['Resource'].replace('${AWS::Partition}', 'aws')
              .replace('${AWS::Region}', 'us-east-1'))
    assert target == ('arn:aws:apigateway:us-east-1::/tags/'
                      'arn%3Aaws%3Aapigateway%3Aus-east-1%3A%3A%2Fv2%2Fapis%2F*')
    assert tag_on_create['Condition'] == {'StringEquals': {'aws:RequestedRegion': 'AWS::Region'}}
    # The pre-binding API ID is unknown, so the root read keeps its
    # wildcard, but the managed tag condition — supported by the V2 GetApi
    # authorization — limits reads to the bootstrap API created with that
    # tag. No unsupported request condition is added to the read.
    root_read = policy['ApiGatewayBootstrapRootRead']
    assert actions(root_read) == {'apigateway:GET'}
    assert root_read['Resource'] == API_ARN + '*'
    assert root_read['Condition']['StringEquals'] == {
        'aws:RequestedRegion': 'AWS::Region',
        'aws:ResourceTag/forge-import-managed': 'true',
    }
    # Separate temporary read-only exception: the encoded tag endpoint keeps
    # its wildcard and the region condition only, pending provider proof for
    # a narrower tag condition. It grants no mutation.
    tag_read = policy['ApiGatewayBootstrapTagRead']
    assert actions(tag_read) == {'apigateway:GET'}
    assert tag_read['Resource'] == TAG_ARN + '*'
    assert tag_read['Condition']['StringEquals'] == {
        'aws:RequestedRegion': 'AWS::Region'}


def test_bound_identity_has_only_exact_api_stage_and_tag_targets():
    policy = api_statements(load_yaml(IDENTITY), bound_api=True)
    assert set(policy) == {'ApiGatewayApiLifecycle', 'ApiGatewayNestedLifecycle',
                          'ApiGatewayTagEndpoints', 'ApiGatewayStageCreateTag'}
    # The pre-binding reads, including the temporary tag exception, expire
    # when the exact API ID is bound.
    assert 'ApiGatewayBootstrapRootRead' not in policy
    assert 'ApiGatewayBootstrapTagRead' not in policy
    base = API_ARN + '${ForgeApiId}'
    tag = TAG_ARN + '${ForgeApiId}'
    assert policy['ApiGatewayApiLifecycle']['Resource'] == base
    assert actions(policy['ApiGatewayApiLifecycle']) == {'apigateway:GET', 'apigateway:PATCH'}
    assert set(policy['ApiGatewayNestedLifecycle']['Resource']) == {
        base + suffix for suffix in ('/routes', '/routes/*', '/integrations', '/integrations/*',
                                     '/stages', '/stages/$default', '/stages/$default/*',
                                     '/deployments', '/deployments/*')}
    assert set(policy['ApiGatewayTagEndpoints']['Resource']) == {
        tag, tag + '%2Fstages', tag + '%2Fstages%2F%24default'}
    assert actions(policy['ApiGatewayTagEndpoints']) == {
        'apigateway:GET', 'apigateway:POST', 'apigateway:PUT',
        'apigateway:PATCH', 'apigateway:DELETE'}
    for statement in policy.values():
        if statement['Sid'] == 'ApiGatewayStageCreateTag':
            assert actions(statement) == {'apigateway:TagResource'}
            assert statement['Resource'] == base + '/stages'
            assert statement['Effect'] == 'Allow'
        else:
            assert actions(statement) <= {
                'apigateway:GET', 'apigateway:POST', 'apigateway:PUT',
                'apigateway:PATCH', 'apigateway:DELETE'}
        assert statement['Condition']['StringEquals'] == {'aws:RequestedRegion': 'AWS::Region'}


def test_bootstrap_owns_the_api_and_service_uses_its_id_for_the_routes_and_outputs():
    bootstrap = load_yaml(BOOTSTRAP)
    api = bootstrap['Resources']['HttpApi']
    assert api['Type'] == 'AWS::ApiGatewayV2::Api'
    assert api['DeletionPolicy'] == api['UpdateReplacePolicy'] == 'Retain'
    assert api['Properties'] == {
        'Name': 'forge-import-webhook-webhook',
        'Description': 'Public HTTPS endpoint for GitHub App check_run webhooks.',
        'ProtocolType': 'HTTP',
        'DisableExecuteApiEndpoint': False,
        'Tags': {'forge-import-managed': 'true'},
    }
    assert bootstrap['Outputs']['ApiId']['Value'] == 'HttpApi'
    service = load_yaml(SERVICE)
    resources = service['Resources']
    assert re.fullmatch(r'(?:[a-z0-9]{10})?', service['Metadata']['ForgeImportDeployment']['ApiId'])
    assert 'Default' not in service['Parameters']['ForgeApiId']
    assert re.fullmatch(service['Parameters']['ForgeApiId']['AllowedPattern'], API_ID)
    assert not re.fullmatch(service['Parameters']['ForgeApiId']['AllowedPattern'], '')
    children = {name for name, resource in resources.items()
                if resource['Type'].startswith('AWS::ApiGatewayV2::')}
    assert children == {'ReceiverIntegration', 'AdmissionIntegration', 'WebhookRoute',
                        'AdmissionRoute', 'HealthRoute', 'HttpApiStage'}
    assert all(resources[name]['Properties']['ApiId'] == 'ForgeApiId' for name in children)
    assert resources['HttpApiStage']['Properties']['StageName'] == '$default'
    assert service['Outputs']['ApiId']['Value'] == 'ForgeApiId'
    for endpoint, permission, method, path in (
            ('WebhookUrl', 'ReceiverInvokePermission', 'POST', 'github/webhook'),
            ('HealthUrl', 'HealthInvokePermission', 'GET', 'health'),
            ('AdmissionUrl', 'AdmissionInvokePermission', 'POST', 'github/forge-import-admission')):
        assert service['Outputs'][endpoint]['Value'] == (
            'https://${ForgeApiId}.execute-api.${AWS::Region}.${AWS::URLSuffix}/' + path)
        assert resources[permission]['Properties']['SourceArn'] == (
            'arn:${AWS::Partition}:execute-api:${AWS::Region}:${AWS::AccountId}:'
            f'${{ForgeApiId}}/$default/{method}/{path}')
        assert permission in resources['HttpApiStage']['DependsOn']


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


def test_worker_settings_accept_the_deployed_delivery_ttl(worker_env):
    # Regression: the stack template pins DELIVERY_TTL_SECONDS to 30 days.
    # The shared _integer cap used to reject both the deployed value and the
    # built-in default, so from_env raised before the worker could process a
    # single SQS record.
    service = load_yaml(SERVICE)
    deployed = service['Resources']['WorkerFunction']['Properties'][
        'Environment']['Variables']['DELIVERY_TTL_SECONDS']
    assert deployed == '2592000'
    assert WorkerSettings.from_env().delivery_ttl_seconds == 2_592_000
    worker_env.setenv('DELIVERY_TTL_SECONDS', deployed)
    assert WorkerSettings.from_env().delivery_ttl_seconds == 2_592_000


def test_worker_settings_bound_the_delivery_ttl_range(worker_env):
    # One hour is the smallest useful claim TTL; one year is the largest the
    # worker may claim durability for.
    for value in ('3599', '31536001', 'not-an-integer'):
        worker_env.setenv('DELIVERY_TTL_SECONDS', value)
        with pytest.raises(ValueError, match='DELIVERY_TTL_SECONDS'):
            WorkerSettings.from_env()


def test_app_secret_parameter_matches_the_permissions_boundary():
    # The boundary only allows secrets named <service stack>-*, whose default
    # is forge-import-webhook. A correctly shaped foreign ARN would pass a
    # loose parameter pattern and fail at the first credential read, so the
    # parameter enforces the ARN shape and prefix.
    pattern = load_yaml(SERVICE)['Parameters']['AppCredentialsSecretArn'][
        'AllowedPattern']
    assert ':secret:forge-import-webhook-' in pattern
    assert '[0-9]{12}' in pattern

    identity = load_yaml(IDENTITY)
    boundary = identity['Resources']['LambdaPermissionsBoundary']
    secret_reads = [statement
                    for statement in boundary['Properties']['PolicyDocument']['Statement']
                    if 'secretsmanager:GetSecretValue' in actions(statement)]
    assert len(secret_reads) == 1
    assert secret_reads[0]['Resource'] == [
        'arn:${AWS::Partition}:secretsmanager:${AWS::Region}:'
        '${AWS::AccountId}:secret:${ServiceStackName}-*']
    assert identity['Parameters']['ServiceStackName']['Default'] == (
        'forge-import-webhook')


def test_workflow_matches_the_app_secret_with_the_deployed_identity():
    deploy_steps = workflow()['jobs']['deploy']['steps']
    names = [step.get('name', '') for step in deploy_steps]
    preflight = names.index(
        'Refuse an App secret outside the deployment identity')
    service_deploy = names.index('Deploy or update the service stack')
    # The identity comparison must run after the role is assumed and before
    # the service stack is deployed. Bootstrap needs no App credentials.
    assert names.index('Assume the GitHub OIDC deployment role') < preflight < service_deploy
    script = deploy_steps[preflight]['run']
    assert 'aws sts get-caller-identity' in script
    assert "'[Account, Arn]'" in script
    # A secret ARN splits into seven colon-separated fields; the service is
    # secretsmanager, the resource is secret:<name>, and the name must carry
    # the boundary's prefix.
    assert '-ne 7' in script
    assert 'secretsmanager' in script
    assert 'forge-import-webhook-*)' in script
    # The template pattern accepts any aws* partition, so the secret
    # partition must also match the assumed identity's, not only its account.
    assert 'identity_parts' in script
    assert 'deployment partition' in script
    # Only the ARN shape, account, region, partition, and prefix are
    # compared; the deployment role never reads the secret value.
    assert 'get-secret-value' not in WORKFLOW.read_text()


def test_preflight_rejects_foreign_identities_before_service_deploy():
    name = 'Refuse an App secret outside the deployment identity'
    valid = 'arn:aws:secretsmanager:us-east-1:123456789012:secret:forge-import-webhook-app-AbC123'
    cases = [
        # (label, secret ARN, region, STS account, STS Arn, exit code)
        ('matching identity', valid, 'us-east-1', '123456789012',
         'arn:aws:iam::123456789012:role/forge-import-identity-github-deploy', 0),
        ('foreign partition', 'arn:aws-us-gov:secretsmanager:us-east-1:123456789012:secret:forge-import-webhook-app',
         'us-east-1', '123456789012',
         'arn:aws:iam::123456789012:role/x', 1),
        ('identity in another partition', valid, 'us-east-1', '123456789012',
         'arn:aws-us-gov:iam::123456789012:role/x', 1),
        ('bogus partition', 'arn:awsfoo:secretsmanager:us-east-1:123456789012:secret:forge-import-webhook-app',
         'us-east-1', '123456789012',
         'arn:aws:iam::123456789012:role/x', 1),
        ('foreign account', 'arn:aws:secretsmanager:us-east-1:111111111111:secret:forge-import-webhook-app',
         'us-east-1', '123456789012',
         'arn:aws:iam::123456789012:role/x', 1),
        ('foreign region', 'arn:aws:secretsmanager:eu-west-1:123456789012:secret:forge-import-webhook-app',
         'us-east-1', '123456789012',
         'arn:aws:iam::123456789012:role/x', 1),
        ('foreign prefix', 'arn:aws:secretsmanager:us-east-1:123456789012:secret:other-service-app',
         'us-east-1', '123456789012',
         'arn:aws:iam::123456789012:role/x', 1),
        ('malformed field count', 'arn:aws:secretsmanager:us-east-1:123456789012:forge-import-webhook-app',
         'us-east-1', '123456789012',
         'arn:aws:iam::123456789012:role/x', 1),
        ('wrong service', 'arn:aws:ssm:us-east-1:123456789012:secret:forge-import-webhook-app',
         'us-east-1', '123456789012',
         'arn:aws:iam::123456789012:role/x', 1),
    ]
    for label, arn, region, account, identity, expected in cases:
        result = run_deploy_step(name, cwd=ROOT, harness=STUB_STS, env={
            'APP_SECRET_ARN': arn,
            'AWS_REGION': region,
            'STS_ACCOUNT': account,
            'STS_ARN': identity,
        })
        assert result.returncode == expected, (
            f'{label}: rc={result.returncode}\n{result.stdout}{result.stderr}')


def test_service_stack_always_passes_the_reviewed_readiness_explicitly():
    # CloudFormation treats a parameter omitted on an existing stack as
    # UsePreviousValue, so a reviewed template-default change would never
    # apply. Every deployment must pass ImportButtonEnabled explicitly: the
    # override when valid, otherwise the reviewed default read from the
    # watched template with a safe loader — no duplicated hardcode, no
    # unsafe YAML load.
    scripts = '\n'.join(step.get('run', '') for step in steps(workflow()))
    assert 'parameters+=(ImportButtonEnabled="$button")' in scripts
    assert 'FORGE_IMPORT_BUTTON_ENABLED must be true or false' in scripts
    assert 'The template ImportButtonEnabled default must be true or false' in scripts
    assert 'yaml.SafeLoader' in scripts
    assert 'Loader=TemplateLoader' in scripts
    assert 'yaml.unsafe_load' not in scripts
    assert 'yaml.full_load' not in scripts
    assert 'FullLoader' not in scripts
    # No duplicated default: the literal values come only from the override
    # variable or the parsed template.
    assert 'ImportButtonEnabled=false' not in scripts
    assert 'ImportButtonEnabled=true' not in scripts
    # The parser pin matches the repository's pinned requirements.
    requirements = (ROOT / 'tools' / 'requirements.txt').read_text()
    assert 'PyYAML==6.0.2' in requirements
    parser_steps = [step for step in steps(workflow())
                    if 'PyYAML==6.0.2' in step.get('run', '')]
    assert len(parser_steps) == 1
    parameter = load_yaml(SERVICE)['Parameters']['ImportButtonEnabled']
    # The enablement merge flips the reviewed default to 'true', so the
    # invariant is membership in the two reviewed strings — equality with
    # the current value would block that approved change.
    assert parameter['Default'] in {'true', 'false'}
    assert parameter['AllowedValues'] == ['false', 'true']


@pytest.mark.parametrize('phase', ['stage-proof', 'service'])
def test_settings_accept_either_reviewed_default_on_the_real_template(tmp_path, phase):
    # The enablement merge flips ImportButtonEnabled.Default from 'false'
    # to 'true' in the watched template. Prove the settings step treats
    # both reviewed strings as valid in both phases on the real template content.
    # Only the phase and default lines are substituted in a temporary fixture,
    # so the approved enablement cannot be blocked by a test
    # or step that only accepts the current value.
    name = 'Read the reviewed deployment settings'
    real = SERVICE.read_text()
    real, replacements = re.subn(
        r'^    Phase: .*\n', f'    Phase: {phase}\n', real, flags=re.MULTILINE)
    assert replacements == 1
    default_pattern = r"(  ImportButtonEnabled:\n    Type: String\n    Default: )'(?:false|true)'"
    assert len(re.findall(default_pattern, real)) == 1
    reviewed_api = load_yaml(SERVICE)['Metadata']['ForgeImportDeployment']['ApiId']

    template_dir = tmp_path / 'infra' / 'forge-import-webhook'
    template_dir.mkdir(parents=True)
    output_file = tmp_path / 'settings'
    for expected in ('false', 'true'):
        content = re.sub(default_pattern, lambda match: match[1] + repr(expected), real)
        (template_dir / 'template.yaml').write_text(content)
        output_file.write_text('')
        result = run_deploy_step(name, cwd=tmp_path, harness=STUB_AWS,
                                 env={'GITHUB_OUTPUT': str(output_file)})
        assert result.returncode == 0, result.stdout + result.stderr
        values = dict(line.split('=', 1)
                      for line in output_file.read_text().splitlines())
        assert values == {'api_id': reviewed_api, 'button': expected, 'phase': phase}


def test_service_stack_deploy_applies_the_reviewed_readiness(tmp_path):
    # Execute the real service-stack bash with a stubbed aws and capture the
    # actual --parameter-overrides. An existing-stack update must carry an
    # explicit ImportButtonEnabled for both the reviewed template default
    # and the override; a reviewed default transition must apply without
    # the variable.
    name = 'Deploy or update the service stack'
    template_dir = tmp_path / 'infra' / 'forge-import-webhook'
    template_dir.mkdir(parents=True)

    def deploy(reviewed_api, default, override=''):
        (template_dir / 'template.yaml').write_text(
            'Metadata:\n'
            '  ForgeImportDeployment:\n'
            '    Phase: service\n'
            f"    ApiId: '{reviewed_api}'\n"
            'Parameters:\n'
            '  ImportButtonEnabled:\n'
            '    Type: String\n'
            f"    Default: '{default}'\n")
        output_file = tmp_path / 'settings'
        output_file.write_text('')
        parsed = run_deploy_step('Read the reviewed deployment settings', cwd=tmp_path,
                                 harness=STUB_AWS, env={'GITHUB_OUTPUT': str(output_file)})
        if parsed.returncode != 0:
            return parsed
        values = dict(line.split('=', 1) for line in output_file.read_text().splitlines())
        assert values == {'api_id': reviewed_api, 'button': default, 'phase': 'service'}
        return run_deploy_step(name, cwd=tmp_path, harness=STUB_AWS, env={
            **DEPLOY_ENV, 'REVIEWED_BUTTON': values['button'], 'IMPORT_BUTTON_ENABLED': override})

    def overrides(result):
        assert result.returncode == 0, result.stdout + result.stderr
        deploy = next(line for line in result.stdout.splitlines()
                      if 'cloudformation deploy' in line
                      and '--stack-name forge-import-webhook ' in line + ' ')
        return deploy

    baseline = overrides(deploy(API_ID, 'false'))
    assert 'ImportButtonEnabled=false' in baseline
    assert f'ForgeApiId={API_ID}' in baseline
    assert 'ImportButtonEnabled=true' in overrides(deploy(API_ID, 'false', 'true'))
    assert 'ImportButtonEnabled=true' in overrides(deploy(API_ID, 'true'))
    result = deploy(API_ID, 'false', 'yes')
    assert result.returncode == 1
    assert 'FORGE_IMPORT_BUTTON_ENABLED must be true or false' in result.stdout
    assert 'cloudformation deploy' not in result.stdout
    result = deploy('*/routes', 'false')
    assert result.returncode == 1
    assert 'reviewed ApiId must be empty or an exact HTTP API ID' in result.stderr
    assert 'cloudformation deploy' not in result.stdout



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
