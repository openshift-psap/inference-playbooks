"""Browser proof against generated v4 JSON and deliberately hostile fixtures."""
import copy
from urllib.parse import urlencode

import pytest
from playwright.sync_api import expect


def intercepted(page, served, payload, entry=None):
    page.route('**/catalog.json', lambda route: route.fulfill(json=payload))
    query = '?' + urlencode({'model': entry['model_id'], 'entry': entry['id']}) if entry else ''
    page.goto(served[0] + query)


@pytest.mark.parametrize('measured', [(), ('rhoai',), ('vllm',), ('vllm', 'rhoai')])
def test_platform_benchmark_presentation(page, served, measured):
    payload = copy.deepcopy(served[1])
    pair = {entry['platform']['stack']: entry for entry in payload['entries']
            if entry['recipe_id'] == 'glm-5.3-dep8-mtp3-hisparse'}
    payload['entries'] = [pair['vllm'], pair['rhoai']]
    source = pair['rhoai']['evidence'][0]
    for stack, entry in pair.items():
        entry['evidence'] = []
        for origin in measured:
            item = copy.deepcopy(source)
            platform = pair[origin]['platform']
            item['run'].update(run_id=origin, platform=platform)
            item['attribution'].update(tested_platform=platform, origin_entry_id=pair[origin]['id'],
                                       origin='same-platform' if stack == origin else 'other-platform')
            entry['evidence'].append(item)
    page.route('**/catalog.json', lambda route: route.fulfill(json=payload))
    page.goto(served[0] + '/?model=glm-5.3')
    selected = page.locator('input[name="catalog-recipe"]:checked')
    expect(selected).to_have_value(pair['rhoai']['id'])
    page.get_by_role('button', name='Benchmark', exact=True).click()
    panel = page.locator('.panel')
    for stack in ('rhoai', 'vllm'):
        if stack == 'vllm':
            page.locator('.recipe-option').first.click()
        expect(selected).to_have_value(pair[stack]['id'])
        if stack in measured:
            expect(panel.locator('.evidence-detail > summary')).to_have_text(f'Run: {stack}')
            expect(panel.locator('.companion-notice, .rhoai-benchmark-link')).to_have_count(0)
        elif not measured:
            expect(panel).to_contain_text('No committed benchmark evidence')
        elif stack == 'rhoai':
            expect(panel.locator('.companion-notice')).to_contain_text('Upstream reference only')
            expect(panel.locator('.evidence-attribution')).to_contain_text('Measured on vllm')
        else:
            expect(panel.locator('.benchmark-run, canvas, .stat-card')).to_have_count(0)
            link = panel.get_by_role('link', name='View RHOAI 3.6 benchmarks')
            expect(page.locator('.recipe-card .rhoai-benchmark-link')).to_have_attribute('href', link.get_attribute('href'))
            link.click()
            expect(selected).to_have_value(pair['rhoai']['id'])
            expect(panel.locator('.evidence-detail > summary')).to_have_text('Run: rhoai')


def test_kimi_standalone_manifest_does_not_link_to_a_different_engine(page, served):
    entry = next(entry for entry in served[1]['entries']
                 if entry['model_id'] == 'kimi-k3' and entry['platform']['stack'] == 'vllm')
    page.goto(served[0] + '/?' + urlencode({'model': entry['model_id'], 'entry': entry['id']}))

    card = page.locator('.recipe-card').filter(has=page.locator('.recipe-option--selected'))
    expect(card).to_contain_text('Standalone manifest · No direct benchmarks')
    expect(card.locator('.status-badge--contributed, .rhoai-benchmark-link')).to_have_count(0)
    expect(page.locator('.model-meta .status-badge--contributed')).to_have_count(0)
    page.get_by_role('button', name='Benchmark', exact=True).click()
    panel = page.locator('.panel')
    expect(panel).to_contain_text('No benchmark evidence identified for this workload and platform')
    expect(panel.locator('.rhoai-benchmark-link, .benchmark-run')).to_have_count(0)


def test_all_recipe_platform_entries_reachable(page, live_served):
    url, payload = live_served
    assert payload['entries']
    for entry in payload['entries']:
        page.goto(url + '/?' + urlencode({'model': entry['model_id'], 'entry': entry['id']}))
        expect(page.locator('input[name="catalog-recipe"]:checked')).to_have_value(entry['id'])
        if entry['blocked']:
            expect(page.locator('.banner--pending')).to_contain_text(entry['reason'])
            expect(page.locator('.drawer')).to_have_count(0)
            continue
        labels = entry.get('maturity_labels', [entry['maturity']])
        selected = page.locator('.recipe-option--selected')
        if selected.get_by_text('Standalone manifest · No direct benchmarks', exact=True).count():
            labels = [label for label in labels if label != 'contributed']
        maturity = page.locator('.model-meta > span').filter(has_text='Recipe maturity:')
        if labels:
            expect(maturity).to_have_text(f"Recipe maturity: {' '.join(labels)}")
        else:
            expect(maturity).to_have_count(0)
        for artifact in entry['artifacts']:
            expect(page.locator('pre').filter(has_text=artifact['body']).first).to_be_visible()
        page.get_by_role('button', name='Benchmark', exact=True).click()
        if entry['evidence']:
            for item in entry['evidence']:
                run = page.get_by_text(f"Run: {item['run']['run_id']}", exact=True)
                if item['attribution']['origin'] == 'same-platform':
                    expect(run).to_be_visible()
                elif entry['platform']['stack'] == 'vllm' and (item['attribution']['tested_platform'] or {}).get('stack') == 'rhoai':
                    expect(run).to_have_count(0)
            expect(page.locator('.panel')).not_to_contain_text('No committed benchmark evidence for this recipe')
        else:
            expect(page.locator('.panel')).to_contain_text('No committed benchmark evidence for this recipe')


def test_invalid_urls_model_switch_and_ambiguity(page, served):
    page.goto(served[0] + '/?model=missing&entry=invalid')
    expect(page.locator('.model-card')).to_be_visible()
    page.get_by_role('radio', name='GLM-5.2', exact=True).click()
    entries = [entry for entry in served[1]['entries'] if entry['model_id'] == 'glm-5.2']
    assert page.locator('input[name="catalog-recipe"]').count() == len(entries)
    scope = entries[0]['scope']
    label = 'Single-node' if scope == 'single-node' else 'Multi-node'
    page.get_by_role('radiogroup', name='Scope', exact=True).get_by_role('radio', name=label, exact=True).check()
    assert page.locator('input[name="catalog-recipe"]').count() == sum(entry['scope'] == scope for entry in entries)
    expect(page.locator('.model-card')).to_contain_text(entries[0]['maturity'])
    model = next(model for model in served[1]['models'] if model['id'] == 'gemma-4')
    page.get_by_role('button', name='Change model').click()
    page.get_by_role('radio', name=model['name'], exact=True).click()
    expect(page.locator('.configuration-summary')).to_contain_text('1 GPU (no tensor sharding)')
    selected = page.locator('input[name="catalog-recipe"]:checked').input_value()
    hardware = next(entry['hardware']['data']['accelerators'] for entry in served[1]['entries'] if entry['id'] == selected)
    expect(page.locator('.configuration-summary')).to_contain_text(f"{hardware['count_per_node']} {hardware['model']} GPUs per node")


def test_empty_catalog_and_model_without_recipes(page, served):
    payload = copy.deepcopy(served[1]); payload['models'] = []; payload['entries'] = []
    intercepted(page, served, payload)
    expect(page.locator('#app')).to_contain_text('No models are available')
    payload['models'] = [copy.deepcopy(served[1]['models'][0])]
    payload['models'][0]['entry_ids'] = []
    page.goto(served[0])
    expect(page.locator('#app')).to_contain_text('No recipes match this model')


def test_blocked_entry_reason_not_fake_option_universe(page, served):
    payload = copy.deepcopy(served[1])
    entry = payload['entries'][0]; entry['blocked'] = True; entry['reason'] = 'Synthetic missing prerequisite'
    intercepted(page, served, payload, entry)
    page.locator('input[name="catalog-recipe"]').first.check()
    expect(page.locator('.banner--pending')).to_contain_text(entry['reason'])
    expect(page.locator('.recipe-option--selected .recipe-option__badges')).to_contain_text('Blocked')
    assert page.locator('.drawer').count() == 0


def hostile_payload(served):
    payload = copy.deepcopy(served[1])
    payload['models'][0]['name'] = '<img src=x onerror="window.PWNED=true"> "hostile"'
    entry = payload['entries'][0]
    entry['artifacts'][0]['body'] = '\ufeff# <PLACEHOLDER> "quotes" $(do-not-run)\r\nkind: Deployment\r\n'
    entry['source']['url'] = 'javascript:window.PWNED=true'
    return payload, entry


def test_hostile_text_and_exact_copy_download(page, served, tmp_path):
    payload, entry = hostile_payload(served)
    page.add_init_script("Object.defineProperty(navigator, 'clipboard', {value: {writeText: async text => {window.copiedText = text;}}});")
    intercepted(page, served, payload, entry)
    expect(page.locator('.model-card')).to_contain_text('<img src=x')
    # Catalog text must not create images; the static navigation has a logo.
    assert page.locator('#app img').count() == 0
    assert page.locator('a[href^="javascript:"]').count() == 0
    assert page.evaluate('window.PWNED') is None
    drawer = page.locator('.drawer').first
    drawer.get_by_role('button', name='Copy', exact=True).click()
    expect(drawer.get_by_role('button', name='Copied', exact=True)).to_be_visible()
    assert page.evaluate('window.copiedText') == entry['artifacts'][0]['body']
    with page.expect_download() as download:
        drawer.get_by_role('button', name='Download', exact=True).click()
    destination = tmp_path / 'download.yaml'
    download.value.save_as(destination)
    assert destination.read_bytes() == entry['artifacts'][0]['body'].encode('utf-8')


def test_clipboard_rejection_is_not_reported_as_copied(page, served):
    page.add_init_script("Object.defineProperty(navigator, 'clipboard', {value: {writeText: async () => {throw new Error('denied');}}});")
    page.goto(served[0])
    page.get_by_role('button', name='Copy', exact=True).first.click()
    expect(page.get_by_role('button', name='Copy failed — use Download')).to_be_visible()
    assert page.get_by_role('button', name='Copied', exact=True).count() == 0


def test_metrics_preserve_zero_unknown_units_and_unfamiliar_fields(page, served):
    payload = copy.deepcopy(served[1]); entry = payload['entries'][0]
    entry['evidence'] = [{'run': {'run_id': 'synthetic-run', 'platform': entry['platform']}, 'result': {'metrics': {
        'zero': {'value': 0, 'unit': None, 'statistic': 'unknown-statistic', 'unfamiliar': 'kept'}, 'missing': None}},
        'source': {'path': 'synthetic/run.yaml', 'url': None}, 'result_source': {'path': 'synthetic/result.json', 'url': None},
        'run_body': 'run_id: synthetic-run\n', 'result_body': '{"synthetic":true}\n'}]
    intercepted(page, served, payload, entry)
    page.get_by_role('button', name='Benchmark', exact=True).click()
    expect(page.locator('.panel')).to_contain_text('"value":0')
    expect(page.locator('.panel')).to_contain_text('"unit":null')
    expect(page.locator('.panel')).to_contain_text('unknown-statistic')
    expect(page.locator('.panel')).to_contain_text('unfamiliar')
    expect(page.locator('.panel')).to_contain_text('Unknown')
