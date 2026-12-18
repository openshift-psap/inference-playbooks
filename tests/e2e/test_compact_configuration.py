"""Viewport acceptance and singleton version metadata for compact configuration."""
import copy

import pytest
from playwright.sync_api import expect


@pytest.mark.parametrize('model,count', [('kimi-k3', 1), ('gemma-4', 3)])
@pytest.mark.parametrize('width,height', [(1678, 909), (839, 909), (390, 844)])
def test_configuration_geometry(page, served, model, count, width, height):
    # The above-the-fold budget assumes one row of five model cards. Keep that
    # fixture stable as the catalog grows; test_model_card_layout separately
    # exercises larger catalogs and verifies that all choices wrap visibly.
    payload = copy.deepcopy(served[1])
    model_ids = {'gemma-4', 'glm-5.2', 'glm-5.3', 'kimi-k3', 'qwen3-235b-a22b'}
    payload['models'] = [item for item in payload['models'] if item['id'] in model_ids]
    payload['entries'] = [entry for entry in payload['entries'] if entry['model_id'] in model_ids]
    assert len(payload['models']) == 5
    # Keep the single- and multi-option geometry cases stable when a model
    # gains recipes or platforms. Other tests exercise the full catalog.
    model_entries = [entry for entry in payload['entries'] if entry['model_id'] == model]
    assert len(model_entries) >= count
    payload['entries'] = [
        entry for entry in payload['entries'] if entry['model_id'] != model
    ] + model_entries[:count]
    page.route('**/catalog.json', lambda route: route.fulfill(json=payload))
    page.set_viewport_size({'width': width, 'height': height})
    page.goto(f'{served[0]}?model={model}')
    expect(page.locator('.recipe-option')).to_have_count(count)
    page.evaluate('document.fonts.ready')
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    fields = page.locator('.configuration-filters > :is(fieldset, .version-metadata)')
    boxes = fields.evaluate_all('els => els.map(el => el.getBoundingClientRect().toJSON())')
    if width == 1678:
        assert boxes[0]['top'] == boxes[1]['top'] == boxes[2]['top']
        assert boxes[3]['top'] >= max(box['bottom'] for box in boxes[:3])
        assert boxes[3]['top'] == boxes[4]['top']
        assert page.locator('.tabs').bounding_box()['y'] + page.locator('.tabs').bounding_box()['height'] < height
        # A meaningful beginning of active content, not just its border.
        assert page.locator('.panel h2').first.bounding_box()['y'] + 40 < height
    else:
        assert all(right['top'] >= left['bottom'] for left, right in zip(boxes, boxes[1:]))
    assert page.locator('.filter-option').evaluate_all('''els => els.every(el => {
        const box = el.getBoundingClientRect();
        return box.height >= 32 && box.width >= 32 && el.scrollWidth <= el.clientWidth;
    })''')
    assert page.locator('.recipe-option').evaluate_all('''els => els.every(el =>
        el.scrollWidth <= el.clientWidth && [...el.children].every(child =>
            child.scrollWidth <= child.clientWidth))''')


def test_mobile_model_picker_keeps_keyboard_selection(page, served):
    page.set_viewport_size({'width': 390, 'height': 844})
    page.goto(f'{served[0]}?model=kimi-k3')
    picker = page.get_by_role('button', name='Change model')
    expect(picker).to_have_attribute('aria-expanded', 'false')
    expect(page.locator('.model-options')).to_be_hidden()
    expect(page.get_by_role('heading', name='Filter recipes')).to_be_in_viewport()
    picker.press('Enter')
    page.keyboard.press('Tab')
    selected = page.locator('input[name="catalog-model"]:checked')
    expect(selected).to_have_value('kimi-k3')
    selected.press('ArrowDown')
    expect(selected).to_be_focused()
    expect(selected).not_to_have_value('kimi-k3')
    name = selected.get_attribute('aria-label')
    selected.press('Enter')
    expect(picker).to_be_focused()
    expect(page.locator('.model-options')).to_be_hidden()
    expect(page.get_by_role('heading', level=1)).to_have_text(name)


def test_single_version_metadata_preserves_selection_and_navigation(page, served):
    page.goto(f'{served[0]}?model=kimi-k3')
    page.get_by_role('radiogroup', name='Recipes').get_by_role('radio', name='vllm ').check()
    selected = page.locator('input[name="catalog-recipe"]:checked').input_value()
    platform = page.get_by_role('radiogroup', name='Platform', exact=True)
    platform.get_by_role('radio', name='vLLM', exact=True).check()
    expect(page.get_by_role('radiogroup', name='Version', exact=True)).to_have_count(0)
    entry = next(entry for entry in served[1]['entries'] if entry['id'] == selected)
    expect(page.locator('.version-metadata')).to_have_text('Version' + entry['platform']['version'])
    assert page.evaluate("state.filters.version") is None
    page.keyboard.press('Tab')
    expect(page.locator('input[name="catalog-recipe"]:checked')).to_be_focused()
    expect(page.locator('input[name="catalog-recipe"]:checked')).to_have_value(selected)
    scope = page.get_by_role('radiogroup', name='Scope', exact=True)
    expect(scope.get_by_role('radio', name='Single-node', exact=True)).to_be_disabled()
    scope.get_by_role('radio', name='Multi-node', exact=True).check()
    expect(page.locator('.recipe-option')).to_have_count(1)
    expect(page.locator('.version-metadata')).to_contain_text(entry['platform']['version'])
    platform.get_by_role('radio', name='All', exact=True).check()
    expect(page.get_by_role('group', name='Version', exact=True).locator('input:checked')).to_have_count(0)
    expect(scope.get_by_role('radio', name='Multi-node', exact=True)).to_be_checked()
    page.goto(f'{served[0]}?model=gemma-4')
    page.go_back()
    expect(page.locator('input[name="catalog-model"]:checked')).to_have_value('kimi-k3')
    expect(page.locator('input[name="catalog-recipe"]:checked')).to_have_value(selected)
