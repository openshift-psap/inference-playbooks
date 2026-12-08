"""Contributor declarations stay distinct from evidence and selection semantics."""
import copy

from playwright.sync_api import expect


def labeled_catalog(page, served, labels=None):
    payload = copy.deepcopy(served[1])
    first = copy.deepcopy(payload['entries'][0])
    first.update(id='labeled', model_id=payload['models'][0]['id'], blocked=False,
                 scope='single-node', evidence=[], custom_labels=labels or ['kv-cache-maximized', 'latency'])
    first['hardware']['data']['accelerators']['model'] = 'H200'
    second = copy.deepcopy(first)
    second.update(id='blocked', blocked=True, reason='Synthetic blocker', scope='multi-node')
    second['platform']['version'] = 'synthetic'
    second['hardware']['data']['accelerators']['model'] = 'H100'
    unlabeled = copy.deepcopy(first)
    unlabeled.update(id='unlabeled', custom_labels=['kv-cache'], scope='multi-node')
    payload['entries'] = [first, second, unlabeled]
    page.route('**/catalog.json', lambda route: route.fulfill(json=payload))
    page.goto(served[0])
    expect(page.locator('.recipe-option')).to_have_count(3)
    return payload


def test_labels_exact_filter_composition_recovery_and_model_reset(page, served):
    payload = labeled_catalog(page, served)
    group = page.get_by_role('radiogroup', name='Contributor labels', exact=True)
    expect(group.get_by_role('radio')).to_have_count(4)
    assert group.locator('input').evaluate_all('(els) => els.map(el => el.value)') == [
        '', 'kv-cache', 'kv-cache-maximized', 'latency']
    group.get_by_role('radio', name='kv-cache-maximized', exact=True).check()
    expect(page.locator('.recipe-option')).to_have_count(2)
    expect(page.locator('.configuration-details .contributor-label')).to_have_text(['kv-cache-maximized', 'latency'])
    expect(page.locator('.configuration-details')).to_contain_text('Declared characteristics; not verified performance claims')
    page.locator('input[name="catalog-recipe"][value="blocked"]').check()
    expect(page.locator('.banner--pending .contributor-label')).to_have_text(['kv-cache-maximized', 'latency'])
    page.get_by_role('radiogroup', name='Scope', exact=True).get_by_role('radio', name='Single-node', exact=True).check()
    group.get_by_role('radio', name='kv-cache', exact=True).check()
    expect(page.locator('.banner')).to_contain_text('No recipes match')
    expect(group.get_by_role('radio')).to_have_count(4)
    gpu = page.get_by_role('radiogroup', name='GPU model', exact=True)
    expect(gpu.get_by_role('radio', name='H100', exact=True)).to_be_enabled()
    group.get_by_role('radio', name='All', exact=True).check()
    expect(page.locator('.recipe-option')).to_have_count(1)
    page.locator(f'input[name="catalog-model"][value="{payload["models"][1]["id"]}"]').check()
    expect(group).to_have_count(0)
    assert page.evaluate('state.filters') == {}


def test_label_keyboard_wrapping_and_inert_text(page, served):
    hostile = '<img src=x onerror="window.injected=true">'
    page.set_viewport_size({'width': 390, 'height': 844})
    labeled_catalog(page, served, ['a' * 48, hostile])
    group = page.get_by_role('radiogroup', name='Contributor labels', exact=True)
    group.get_by_role('radio', name='All', exact=True).focus()
    page.keyboard.press('ArrowRight')
    expect(group.locator('input:checked')).to_be_focused()
    expect(page.locator('.recipe-option .contributor-label').first).to_have_text('a' * 48)
    expect(page.locator('.recipe-option').first).to_contain_text(hostile)
    expect(page.locator('#app img, #app script')).to_have_count(0)
    assert page.evaluate('window.injected === undefined')
    assert page.evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth')


def test_single_recipe_without_evidence_and_legacy_missing_labels(page, served):
    payload = copy.deepcopy(served[1])
    entry = payload['entries'][0]
    entry.update(model_id=payload['models'][0]['id'], evidence=[], blocked=False,
                 custom_labels=['kv-cache-maximized'])
    payload['entries'] = [entry]
    page.route('**/catalog.json', lambda route: route.fulfill(json=payload))
    page.goto(served[0])
    expect(page.locator('.recipe-option .contributor-label')).to_have_text('kv-cache-maximized')
    page.locator('.recipe-technical summary').click()
    expect(page.locator('.recipe-technical')).to_contain_text(entry['optimization_intent'])
    del entry['custom_labels']
    page.reload()
    expect(page.locator('.recipe-option')).to_have_count(1)
    expect(page.locator('.contributor-labels')).to_have_count(0)
    expect(page.get_by_role('radiogroup', name='Contributor labels', exact=True)).to_have_count(0)
