"""Dashboard-wide discovery, threshold and exact-entry navigation."""
import copy
import json
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import expect


def catalog(served, count=10):
    payload = copy.deepcopy(served[1])
    model = payload['models'][0]
    base = next(entry for entry in payload['entries'] if not entry['blocked'])
    payload['models'] = []
    payload['entries'] = []
    for number in range(count):
        item = copy.deepcopy(model)
        item.update(id=f'model-{number}', name=f'Discovery Model {number}', entry_ids=[])
        payload['models'].append(item)
        # Last model intentionally has no recipes.
        if number == count - 1:
            continue
        for stack in ['vllm', 'rhoai']:
            entry = copy.deepcopy(base)
            identity = [item['id'], 'recipe-discovery', stack, '3.6']
            entry.update(id=json.dumps(identity, separators=(',', ':')), identity=identity,
                         model_id=item['id'], recipe_id='recipe-discovery',
                         platform={'stack': stack, 'version': '3.6'}, evidence=[],
                         blocked=number == 1, reason='Synthetic blocked target')
            entry['hardware']['data']['accelerators']['model'] = 'H200'
            entry['workload_profile'] = 'guidellm-8k1k'
            item['entry_ids'].append(entry['id'])
            payload['entries'].append(entry)
    payload['featured'] = {'model_id': 'model-0', 'stack': 'vllm', 'version': '3.6'}
    return payload


def open_catalog(page, served, payload):
    page.route('**/catalog.json', lambda route: route.fulfill(json=payload))
    page.goto(served[0])
    expect(page.locator('#app')).not_to_be_empty()
    expect(page.locator('#app')).not_to_contain_text('Failed to load')


@pytest.mark.parametrize('count', [9, 10, 11])
def test_threshold_uses_distinct_full_catalog_models(page, served, count):
    payload = catalog(served, count)
    payload['models'].append(copy.deepcopy(payload['models'][0]))
    open_catalog(page, served, payload)
    search = page.get_by_role('searchbox')
    if count < 10:
        expect(search).to_have_count(0)
        assert page.locator('#catalog-search').bounding_box() is None
        assert 'Search unavailable' not in page.locator('body').inner_text()
    else:
        expect(search).to_be_visible()
        page.get_by_role('radiogroup', name='GPU model', exact=True).get_by_role('radio', name='H200', exact=True).check()
        expect(search).to_be_visible()
        search.fill('discovery')
        expect(page.locator('.catalog-search__status')).to_contain_text(f'{count} models and {count - 1} recipes')


@pytest.mark.parametrize('query', ['ReCiPe-DiSc', 'h200', '8K/1K', 'guidellm', 'RhOaI'])
def test_metadata_matching_and_recipe_deduplication(page, served, query):
    open_catalog(page, served, catalog(served))
    page.get_by_role('searchbox').fill(query)
    expect(page.locator('.catalog-search__status')).to_contain_text('0 models and 9 recipes')
    expect(page.locator('.catalog-search__results > li')).to_have_count(9)
    links = page.locator('.catalog-search__results a')
    expect(links).to_have_count(9 if query == 'RhOaI' else 18)
    if query == 'RhOaI':
        assert all('rhoai' in value for value in links.all_text_contents())


def test_empty_reset_no_results_and_safe_text(page, served):
    open_catalog(page, served, catalog(served))
    search = page.get_by_role('searchbox')
    for query in ['', '   ']:
        search.fill(query)
        expect(page.locator('.catalog-search__results')).to_be_hidden()
        expect(page.locator('.catalog-search__status')).to_be_empty()
    search.fill('<img src=x onerror=alert(1)>')
    expect(page.get_by_role('status')).to_contain_text('No results')
    expect(page.locator('.catalog-search__results img')).to_have_count(0)
    search.fill('model-2')
    expect(page.get_by_role('status')).to_contain_text('1 models and 1 recipes')
    page.get_by_role('button', name='Clear', exact=True).click()
    expect(search).to_have_value('')
    expect(search).to_be_focused()
    search.fill('model')
    search.press('Escape')
    expect(search).to_have_value('')
    expect(page.locator('.catalog-search__results')).to_be_hidden()


def test_exact_navigation_overrides_featured_resets_filters_and_history(page, served):
    payload = catalog(served)
    open_catalog(page, served, payload)
    page.get_by_role('radiogroup', name='Platform', exact=True).get_by_role('radio', name='vLLM', exact=True).check()
    page.get_by_role('searchbox').fill('rhoai')
    target = next(entry for entry in payload['entries']
                  if entry['model_id'] == 'model-2' and entry['platform']['stack'] == 'rhoai')
    link = page.locator('.catalog-search__results a').nth(2)
    assert parse_qs(urlparse(link.get_attribute('href')).query)['entry'] == [target['id']]
    link.focus()
    link.press('Enter')
    expect(page.locator('input[name="catalog-recipe"]:checked')).to_have_value(target['id'])
    expect(page.locator('input[name="catalog-recipe"]:checked')).to_be_focused()
    assert page.evaluate('state.filters') == {}
    expect(page.get_by_role('status')).to_contain_text('Configuration filters reset')
    page.reload()
    expect(page.locator('input[name="catalog-recipe"]:checked')).to_have_value(target['id'])
    page.go_back()
    assert page.evaluate('state.modelId') == 'model-0'
    page.go_forward()
    expect(page.locator('input[name="catalog-recipe"]:checked')).to_have_value(target['id'])


def test_blocked_and_model_only_results(page, served):
    open_catalog(page, served, catalog(served))
    page.get_by_role('searchbox').fill('model-1')
    page.locator('.catalog-search__results a').filter(has_text='rhoai').click()
    expect(page.locator('#app')).to_contain_text('Synthetic blocked target')
    page.get_by_role('searchbox').fill('model-9')
    page.get_by_role('link', name='Model: Discovery Model 9 (model-9)', exact=True).click()
    expect(page.locator('#app')).to_contain_text('No recipes match')
    assert page.evaluate('state.modelId') == 'model-9'


@pytest.mark.parametrize('width', [320, 390, 600, 768, 1920])
def test_search_responsive_keyboard(page, served, width):
    page.set_viewport_size({'width': width, 'height': 844})
    open_catalog(page, served, catalog(served))
    search = page.get_by_role('searchbox')
    search.focus()
    search.fill('model-2')
    search.press('Tab')
    expect(page.get_by_role('button', name='Clear', exact=True)).to_be_focused()
    page.keyboard.press('Tab')
    expect(page.locator('.catalog-search__results a').first).to_be_focused()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    box = search.bounding_box()
    assert box['width'] > 100
    assert page.locator('.nav').bounding_box()['height'] < 300
    icon = page.get_by_role('link', name='View on GitHub').bounding_box()
    assert icon['x'] + icon['width'] >= width - 24


def test_workloads_has_no_inert_search(page, served):
    page.goto(served[0] + '/workloads.html')
    expect(page.get_by_role('searchbox')).to_have_count(0)
    expect(page.locator('body')).not_to_contain_text('Search unavailable')
