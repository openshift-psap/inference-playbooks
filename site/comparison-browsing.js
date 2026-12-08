/* Candidate visibility only; never changes explicit selection or eligibility. */
(function (root) {
  'use strict';
  const dimensions = [
    {id: 'model', label: 'Model'},
    {id: 'hardware', label: 'Hardware'},
    {id: 'platform', label: 'Tested platform / version'},
    {id: 'recipe', label: 'Recipe'}
  ];
  const recorded = value => typeof value === 'string' && value.trim() ? value : null;
  function fact(run, dimension) {
    const model = recorded(run.model_id), recipe = recorded(run.recipe_id);
    const platform = run.tested?.platform;
    let values, label;
    switch (dimension) {
      case 'model':
        values = [model]; label = model || 'Model not recorded'; break;
      case 'hardware':
        values = [recorded(run.tested?.accelerator_key)];
        label = values[0] || 'Hardware not recorded'; break;
      case 'platform': {
        const stack = recorded(platform?.stack), version = recorded(platform?.version);
        values = [stack, version];
        label = stack || version ? `${stack || 'Stack not recorded'} / ${version || 'Version not recorded'}` : 'Tested platform not recorded';
        break;
      }
      case 'recipe':
        values = [model, recipe];
        label = `${model || 'Model not recorded'} / ${recipe || 'Recipe not recorded'}`; break;
      default: throw new Error(`Unknown run facet: ${dimension}`);
    }
    return {value: JSON.stringify(values), label};
  }
  function options(runs, dimension) {
    const found = new Map();
    for (const run of runs) {
      const item = fact(run, dimension);
      found.set(item.value, item);
    }
    return [...found.values()].sort((a, b) => a.label.localeCompare(b.label) || a.value.localeCompare(b.value));
  }
  const matches = (run, filters) => dimensions.every(({id}) => !filters[id] || fact(run, id).value === filters[id]);
  const api = {dimensions, fact, options, matches};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.ComparisonBrowsing = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
