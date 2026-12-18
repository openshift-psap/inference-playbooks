"""Scope availability follows explicit model-wide recipe facts."""
import copy

import pytest
from playwright.sync_api import expect

from test_hardware_availability import catalog


def option(page, name, group='Scope'):
    return page.get_by_role('radiogroup', name=group, exact=True).get_by_role('radio', name=name, exact=True)


@pytest.mark.parametrize('model,available,unavailable', [
    ('gemma-4', 'Single-node', 'Multi-node'),
    ('kimi-k3', 'Multi-node', 'Single-node'),
])
def test_scope_explanation_keyboard_and_mobile(page, served, model, available, unavailable):
    page.set_viewport_size({'width': 390, 'height': 900})
    page.goto(f'{served[0]}?model={model}')
    radio = option(page, unavailable)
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
    expect(option(page, available)).to_be_checked()
    expect(option(page, available)).to_be_focused()
    page.keyboard.press('ArrowRight')
    expect(option(page, 'All')).to_be_focused()
    page.keyboard.press('Tab')
    expect(option(page, 'All', 'Platform')).to_be_focused()
    assert page.evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth')
    assert page.locator('[data-filter="scope"] label').evaluate_all(
        'els => els.every(el => el.scrollWidth <= el.clientWidth)')


@pytest.mark.parametrize('group,value', [
    ('Platform', 'vLLM'), ('GPU model', 'H200'),
    ('Workload', '8k/1k'), ('Contributor labels', 'single-only'),
])
def test_scope_independent_of_recipe_and_strict_filters(page, served, group, value):
    payload = catalog(served)
    payload['entries'][0]['custom_labels'] = ['single-only']
    payload['entries'][1]['custom_labels'] = []
    page.route('**/catalog.json', lambda route: route.fulfill(json=payload))
    page.goto(f'{served[0]}?model={payload["models"][0]["id"]}&entry=hardware-1')
    for scope in ['Single-node', 'Multi-node']:
        expect(option(page, scope)).to_be_enabled()
    option(page, value, group).check()
    option(page, 'Multi-node').check()
    expect(page.locator('.recipe-option')).to_have_count(0)
    expect(page.locator('.banner')).to_contain_text('No recipes match')
    expect(option(page, value, group)).to_be_checked()
    expect(option(page, 'Multi-node')).to_be_focused()
    for scope in ['Single-node', 'Multi-node']:
        expect(option(page, scope)).to_be_enabled()
    option(page, 'Single-node').check()
    expect(page.locator('input[name="catalog-recipe"]:checked')).to_have_value('hardware-0')


def test_model_reset_blocked_empty_and_added_scope(page, served):
    payload = catalog(served)
    page.route('**/catalog.json', lambda route: route.fulfill(json=payload))
    page.goto(f'{served[0]}?model={payload["models"][0]["id"]}')
    option(page, 'Single-node').check()
    page.locator('input[name="catalog-model"]').nth(1).check()
    expect(option(page, 'All')).to_be_checked()
    expect(option(page, 'Single-node')).to_be_disabled()
    option(page, 'Multi-node').check()
    expect(page.locator('.banner--pending')).to_contain_text('Synthetic blocked recipe')
    page.get_by_role('button', name='Change model').click()
    page.locator('input[name="catalog-model"]').nth(2).check()
    expect(option(page, 'All')).to_be_checked()
    expect(option(page, 'All')).to_be_enabled()
    for scope in ['Single-node', 'Multi-node']:
        expect(option(page, scope)).to_be_disabled()
    entry = copy.deepcopy(payload['entries'][0])
    entry.update(id='added-scope', model_id=payload['models'][2]['id'])
    payload['entries'].append(entry)
    page.reload()
    expect(option(page, 'Single-node')).to_be_enabled()
    expect(option(page, 'Multi-node')).to_be_disabled()


def test_navigation_resets_unavailable_scope(page, served):
    payload = catalog(served)
    page.route('**/catalog.json', lambda route: route.fulfill(json=payload))
    page.goto(f'{served[0]}?model={payload["models"][1]["id"]}&entry=stale')
    expect(option(page, 'All')).to_be_checked()
    page.evaluate("""model => history.pushState(null, '', '?model=' + model)""",
                  payload['models'][0]['id'])
    page.reload()
    option(page, 'Single-node').check()
    page.go_back()
    expect(option(page, 'All')).to_be_checked()
    expect(option(page, 'Single-node')).to_be_disabled()
    expect(page.locator('[data-filter="scope"] input:disabled:checked')).to_have_count(0)
