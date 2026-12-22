"""Synthetic curation fixtures: no production featured target is implied."""
import copy
import json
from urllib.parse import urlencode

import pytest
from playwright.sync_api import expect


@pytest.fixture
def featured_catalog(served):
    payload = copy.deepcopy(served[1])
    payload['models'] = payload['models'][:2]
    first, featured = [model['id'] for model in payload['models']]
    base = copy.deepcopy(next(entry for entry in payload['entries'] if not entry['blocked']))
    payload['entries'] = []
    # Deliberately reverse lexical order and provide a blocked earlier identity.
    for model, recipe, blocked in [(first, 'z', False), (first, 'a', False),
                                    (featured, 'z', False), (featured, 'b', False),
                                    (featured, 'a', True)]:
        entry = copy.deepcopy(base)
        identity = [model, recipe, 'rhoai', '3.6']
        entry.update(id=json.dumps(identity, separators=(',', ':')), identity=identity,
                     model_id=model, recipe_id=recipe, platform={'stack': 'rhoai', 'version': '3.6'},
                     blocked=blocked, evidence=[])
        payload['entries'].append(entry)
    for model in payload['models']:
        model['entry_ids'] = [entry['id'] for entry in payload['entries'] if entry['model_id'] == model['id']]
    payload['featured'] = {'model_id': featured, 'stack': 'rhoai', 'version': '3.6'}
    return payload


def open_catalog(page, served, payload, query=''):
    page.route('**/catalog.json', lambda route: route.fulfill(json=payload))
    page.goto(served[0] + query)
    expect(page.locator('#app')).not_to_be_empty()
    expect(page.locator('#app')).not_to_contain_text('Failed to load')


def selected(page, entry):
    expect(page.locator('input[name="catalog-recipe"]:checked')).to_have_value(entry['id'])
    assert page.evaluate('state.modelId') == entry['model_id']


def test_source_configured_feature_is_shown_on_bare_url(page, live_served):
    payload = live_served[1]
    featured = payload['featured']
    targets = [entry for entry in payload['entries'] if not entry['blocked']
               and entry['model_id'] == featured['model_id']
               and entry['platform'] == {'stack': featured['stack'], 'version': featured['version']}
               and ('recipe_id' not in featured or entry['recipe_id'] == featured['recipe_id'])]
    assert targets, 'The source-authored featured target should be available'
    page.goto(live_served[0])
    selected(page, min(targets, key=lambda entry: entry['id']))
    expect(page.locator('.configuration-summary')).to_contain_text(f"{featured['stack']} {featured['version']}")


@pytest.mark.parametrize('exact', [False, True])
def test_featured_refresh_unrelated_query_and_user_selection(page, served, featured_catalog, exact):
    payload = featured_catalog
    if exact:
        payload['featured']['recipe_id'] = 'z'
    target = payload['entries'][2 if exact else 3]
    open_catalog(page, served, payload, '?campaign=example')
    selected(page, target)
    assert page.url.endswith('?campaign=example')
    page.reload()
    selected(page, target)
    other = payload['entries'][3 if exact else 2]
    page.locator('input[name="catalog-recipe"]').evaluate_all(
        '(inputs, id) => inputs.find(input => input.value === id).click()', other['id'])
    selected(page, other)
    scope = {'single-node': 'Single-node', 'multi-node': 'Multi-node'}[other['scope']]
    page.get_by_role('radiogroup', name='Scope', exact=True).get_by_role('radio', name=scope, exact=True).check()
    selected(page, other)
    page.reload()
    selected(page, other)
    assert page.evaluate('localStorage.length + sessionStorage.length') == 0
    assert page.context.cookies() == []


@pytest.mark.parametrize('query,expected', [
    ({'model': 'first'}, 0), ({'model': 'first', 'entry': 'exact'}, 1),
    ({'model': 'first', 'entry': 'missing'}, 0),
    ({'model': 'missing'}, 0), ({'model': ''}, 0),
    ({'entry': 'missing'}, 0), ({'entry': ''}, 0),
    ({'model': 'first', 'entry': 'other-model'}, 0),
])
def test_explicit_selection_retains_recovery(page, served, featured_catalog, query, expected):
    payload = featured_catalog
    substitutions = {'first': payload['models'][0]['id'], 'exact': payload['entries'][1]['id'],
                     'other-model': payload['entries'][2]['id']}
    query = {key: substitutions.get(value, value) for key, value in query.items()}
    open_catalog(page, served, payload, '?' + urlencode(query))
    selected(page, payload['entries'][expected])


@pytest.mark.parametrize('failure', ['model_id', 'stack', 'version', 'recipe_id', 'blocked'])
def test_unavailable_featured_stable_fallback(page, served, featured_catalog, failure):
    payload = featured_catalog
    if failure == 'blocked':
        payload['featured']['recipe_id'] = 'a'
    else:
        payload['featured'][failure] = 'missing'
    target = min((entry for entry in payload['entries'] if not entry['blocked']), key=lambda entry: entry['id'])
    payload['entries'].reverse()
    payload['models'].reverse()
    open_catalog(page, served, payload)
    selected(page, target)


def test_omitted_setting_retains_array_order(page, served, featured_catalog):
    payload = featured_catalog
    del payload['featured']
    open_catalog(page, served, payload)
    selected(page, payload['entries'][0])


def test_featured_tie_break_ignores_catalog_order(page, served, featured_catalog):
    payload = featured_catalog
    target = payload['entries'][3]
    payload['entries'].reverse()
    payload['models'].reverse()
    open_catalog(page, served, payload)
    selected(page, target)


def test_back_forward_resolves_bare_url(page, served, featured_catalog):
    payload = featured_catalog
    open_catalog(page, served, payload)
    selected(page, payload['entries'][3])
    page.evaluate('(url) => { history.pushState(null, "", url); dispatchEvent(new PopStateEvent("popstate")); }',
                  '?' + urlencode({'model': payload['models'][0]['id'], 'entry': payload['entries'][1]['id']}))
    selected(page, payload['entries'][1])
    page.go_back()
    selected(page, payload['entries'][3])
    page.go_forward()
    selected(page, payload['entries'][1])


@pytest.mark.parametrize('kind', ['empty', 'model-only', 'blocked'])
def test_no_available_entries_keep_inspectable_states(page, served, featured_catalog, kind):
    payload = featured_catalog
    if kind == 'blocked':
        for entry in payload['entries']:
            entry['blocked'] = True
    else:
        payload['entries'] = []
        if kind == 'empty':
            payload['models'] = []
    open_catalog(page, served, payload)
    text = {'empty': 'No models are available', 'model-only': 'No recipes match',
            'blocked': 'blocked'}[kind]
    expect(page.locator('#app')).to_contain_text(text)
