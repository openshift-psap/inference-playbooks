"""GPU recipe existence is model-wide, including blocked entries."""
import copy
from urllib.parse import urlencode

import pytest
from playwright.sync_api import expect


def option(page, name, group='GPU model'):
    if group == 'Version':
        return page.get_by_role('group', name=group, exact=True).get_by_role('checkbox', name=name, exact=True)
    return page.get_by_role('radiogroup', name=group, exact=True).get_by_role('radio', name=name, exact=True)


def catalog(served):
    payload = copy.deepcopy(served[1])
    payload['models'] = payload['models'][:3]
    base = payload['entries'][0]
    entries = []
    for index, gpu in enumerate(['h200', 'B200', 'H100']):
        entry = copy.deepcopy(base)
        entry.update(id=f'hardware-{index}', recipe_id=f'recipe-{index}', model_id=payload['models'][index // 2]['id'],
                     blocked=index == 2, reason='Synthetic blocked recipe', evidence=[],
                     scope='single-node' if index == 0 else 'multi-node',
                     workload_profile='guidellm-8k1k' if index == 0 else 'aiperf-agentx-128k')
        entry['platform'] = {'stack': 'vllm' if index == 0 else 'rhoai', 'version': f'v{index + 1}.0.0'}
        entry['hardware']['data']['accelerators']['model'] = gpu
        entry['hardware']['path'] = 'hardware-profiles/b300.yaml'
        entry['hardware']['accelerator_key'] = 'nvidia-b300-x8'
        entries.append(entry)
    payload['entries'] = entries
    return payload


def test_kimi_disabled_explanations_and_keyboard(page, served):
    page.set_viewport_size({'width': 390, 'height': 900})
    page.goto(f'{served[0]}?model=kimi-k3')
    for gpu in ['All', 'H200']:
        expect(option(page, gpu)).to_be_enabled()
    for gpu in ['B300', 'B200', 'H100']:
        radio = option(page, gpu)
        expect(radio).to_be_disabled()
        expect(radio.locator('..')).to_have_class('filter-option filter-option--unavailable')
        description = radio.get_attribute('aria-describedby')
        assert description
        expect(page.locator(f'#{description}')).to_have_text('No recipe available')
        expect(page.locator(f'#{description}')).to_be_visible()
        before = page.evaluate('JSON.stringify(state)')
        radio.locator('..').click(force=True)
        assert page.evaluate('JSON.stringify(state)') == before
    option(page, 'All').focus()
    page.keyboard.press('ArrowRight')
    expect(option(page, 'H200')).to_be_checked()
    expect(option(page, 'H200')).to_be_focused()
    page.keyboard.press('ArrowRight')
    expect(option(page, 'All')).to_be_focused()
    assert page.evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth')
    assert page.locator('[data-filter="gpu_model"] label').evaluate_all(
        'els => els.every(el => el.scrollWidth <= el.clientWidth)')


@pytest.mark.parametrize('group,value', [
    ('Platform', 'vLLM'), ('Version', 'v1.0.0'),
    ('Scope', 'Single-node'), ('Workload', '8k/1k'),
])
def test_availability_independent_of_recipe_and_filters(page, served, group, value):
    payload = catalog(served)
    if group == 'Version':
        payload['entries'][1]['platform']['stack'] = 'vllm'
    page.route('**/catalog.json', lambda route: route.fulfill(json=payload))
    page.goto(served[0])
    page.locator('input[name="catalog-recipe"][value="hardware-1"]').check()
    option(page, 'H200').check()
    expect(option(page, 'B200')).to_be_enabled()
    expect(option(page, 'B300')).to_be_disabled()
    if group == 'Version':
        option(page, 'vLLM', 'Platform').check()
    option(page, value, group).check()
    option(page, 'B200').check()
    expect(page.locator('.recipe-option')).to_have_count(0)
    expect(option(page, value, group)).to_be_checked()
    expect(option(page, 'H200')).to_be_enabled()
    expect(option(page, 'B200')).to_be_enabled()
    expect(option(page, 'B200')).to_be_focused()
    expect(page.locator('.banner')).to_contain_text('No recipes match')


def test_model_reset_blocked_empty_and_new_recipe(page, served):
    payload = catalog(served)
    page.route('**/catalog.json', lambda route: route.fulfill(json=payload))
    page.goto(served[0])
    option(page, 'B200').check()
    page.locator('input[name="catalog-model"]').nth(1).check()
    expect(option(page, 'All')).to_be_checked()
    expect(option(page, 'B200')).to_be_disabled()
    option(page, 'H100').check()
    expect(page.locator('.banner--pending')).to_contain_text('Synthetic blocked recipe')
    page.get_by_role('button', name='Change model').click()
    page.locator('input[name="catalog-model"]').nth(2).check()
    expect(option(page, 'All')).to_be_checked()
    expect(option(page, 'All')).to_be_enabled()
    for gpu in ['B300', 'B200', 'H200', 'H100']:
        expect(option(page, gpu)).to_be_disabled()
    entry = copy.deepcopy(payload['entries'][0])
    entry.update(id='added-b300', model_id=payload['models'][2]['id'])
    entry['hardware']['data']['accelerators']['model'] = 'B300'
    payload['entries'].append(entry)
    page.reload()
    expect(option(page, 'B300')).to_be_enabled()
    option(page, 'B300').check()
    expect(page.locator('input[name="catalog-recipe"]:checked')).to_have_value('added-b300')


@pytest.mark.parametrize('entry', ['stale-entry', 'hardware-2'])
def test_stale_urls_and_popstate_focus_recovery(page, served, entry):
    payload = catalog(served)
    page.route('**/catalog.json', lambda route: route.fulfill(json=payload))
    query = urlencode({'model': payload['models'][0]['id'], 'entry': entry})
    page.goto(f'{served[0]}?{query}')
    expect(page.locator('input[name="catalog-recipe"]:checked')).to_have_value('hardware-0')
    option(page, 'B200').check()
    page.evaluate("""model => {
        history.pushState(null, '', '?model=' + encodeURIComponent(model) + '&entry=hardware-0');
        dispatchEvent(new PopStateEvent('popstate'));
    }""", payload['models'][1]['id'])
    expect(option(page, 'B200')).to_be_disabled()
    expect(option(page, 'All')).to_be_checked()
    expect(page.locator('input[name="catalog-recipe"]:checked')).to_have_value('hardware-2')
    expect(page.locator('input[name="catalog-recipe"]:checked')).to_be_focused()
    expect(page.locator('[data-filter="gpu_model"] input:disabled:checked')).to_have_count(0)
