"""The real catalog gate preserves ordinary model selection."""
from playwright.sync_api import expect


def test_search_gate_and_model_selection_still_work(page, live_served):
    url, payload = live_served
    page.goto(url)

    expect(page.locator('#app')).not_to_be_empty()
    search = page.get_by_role('searchbox')
    if len({item['id'] for item in payload['models']}) < 10:
        expect(search).to_have_count(0)
    else:
        expect(search).to_be_enabled()
    expect(page.locator('body')).not_to_contain_text('Search unavailable')

    model = page.locator('input[name="catalog-model"]:checked')
    expect(model).to_be_enabled()
    initial_model = model.input_value()
    if len(payload['models']) == 1:
        expect(model).to_have_value(payload['models'][0]['id'])
        return
    target = next(item for item in payload['models'] if item['id'] != initial_model)
    page.get_by_role('radio', name=target['name'], exact=True).check()
    expect(page.locator('input[name="catalog-model"]:checked')).to_have_value(target['id'])
    expect(page.locator('.model-card')).to_contain_text(target['name'])
