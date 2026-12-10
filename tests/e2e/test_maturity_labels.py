"""Independent contribution and validation labels in both selection surfaces."""
import copy
import json

import pytest
from playwright.sync_api import expect


@pytest.mark.parametrize('labels', [['validated'], ['contributed', 'validated'], ['contributed']])
def test_origin_and_validation_labels(page, served, labels):
    payload = copy.deepcopy(served[1])
    entry = payload['entries'][0]
    entry['maturity_labels'] = labels
    entry['maturity'] = labels[-1]
    page.route('**/catalog.json', lambda route: route.fulfill(
        body=json.dumps(payload), content_type='application/json'))
    page.goto(f'{served[0]}/?model={entry["model_id"]}')
    header = page.locator('.model-meta')
    # Both the model header and selected recipe card must retain contribution
    # origin when the effective maturity becomes validated.
    for label in labels:
        expect(header.locator('.status-badge').filter(has_text=label)).to_be_visible()
        expect(page.locator('.recipe-option--selected .status-badge').filter(has_text=label)).to_be_visible()
    if 'contributed' not in labels:
        expect(header.locator('.status-badge').filter(has_text='contributed')).to_have_count(0)
