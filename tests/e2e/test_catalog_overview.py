"""Compact metadata and honest always-available quickstart notes."""
import copy
from urllib.parse import urlencode

import pytest
from playwright.sync_api import expect


@pytest.mark.parametrize('model', ['qwen3-235b-a22b', 'gemma-4', 'glm-5.2'])
def test_compact_header_and_layout_hooks(page, served, model):
    page.goto(f'{served[0]}?model={model}')
    selected = page.locator('input[name="catalog-recipe"]:checked')
    expect(selected).to_have_count(1)
    entry = next(entry for entry in served[1]['entries'] if entry['id'] == selected.input_value())
    meta = page.locator('.model-card .model-meta')
    expect(meta).to_be_visible()
    expect(meta.locator('p')).to_have_count(0)
    expect(meta).to_contain_text('HF organization:')
    labels = entry.get('maturity_labels', [entry['maturity']])
    maturity = meta.locator('span').filter(has_text='Recipe maturity:')
    expect(maturity).to_have_text(f"Recipe maturity: {' '.join(labels)}")
    expect(meta).to_contain_text(f"Engine: {entry['engine']['version'] or 'Unknown'} ({entry['engine']['source'] or 'unresolved'})")
    assert page.locator('.catalog-layout').get_attribute('style') is None
    fields = page.locator('.configuration-filters > *')
    assert fields.evaluate_all('(els) => els.map(el => el.dataset.filter || el.className)') == [
        'workload', 'gpu_model', 'scope', 'platform',
        'version-metadata' if len({e['platform']['version'] for e in served[1]['entries'] if e['model_id'] == model}) == 1 else 'version',
    ]
    expect(page.get_by_role('button', name='Quick start', exact=True)).to_be_visible()


def test_missing_qwen_walkthrough_does_not_invent_setup_instructions(page, served):
    page.goto(f'{served[0]}?model=qwen3-235b-a22b')
    page.get_by_role('button', name='Quick start', exact=True).click()
    panel = page.locator('.panel')
    expect(panel).to_contain_text('No deployment walkthrough has been supplied for this recipe.')
    expect(panel).to_contain_text('Open Configuration to review and download the manifests.')
    expect(panel).not_to_contain_text('Examples for future prerequisite notes')
    assert 'requires RWX' not in panel.inner_text()
    expect(panel.locator('pre')).to_have_count(0)


@pytest.mark.parametrize('hf_id, organization', [
    ('upstream-org/base-model', 'upstream-org'),
    ('OtherOrg/model.v1', 'OtherOrg'),
    (None, 'Unknown'),
    ('unqualified-checkpoint', 'Unknown'),
    ('https://example.com/upstream/model', 'Unknown'),
    ('../model', 'Unknown'),
])
def test_hf_organization_comes_from_canonical_model_id_not_brand_or_quantizer(page, served, hf_id, organization):
    payload = copy.deepcopy(served[1])
    model = payload['models'][0]
    metadata = model['metadata']
    metadata['presentation'] = {'provider': 'Manually branded provider'}
    if hf_id is None:
        metadata.pop('huggingface_id', None)
    else:
        metadata['huggingface_id'] = hf_id
    for entry in payload['entries']:
        if entry['model_id'] == model['id']:
            entry['serving']['model'] = 'Quantizer/quantized-checkpoint'
    page.route('**/catalog.json', lambda route: route.fulfill(json=payload))
    page.goto(served[0] + '?' + urlencode({'model': model['id']}))
    meta = page.locator('.model-meta')
    expect(meta).to_contain_text(f'HF organization: {organization}')
    expect(meta).not_to_contain_text('Manually branded provider')
    expect(meta).not_to_contain_text('Quantizer')
    expect(meta).not_to_contain_text('Provider:')
    heading = page.locator('.model-card h1')
    if organization != 'Unknown':
        expect(heading.get_by_role('link')).to_have_attribute('href', f'https://huggingface.co/{hf_id}')
        expect(heading.get_by_role('link')).to_have_text(model['name'])
        organization_link = meta.get_by_role('link', name=organization, exact=True)
        expect(organization_link).to_have_attribute('href', f'https://huggingface.co/{organization}')
        expect(organization_link).to_have_attribute('rel', 'noopener noreferrer')
    else:
        expect(heading.get_by_role('link')).to_have_count(0)
        expect(meta.get_by_role('link')).to_have_count(0)


def test_populated_steps_preserve_source_without_placeholder(page, served):
    entry = next(entry for entry in served[1]['entries'] if not entry['blocked'] and (entry.get('notes') or {}).get('quickstart'))
    page.goto(served[0])
    expect(page.locator('.model-card')).to_be_visible()
    page.evaluate('([model, entry]) => { chooseModel(model, entry); render(); }', [entry['model_id'], entry['id']])
    page.get_by_role('button', name='Quick start', exact=True).click()
    panel = page.locator('.panel')
    expect(panel).not_to_contain_text('No deployment walkthrough has been supplied')
    for step in entry['notes']['quickstart']:
        expect(panel).to_contain_text(step['step'])
        expect(panel).to_contain_text(step['detail'])
    if entry['notes_source']['url']:
        expect(panel.get_by_role('link', name='Notes source')).to_have_attribute('href', entry['notes_source']['url'])
    else:
        expect(panel).to_contain_text(entry['notes_source']['path'])


def test_validation_attribution_and_empty_steps_preserved(page, served):
    payload = copy.deepcopy(served[1])
    entry = copy.deepcopy(payload['entries'][0])
    entry.update(model_id=payload['models'][0]['id'], blocked=False, maturity='contributed', notes={'quickstart': []})
    entry['maturity_labels'] = ['contributed']
    entry['validation'].update(label='Historical source validation', qualification='Selected platform has not been independently validated.',
                               tested_platform={'stack': 'vllm', 'version': 'source-version'})
    entry['engine'] = {'version': None, 'source': 'unresolved source mapping'}
    payload['entries'] = [entry]
    page.route('**/catalog.json', lambda route: route.fulfill(json=payload))
    page.goto(served[0])
    expect(page.locator('.model-meta')).to_contain_text('Recipe maturity: contributed')
    expect(page.locator('.model-meta')).to_contain_text('Historical source validation')
    expect(page.locator('.model-meta')).to_contain_text('Engine: Unknown (unresolved source mapping)')
    expect(page.locator('.model-card')).to_contain_text('Selected platform has not been independently validated. Tested on vllm source-version.')
    page.get_by_role('button', name='Quick start', exact=True).click()
    expect(page.locator('.panel')).to_contain_text('No deployment walkthrough has been supplied for this recipe.')


def test_walkthrough_has_copyable_commands_and_expected_results(page, served):
    payload = copy.deepcopy(served[1])
    entry = payload['entries'][0]
    steps = [
        {'step': 'Inspect the deployment', 'detail': 'Review before running.',
         'commands': 'oc get pods\noc get services', 'expected': 'Inspect the pod and service status.'},
        {'step': 'Check the manifest', 'commands': 'oc explain deployment',
         'expected': 'The deployment reference is displayed.'},
        {'step': 'Source-only prose', 'detail': 'Existing step/detail notes still render.'},
    ]
    entry['notes'] = {'quickstart': steps}
    page.route('**/catalog.json', lambda route: route.fulfill(json=payload))
    page.add_init_script("Object.defineProperty(navigator, 'clipboard', {value: {writeText: async text => {window.copiedText = text;}}});")
    page.goto(served[0] + '?' + urlencode({'model': entry['model_id'], 'entry': entry['id']}))
    page.get_by_role('button', name='Quick start', exact=True).click()
    panel = page.locator('.panel')
    expect(panel).to_contain_text('this page does not execute them')
    expect(panel.locator('.quickstart-step')).to_have_count(len(steps))
    for index, step in enumerate(steps):
        section = panel.locator('.quickstart-step').nth(index)
        expect(section.get_by_role('heading')).to_have_text(step['step'])
        if step.get('detail'):
            expect(section).to_contain_text(step['detail'])
        if step.get('commands'):
            expect(section.locator('pre')).to_have_text(step['commands'])
            section.get_by_role('button', name='Copy', exact=True).click()
            expect(section.get_by_role('button', name='Copied', exact=True)).to_be_visible()
            assert page.evaluate('window.copiedText') == step['commands']
        else:
            expect(section.locator('pre')).to_have_count(0)
        if step.get('expected'):
            expect(section.locator('.quickstart-expected')).to_have_text('Expected result: ' + step['expected'])
        expect(section.get_by_role('button', name='Download', exact=True)).to_have_count(0)


def test_quickstart_commands_are_text_not_executable_html(page, served):
    payload = copy.deepcopy(served[1])
    entry = payload['entries'][0]
    command = '<img src=x onerror="window.executed=true">'
    entry['notes'] = {'quickstart': [{'step': 'Inspect safely', 'commands': command, 'expected': '<script>window.executed=true</script>'}]}
    page.route('**/catalog.json', lambda route: route.fulfill(json=payload))
    page.goto(served[0] + '?' + urlencode({'model': entry['model_id'], 'entry': entry['id']}))
    page.get_by_role('button', name='Quick start', exact=True).click()
    expect(page.locator('.panel pre')).to_have_text(command)
    expect(page.locator('.quickstart-expected')).to_contain_text('<script>window.executed=true</script>')
    expect(page.locator('.panel img, .panel script')).to_have_count(0)
    assert page.evaluate('window.executed') is None
