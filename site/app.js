// Inference Playbooks — v4 recipe catalog renderer.
// Retains the contributor shell, fonts, styles, selectors, tabs and drawers.
// Contributor prose is text, never executable HTML. Preview requires HTTP.
let CATALOG = null;
let modelsExpanded = !matchMedia('(max-width: 600px)').matches;
let state = { modelId: null, entryId: null, tab: 'config', filters: {} };
const app = document.getElementById('app');
const navModel = document.getElementById('nav-model');

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined && text !== null) element.textContent = String(text);
  if (className) element.className = className;
  return element;
}
function currentModel() { return CATALOG.models.find(model => model.id === state.modelId); }
function modelEntries() { return CATALOG.entries.filter(entry => entry.model_id === state.modelId); }
function currentView() { return modelEntries().find(entry => entry.id === state.entryId); }
function platformKey(entry) { return `${entry.platform.stack} ${entry.platform.version}`; }
function recipePlatform(entry) {
  const {stack, version} = entry.platform;
  const engine = entry.engine.version;
  if (stack === 'vllm') {
    const release = version.replace(/^v(?=\d)/, '');
    if (engine && release === engine) return `vLLM ${release}`;
    return `vLLM ${release} · Engine: ${engine || 'Unknown'}`;
  }
  const platform = stack === 'rhoai' ? `RHOAI ${version}` : platformKey(entry);
  return `${platform} · Engine: ${engine || 'Unknown'}`;
}
function recipeParallelism(entry) {
  const parallelism = entry.serving.parallelism;
  return ['tp', 'pp', 'dp'].filter(key => parallelism?.[key] > 1)
    .map(key => `${key.toUpperCase()}${parallelism[key]}`).join(' · ');
}
function workloadLabel(value) {
  return { 'guidellm-8k1k': '8k/1k', 'aiperf-agentx-128k': 'Agentic workload (128K)', 'aiperf-agentx-1m': 'Agentic workload (1M)', 'aiperf-agentx-unlimited-context': 'Agentic workload (unlimited)' }[value] || value;
}
function recipeLabel(entry) {
  const accelerators = entry.hardware.data.accelerators;
  return `${workloadLabel(entry.workload_profile)} — ${entry.gpu_allocation.declared_gpus_per_replica ?? 'Unknown'} ${accelerators.model} GPUs per replica (${accelerators.count_per_node} per host) — ${entry.scope} — ${platformKey(entry)}`;
}
function isDisaggregated(entry) {
  return ['prefix', 'disaggregated', 'prefill-decode'].includes(entry.serving.router?.strategy);
}
function parallelismRows(parallelism) {
  const rows = [['Tensor parallelism (TP)', parallelism.tp > 1 ? `${parallelism.tp} GPUs per tensor-parallel group` : '1 GPU (no tensor sharding)']];
  if (parallelism.pp > 1) rows.push(['Pipeline parallelism (PP)', `${parallelism.pp} pipeline stages`]);
  if (parallelism.dp > 1) rows.push(['Data parallelism (DP)', `${parallelism.dp} data-parallel ranks`]);
  return rows;
}
function maturityBadge(maturity) {
  const style = { 'day-zero': 'pending', contributed: 'contributed', validated: 'verified', production: 'verified' }[maturity] || 'neutral';
  return node('span', maturity, `status-badge status-badge--${style}`);
}
function isStandaloneAlternative(entry) {
  return !entry.blocked && entry.platform.stack === 'vllm' &&
    !entry.evidence.some(item => samePlatform(testedOn(item), entry.platform)) &&
    CATALOG.entries.some(other => other.model_id === entry.model_id && other.recipe_id === entry.recipe_id &&
      other.platform.stack === 'rhoai' && !other.blocked);
}
function displayedMaturityLabels(entry) {
  const labels = entry.maturity_labels || [entry.maturity];
  return isStandaloneAlternative(entry) ? labels.filter(label => label !== 'contributed') : labels;
}
function renderRecipeTechnical(entry) {
  const technical = node('details', null, 'recipe-technical');
  technical.append(node('summary', 'Technical recipe identity and source rationale'), node('p', `Recipe ID: ${entry.recipe_id}`), node('p', `Platform entry: ${entry.id} — ${platformKey(entry)}`), sourceLink(entry.source, 'Recipe source'));
  const profile = entry.notes?.profile || {};
  const rationale = [profile.label, profile.headline, entry.notes?.default_stance].filter(Boolean);
  if (rationale.length) {
    technical.append(node('p', 'Selection rationale — source prose, not a measured recommendation.'), sourceLink(entry.notes_source, 'Selection rationale source'));
    rationale.forEach(text => technical.append(node('p', text)));
  } else technical.append(node('p', 'No selection rationale supplied'));
  technical.append(table(['Technical detail', 'Value'], [
    ['Hardware profile', `${entry.hardware.path} revision ${entry.hardware.revision}`],
    ['Declared serving allocation (per replica)', `${entry.gpu_allocation.declared_gpus_per_replica} GPUs`],
    ['Image', entry.serving.image], ['Image kind', entry.serving.image_usage?.kind || 'Not classified'],
    ['Image notes', entry.serving.image_usage?.note || 'None supplied'],
    ['Optimization target (declared, not a measurement)', entry.optimization_intent], ['Deployment identifier', entry.deployment_mode]
  ]), sourceLink(entry.hardware.source, 'Hardware profile source'), node('p', entry.command_note));
  for (const spec of entry.specs) technical.append(node('p', `${spec.label}: ${spec.state === 'resolved' ? JSON.stringify(spec.value) : 'Unverified source note — inspect final artifacts'} (${spec.source})`));
  return technical;
}
function workloadGroup(key) {
  return { 'guidellm-8k1k': '8k1k', 'IP-8k/1k': '8k1k', 'aiperf-agentx-128k': 'agentic', 'aiperf-agentx-1m': 'agentic', 'aiperf-agentx-unlimited-context': 'agentic' }[key] || null;
}
function samePlatform(a, b) {
  return !!a && a.stack === b.stack && a.version === b.version;
}
function evidenceWorkloads(item, entry) {
  if (!samePlatform(item.run.platform, entry.platform)) return [];
  return recordedWorkloads(item);
}
function recordedWorkloads(item) {
  // Contributor bundles record one workload; Forge snapshots include all harnesses.
  const workload = item.run.workload;
  if (item.run.evidence_source === 'local-aiperf') {
    // Native snapshot controls grouping; a handwritten profile cannot confer coverage.
    return item.run.harness === 'aiperf' && workload?.input_config?.scenario === 'agentx' ? ['agentic'] : [];
  }
  const workloads = item.run.evidence_source === 'contributor-forge'
    ? (workload?.harness === item.run.harness ? [workload] : [])
    : (workload?.expectations?.workloads || []);
  return workloads
    .filter(workload => workload.harness === item.run.harness)
    .map(workload => workloadGroup(workload.key)).filter(Boolean);
}
function matchesWorkload(entry, value) {
  return workloadGroup(entry.workload_profile) === value || entry.evidence.some(item => evidenceWorkloads(item, entry).includes(value));
}
function dimension(entry, key) {
  if (key === 'platform') return { vllm: 'vllm', rhoai: 'rhoai/rhaii', rhaii: 'rhoai/rhaii', 'llm-d': 'llm-d' }[entry.platform.stack] || null;
  if (key === 'gpu_model') return String(entry.hardware.data.accelerators.model || '').toUpperCase();
  if (key === 'workload') return workloadGroup(entry.workload_profile);
  return entry[key];
}
function matchingEntries() {
  return modelEntries().filter(entry => Object.entries(state.filters).every(([key, value]) => {
    if (!value) return true;
    if (key === 'version') return !value.length || value.includes(entry.platform.version);
    if (key === 'custom_label') return (entry.custom_labels || []).includes(value);
    return key === 'workload' ? matchesWorkload(entry, value) : dimension(entry, key) === value;
  }));
}
function updateUrl() {
  const url = new URL(location.href);
  url.searchParams.set('model', state.modelId);
  if (state.entryId) url.searchParams.set('entry', state.entryId);
  else url.searchParams.delete('entry');
  if (state.tab === 'bench') url.searchParams.set('tab', 'benchmark');
  else url.searchParams.delete('tab');
  history.replaceState(null, '', url);
}
function preferredEntry(entries) {
  const first = entries.find(entry => !entry.blocked) || entries[0];
  if (first?.platform.stack !== 'vllm') return first;
  return entries.find(entry => !entry.blocked && entry.recipe_id === first.recipe_id &&
    entry.platform.stack === 'rhoai') || first;
}
function chooseModel(id, requestedEntry = null) {
  state.modelId = CATALOG.models.some(model => model.id === id) ? id : CATALOG.models[0]?.id;
  state.filters = {};
  const entries = modelEntries();
  state.entryId = entries.find(entry => entry.id === requestedEntry)?.id || preferredEntry(entries)?.id || null;
  state.tab = 'config';
}
function mountModelSwitcher() {
  if (!CATALOG.models.length) return;
  for (const model of CATALOG.models) {
    navModel.add(new Option(model.name || model.id, model.id));
  }
  navModel.addEventListener('change', () => {
    modelsExpanded = false;
    chooseModel(navModel.value);
    updateUrl();
    render();
  });
  navModel.hidden = false;
}
// Global discovery uses the full catalog, never the current model's filters.
function mountSearch() {
  const mount = document.getElementById('catalog-search');
  if (new Set(CATALOG.models.map(model => model.id)).size < 10) return;
  const text = values => values.filter(Boolean).join(' ').toLowerCase();
  const models = [...new Map(CATALOG.models.map(model => [model.id, model])).values()];
  const index = models.map(model => ({
    model,
    text: text([model.id, model.name]),
    recipes: new Map(),
  }));
  const byModel = new Map(index.map(item => [item.model.id, item]));
  for (const entry of [...CATALOG.entries].sort((a, b) => a.id.localeCompare(b.id))) {
    const item = byModel.get(entry.model_id);
    if (!item) continue;
    if (!item.recipes.has(entry.recipe_id)) item.recipes.set(entry.recipe_id, []);
    item.recipes.get(entry.recipe_id).push({
      entry,
      text: text([entry.recipe_id, entry.notes?.profile?.label, entry.notes?.profile?.headline,
        entry.hardware.data.accelerators.model, entry.platform.stack, entry.platform.version,
        platformKey(entry), entry.workload_profile, workloadLabel(entry.workload_profile), entry.scope]),
    });
  }
  index.sort((a, b) => a.model.id.localeCompare(b.model.id));
  mount.className = 'catalog-search';
  mount.setAttribute('role', 'search');
  mount.setAttribute('aria-label', 'Dashboard-wide catalog');
  const label = node('label', 'Search all models and recipes');
  label.htmlFor = 'catalog-search-input';
  const controls = node('div', null, 'catalog-search__controls');
  const input = node('input');
  input.id = 'catalog-search-input';
  input.type = 'search';
  input.placeholder = 'Model, recipe, GPU, platform, workload';
  input.setAttribute('aria-describedby', 'catalog-search-help');
  const clear = node('button', 'Clear');
  clear.type = 'button';
  const help = node('p', 'Searches all models. Selecting a result resets configuration filters.', 'catalog-search__help');
  help.id = 'catalog-search-help';
  const status = node('p', '', 'catalog-search__status');
  status.setAttribute('role', 'status');
  status.setAttribute('aria-atomic', 'true');
  const results = node('ul', null, 'catalog-search__results');
  results.setAttribute('aria-label', 'Search results');
  results.hidden = true;
  function reset() {
    input.value = '';
    results.replaceChildren();
    results.hidden = true;
    status.textContent = '';
  }
  function resultLink(label, model, entry) {
    const link = node('a', label);
    const url = new URL(location.href);
    url.searchParams.set('model', model.id);
    url.searchParams.delete('tab');
    if (entry) url.searchParams.set('entry', entry.id);
    else url.searchParams.delete('entry');
    link.href = url.href;
    link.addEventListener('click', event => {
      if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      modelsExpanded = false;
      chooseModel(model.id, entry?.id);
      history.pushState(null, '', url);
      updateUrl();
      reset();
      render();
      status.textContent = `Opened ${model.name || model.id}${entry ? ` — ${entry.recipe_id} — ${platformKey(entry)}` : ''}. Configuration filters reset.`;
      const target = [...app.querySelectorAll('[data-focus-key]')].find(control =>
        control.dataset.focusKey === `recipe:${state.entryId}`)
        || app.querySelector('.model-toggle');
      if (target) target.focus();
      else { app.tabIndex = -1; app.focus(); }
    });
    return link;
  }
  input.addEventListener('input', () => {
    const query = input.value.trim().toLowerCase();
    results.replaceChildren();
    results.hidden = !query;
    if (!query) { status.textContent = ''; return; }
    let modelCount = 0, recipeCount = 0;
    for (const item of index) {
      const modelMatch = item.text.includes(query);
      if (modelMatch) {
        const row = node('li');
        row.append(resultLink(`Model: ${item.model.name || item.model.id} (${item.model.id})`, item.model));
        results.append(row);
        modelCount++;
      }
      for (const [recipeId, entries] of item.recipes) {
        const matches = entries.filter(candidate => modelMatch || candidate.text.includes(query));
        if (!matches.length) continue;
        const row = node('li');
        row.append(node('strong', `${item.model.name || item.model.id} — ${recipeId}`));
        for (const { entry } of matches) {
          row.append(resultLink(`${platformKey(entry)} — ${entry.hardware.data.accelerators.model} — ${workloadLabel(entry.workload_profile)}${entry.blocked ? ' — Blocked' : ''}`, item.model, entry));
        }
        results.append(row);
        recipeCount++;
      }
    }
    status.textContent = modelCount || recipeCount
      ? `${modelCount} models and ${recipeCount} recipes found. Choose a model or a recipe platform.`
      : 'No results. Try a model, recipe, GPU, platform or workload.';
  });
  clear.addEventListener('click', () => { reset(); input.focus(); });
  mount.addEventListener('keydown', event => {
    if (event.key === 'Escape') { event.preventDefault(); reset(); input.focus(); }
  });
  window.addEventListener('popstate', reset);
  controls.append(input, clear);
  mount.append(label, controls, help, status, results);
  mount.hidden = false;
}
function defaultSelection() {
  const featured = CATALOG.featured;
  // Without a featured target, chooseModel selects the first available recipe.
  if (!featured) return {};
  // Sort a copy by exact catalog identity, never presentation order or recency.
  const entries = CATALOG.entries.filter(entry => !entry.blocked)
    .sort((a, b) => a.id < b.id ? -1 : a.id > b.id ? 1 : 0);
  const entry = entries.find(entry => entry.model_id === featured.model_id
    && entry.platform.stack === featured.stack && entry.platform.version === featured.version
    && (featured.recipe_id === undefined || entry.recipe_id === featured.recipe_id)) || entries[0];
  if (entry) return { modelId: entry.model_id, entryId: entry.id };
  // No available entries: retain inspectable blocked/model-only and empty states.
  return { modelId: CATALOG.models.map(model => model.id).sort()[0] };
}
function chooseLocation() {
  const query = new URLSearchParams(location.search);
  // Presence (even an empty/invalid value) means explicit selection. Keep the
  // existing recovery semantics for partial, stale and mismatched deep links.
  const selection = query.has('model') || query.has('entry')
    ? { modelId: query.get('model'), entryId: query.get('entry') }
    : defaultSelection();
  chooseModel(selection.modelId, selection.entryId);
  if (query.get('tab') === 'benchmark' && query.get('entry') === state.entryId) state.tab = 'bench';
}
function selectFilter(key, value) {
  state.filters[key] = value;
  if (key === 'platform') delete state.filters.version;
  // Filters are strict: an unavailable combination remains visible as no results.
  const matches = matchingEntries();
  if (!matches.some(entry => entry.id === state.entryId)) {
    state.entryId = preferredEntry(matches)?.id || null;
  }
  updateUrl(); render();
}
function compareVersions(left, right) {
  // Display ordering only: keep every exact source identity, including opaque labels.
  const pattern = /^v?(\d+)\.(\d+)(?:\.(\d+))?(?:-ea(\d+))?$/i;
  const a = left.match(pattern), b = right.match(pattern);
  if (a && b) {
    for (const index of [1, 2, 3]) {
      const leftNumber = BigInt(a[index] || '0'), rightNumber = BigInt(b[index] || '0');
      if (leftNumber !== rightNumber) return leftNumber < rightNumber ? -1 : 1;
    }
    if (a[4] === undefined && b[4] !== undefined) return 1;
    if (a[4] !== undefined && b[4] === undefined) return -1;
    const leftEA = BigInt(a[4] || '0'), rightEA = BigInt(b[4] || '0');
    if (leftEA !== rightEA) return leftEA < rightEA ? -1 : 1;
  } else if (a || b) return a ? -1 : 1;
  return left < right ? -1 : left > right ? 1 : 0;
}
function filterOptions(key, label, options) {
  const group = node('fieldset', null, 'filter-options');
  const multiple = key === 'version';
  const versions = state.filters.version || [];
  group.dataset.filter = key;
  if (!multiple) group.setAttribute('role', 'radiogroup');
  group.setAttribute('aria-label', label);
  group.append(node('legend', label));
  for (const [value, text] of options) {
    const selected = multiple ? versions.includes(value) : (state.filters[key] || '') === value;
    const unavailable = ['platform', 'gpu_model', 'scope'].includes(key) && value !== '' && !modelEntries().some(entry => dimension(entry, key) === value);
    const option = node('label', null, `filter-option${selected ? ' filter-option--selected' : ''}${unavailable ? ' filter-option--unavailable' : ''}`);
    const input = node('input');
    input.type = multiple ? 'checkbox' : 'radio';
    input.name = `catalog-filter-${key}`; input.value = value; input.checked = selected;
    input.disabled = unavailable;
    if (unavailable && key === 'platform') option.title = 'No recipes for this platform family and selected model.';
    input.dataset.focusKey = `filter:${key}:${value}`;
    input.addEventListener('change', () => {
      if (input.disabled) return;
      const next = multiple ? Array.from(group.querySelectorAll('input:checked'), el => el.value) : value;
      selectFilter(key, next);
    });
    option.append(input, node('span', text));
    if (unavailable && ['gpu_model', 'scope'].includes(key)) {
      const description = node('span', 'No recipe available', 'filter-option-description');
      description.id = `filter-${key}-${value}-description`;
      input.setAttribute('aria-label', text);
      input.setAttribute('aria-describedby', description.id);
      option.append(description);
    }
    group.append(option);
  }
  return group;
}
function sourceLink(source, label = 'Source') {
  if (!source) return node('span', 'Source unavailable');
  try {
    const url = new URL(source.url);
    if (url.protocol !== 'https:' || url.username || url.password) throw new Error('Unsafe URL');
    const link = node('a', label);
    link.href = url.href; link.rel = 'noopener noreferrer';
    return link;
  } catch (_) { return node('span', `${source.path || label} (local preview)`); }
}
function table(headers, rows) {
  const result = node('table', null, 'rht');
  const head = node('thead'), heading = node('tr'), body = node('tbody');
  headers.forEach(text => heading.append(node('th', text)));
  head.append(heading); result.append(head, body);
  for (const row of rows) {
    const tr = node('tr');
    row.forEach(value => tr.append(node('td', value === null || value === undefined ? 'Unknown' : typeof value === 'object' ? JSON.stringify(value) : value)));
    body.append(tr);
  }
  return result;
}
async function copy(body, button, entryId) {
  try {
    if (!navigator.clipboard?.writeText) throw new Error('Clipboard unavailable');
    await navigator.clipboard.writeText(body);
    if (button.isConnected && state.entryId === entryId) button.textContent = 'Copied';
  } catch (_) {
    if (button.isConnected) button.textContent = 'Copy failed — use Download';
  }
}
function download(file) {
  const url = URL.createObjectURL(new Blob([file.body], { type: 'text/plain;charset=utf-8' }));
  const anchor = node('a'); anchor.href = url; anchor.download = file.name;
  document.body.append(anchor); anchor.click(); anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}
function drawer(name, body, downloadable = true) {
  const details = node('details', null, 'drawer'); details.open = true;
  const summary = node('summary', null, 'drawer__summary'); summary.append(node('strong', name));
  const actions = node('div', null, 'drawer__actions');
  const button = node('button', 'Copy'); button.type = 'button';
  const entryId = state.entryId;
  button.addEventListener('click', () => copy(body, button, entryId));
  actions.append(button);
  if (downloadable) {
    const save = node('button', 'Download'); save.type = 'button';
    save.addEventListener('click', () => download({ name, body }));
    actions.append(save);
  }
  const code = node('pre', body, 'drawer__code');
  code.tabIndex = 0;
  details.append(summary, actions, code); return details;
}
function renderModelCard(model, entry) {
  const card = node('div', null, 'model-card');
  const presentation = model.metadata.presentation || {};
  const icon = node('div', presentation.icon_letter || (model.name || model.id)[0] || '?', 'model-card__icon');
  icon.setAttribute('aria-hidden', 'true');
  icon.style.backgroundColor = /^#[a-f0-9]{6}$/i.test(presentation.icon_bg || '') ? presentation.icon_bg : '#4B2E83';
  const hfIdentity = typeof model.metadata.huggingface_id === 'string'
    ? model.metadata.huggingface_id.match(/^([A-Za-z0-9][A-Za-z0-9_-]*)\/([A-Za-z0-9][A-Za-z0-9._-]*)$/) : null;
  const content = node('div'), heading = node('h1');
  const modelName = model.name || model.id;
  heading.append(hfIdentity
    ? sourceLink({ url: `https://huggingface.co/${encodeURIComponent(hfIdentity[1])}/${encodeURIComponent(hfIdentity[2])}` }, modelName)
    : node('span', modelName));
  content.append(heading);
  const meta = node('div', null, 'model-meta');
  const organization = node('span', 'HF organization: ');
  organization.append(hfIdentity
    ? sourceLink({ url: `https://huggingface.co/${encodeURIComponent(hfIdentity[1])}` }, hfIdentity[1])
    : node('span', 'Unknown'));
  meta.append(organization);
  if (entry) {
    const labels = displayedMaturityLabels(entry);
    if (labels.length) {
      const maturity = node('span', 'Recipe maturity: ');
      for (const label of labels) maturity.append(' ', maturityBadge(label));
      meta.append(maturity);
    }
    if (entry.validation.label) {
      const evidence = node('span', 'Evidence: ');
      evidence.append(node('span', entry.validation.label, 'pill--validated'));
      meta.append(evidence);
    }
    meta.append(node('span', `Engine: ${entry.engine.version || 'Unknown'} (${entry.engine.source || 'unresolved'})`));
  }
  content.append(meta);
  if (entry?.validation.qualification) content.append(node('p', `${entry.validation.qualification} Tested on ${entry.validation.tested_platform.stack} ${entry.validation.tested_platform.version}.`));
  card.append(icon, content); return card;
}
function renderContributorLabels(entry) {
  const result = node('span', null, 'contributor-labels');
  result.append(node('strong', 'Contributor labels'),
    node('span', 'Declared characteristics; not verified performance claims', 'contributor-labels__explanation'));
  const values = node('span', null, 'contributor-labels__values');
  for (const value of entry.custom_labels) values.append(node('span', value, 'contributor-label'));
  result.append(values);
  return result;
}
function runIdTag(id) {
  const tag = node('button', 'runID', 'status-badge status-badge--contributed');
  tag.type = 'button';
  tag.title = `Copy run ID: ${id}`;
  tag.setAttribute('aria-label', `Copy runID: ${id}`);
  tag.setAttribute('aria-live', 'polite');
  let timer;
  tag.addEventListener('click', async () => {
    clearTimeout(timer);
    try {
      await navigator.clipboard.writeText(id);
      tag.textContent = 'Copied';
      tag.setAttribute('aria-label', 'Run ID copied');
      timer = setTimeout(() => {
        tag.textContent = 'runID';
        tag.setAttribute('aria-label', `Copy runID: ${id}`);
      }, 1800);
    } catch {
      const field = node('input', null, 'run-id-fallback');
      field.readOnly = true;
      field.value = id;
      field.setAttribute('aria-label', 'Copy run ID manually');
      tag.after(field);
      field.addEventListener('blur', () => field.remove());
      field.focus();
      field.select();
    }
  });
  return tag;
}
function renderCompareToggle(entry) {
  const runs = Comparison.getComparisonRuns(CATALOG).filter(run =>
    run.entry_ids.includes(entry.id) && samePlatform(run.tested.platform, entry.platform));
  if (!runs.length) return node('span');
  const control = node('div', null, 'recipe-compare');
  control.dataset.runIds = JSON.stringify(runs.map(run => run.id));
  const button = node('button', 'Compare');
  button.type = 'button';
  button.setAttribute('aria-label', `Compare benchmarks: ${entry.recipe_id} (${platformKey(entry)})`);
  control.append(button);
  const selected = () => ComparisonSelection.read().run_ids;
  const count = runs.filter(run => selected().includes(run.id)).length;
  if (count) button.textContent = `Compare (${count})`;
  function toggle(id, checked) {
    if (!ComparisonSelection.toggle(id, checked)) {
      const warning = node('p', 'Browser storage unavailable. Add this run by ID on the comparison page.', 'banner');
      warning.setAttribute('role', 'status');
      (control.querySelector('.compare-picker') || control).append(warning);
    }
    const ids = selected();
    for (const other of document.querySelectorAll('.recipe-compare')) {
      const runIds = JSON.parse(other.dataset.runIds), count = runIds.filter(id => ids.includes(id)).length;
      const toggle = other.querySelector('button');
      toggle.textContent = count ? `Compare (${count})` : 'Compare';
      if (runIds.length === 1) toggle.setAttribute('aria-pressed', String(count === 1));
      for (const checkbox of other.querySelectorAll('input[type="checkbox"]')) checkbox.checked = ids.includes(checkbox.dataset.runId);
    }
  }
  if (runs.length === 1) {
    button.setAttribute('aria-pressed', String(selected().includes(runs[0].id)));
    button.addEventListener('click', () => {
      toggle(runs[0].id, !selected().includes(runs[0].id));
      button.setAttribute('aria-pressed', String(selected().includes(runs[0].id)));
    });
  } else {
    const popup = node('div', null, 'compare-picker');
    popup.popover = 'auto';
    button.popoverTargetElement = popup;
    const picker = node('fieldset');
    picker.append(node('legend', 'Choose benchmark runs'));
    for (const run of runs) {
      const row = node('div', null, 'compare-picker__run');
      const label = node('label');
      const checkbox = node('input'); checkbox.type = 'checkbox'; checkbox.checked = selected().includes(run.id);
      checkbox.dataset.runId = run.id;
      const platform = run.tested.platform;
      const graphEligibility = Comparison.evaluateSweepSelection([run]);
      const workload = run.workload.key || (run.workload.recorded_profile ? `${run.workload.recorded_profile} (unverified manual profile)` : 'Key not recorded');
      const description = node('span', workload);
      description.append(node('small', `${run.workload.harness} · ${platform ? `${platform.stack} ${platform.version}` : 'Platform not recorded'}${graphEligibility.eligible ? '' : ` · ${graphEligibility.reasons.join(', ')}`}`));
      label.append(checkbox, description);
      checkbox.addEventListener('change', () => toggle(run.id, checkbox.checked));
      row.append(label, runIdTag(run.id));
      picker.append(row);
    }
    popup.append(picker);
    control.append(popup);
  }
  return control;
}
function renderModelPicker() {
  const result = node('div', null, 'model-picker');
  const models = node('fieldset', null, 'model-options');
  models.id = 'model-options';
  const toggle = node('button', null, 'model-toggle');
  toggle.type = 'button';
  toggle.dataset.focusKey = 'model-toggle';
  toggle.setAttribute('aria-controls', models.id);
  function expand(open) {
    modelsExpanded = open;
    toggle.textContent = open ? 'Models' : 'Change model';
    toggle.setAttribute('aria-expanded', String(modelsExpanded));
    models.hidden = !open;
  }
  expand(modelsExpanded);
  toggle.addEventListener('click', () => expand(!modelsExpanded));
  models.setAttribute('role', 'radiogroup');
  models.setAttribute('aria-label', 'Models');
  for (const model of CATALOG.models) {
    const selected = model.id === state.modelId;
    const label = node('label', null, `model-option${selected ? ' model-option--selected' : ''}`);
    const radio = node('input');
    radio.type = 'radio'; radio.name = 'catalog-model'; radio.value = model.id;
    radio.checked = selected;
    radio.setAttribute('aria-label', model.name || model.id);
    radio.dataset.focusKey = `model:${model.id}`;
    // Arrow keys browse the radios without dismissing the picker.
    radio.addEventListener('change', () => {
      chooseModel(radio.value);
      updateUrl();
      render();
    });
    function confirm() {
      expand(false);
      toggle.focus();
    }
    radio.addEventListener('click', event => {
      if (event.detail) confirm();
    });
    radio.addEventListener('keydown', event => {
      if (event.key === 'Enter' || event.key === ' ' || event.key === 'Escape') {
        event.preventDefault();
        confirm();
      }
    });
    label.append(radio, node('span', model.name || model.id, 'model-option__name'), node('span', model.id, 'model-option__id'));
    models.append(label);
  }
  result.append(toggle, models);
  return result;
}
function renderSelectors() {
  const result = node('div', null, 'selectors');
  const filterHeading = node('h2', 'Filter recipes', 'configuration-filters__heading');
  const filterHelp = node('p', 'Choose a workload, then hardware and deployment scope. Workload names describe source benchmark profiles, not maximum runtime guarantees.');
  filterHeading.id = 'recipe-filters-heading';
  filterHelp.id = 'recipe-filters-help';
  const filterSection = node('section', null, 'configuration-filter-section');
  filterSection.setAttribute('aria-labelledby', filterHeading.id);
  filterSection.setAttribute('aria-describedby', filterHelp.id);
  filterSection.append(filterHeading, filterHelp);
  const entries = modelEntries();
  const filters = node('div', null, 'configuration-filters');
  filters.append(
    filterOptions('workload', 'Workload', [['', 'All'], ['8k1k', '8k/1k'], ['agentic', 'Agentic workload']]),
    filterOptions('gpu_model', 'GPU model', [['', 'All'], ...['B300', 'B200', 'GB200', 'H200', 'H100', 'MI355X'].map(value => [value, value])]),
    filterOptions('scope', 'Scope', [['', 'All'], ['single-node', 'Single-node'], ['multi-node', 'Multi-node']]),
    filterOptions('platform', 'Platform', [['', 'All'], ['vllm', 'vLLM'], ['rhoai/rhaii', 'RHOAI / RHAII'], ['llm-d', 'llm-d']]));
  const family = state.filters.platform || '';
  const familyEntries = family ? entries.filter(entry => dimension(entry, 'platform') === family) : entries;
  const versions = [...new Set(familyEntries.map(entry => entry.platform.version))].sort(compareVersions);
  if (versions.length === 1) {
    const version = node('div', null, 'version-metadata');
    version.append(node('strong', 'Version'), node('span', versions[0]));
    filters.append(version);
  } else if (versions.length) {
    filters.append(filterOptions('version', 'Version', versions.map(value => [value, value])));
  }
  filterSection.append(filters);
  if (family && !versions.length) filterSection.append(node('p', 'No versions are available for this platform family and model.', 'platform-unavailable'));
  const labels = [...new Set(entries.flatMap(entry => entry.custom_labels || []))].sort();
  if (labels.length) filterSection.append(filterOptions('custom_label', 'Contributor labels', [['', 'All'], ...labels.map(value => [value, value])]));
  result.append(filterSection);
  const matches = matchingEntries();
  if (matches.length) {
    const recipes = node('fieldset', null, 'recipe-options');
    recipes.setAttribute('role', 'radiogroup'); recipes.setAttribute('aria-label', 'Recipes');
    recipes.append(node('legend', 'Recipes'));
    for (const entry of matches) {
      const selected = entry.id === state.entryId;
      const label = node('label', null, `recipe-option${selected ? ' recipe-option--selected' : ''}`);
      const radio = node('input');
      radio.type = 'radio'; radio.name = 'catalog-recipe'; radio.value = entry.id; radio.checked = selected;
      radio.dataset.focusKey = `recipe:${entry.id}`;
      const parallelism = recipeParallelism(entry);
      const routing = entry.serving.router?.strategy === 'disaggregated' ? 'Disaggregated' : '';
      radio.setAttribute('aria-label', [recipeLabel(entry), parallelism, routing].filter(Boolean).join(' — '));
      radio.addEventListener('change', () => { state.entryId = radio.value; updateUrl(); render(); });
      const badges = node('span', null, 'recipe-option__badges');
      const scope = node('span', { 'single-node': 'Single-node', 'multi-node': 'Multi-node' }[entry.scope] || entry.scope, 'status-badge status-badge--scope');
      badges.append(scope);
      if (routing) badges.append(node('span', routing, 'status-badge status-badge--neutral'));
      if (!entry.blocked && entry.platform.stack === 'rhoai' &&
          entries.some(other => other.recipe_id === entry.recipe_id && other.platform.stack === 'vllm')) {
        badges.append(node('span', 'Recommended', 'status-badge status-badge--neutral'));
      }
      for (const label of displayedMaturityLabels(entry)) badges.append(maturityBadge(label));
      if (entry.blocked) badges.append(node('span', 'Blocked', 'status-badge status-badge--pending'));
      const allocation = `${entry.gpu_allocation.declared_gpus_per_replica ?? '?'}x${entry.hardware.data.accelerators.model} / replica`;
      label.append(radio, node('span', workloadLabel(entry.workload_profile), 'recipe-option__name'),
        node('span', [allocation, parallelism].filter(Boolean).join(' · '), 'recipe-option__allocation'),
        node('span', recipePlatform(entry), 'recipe-option__platform'), badges);
      if (entry.custom_labels?.length) label.append(renderContributorLabels(entry));
      const card = node('div', null, 'recipe-card');
      card.append(label);
      const target = rhoaiBenchmarkTarget(entry, null);
      if (isStandaloneAlternative(entry)) {
        label.append(node('span', 'Standalone manifest · No direct benchmarks'));
      }
      if (target) card.append(rhoaiBenchmarkLink(target));
      if (entry.evidence.length) card.append(renderCompareToggle(entry));
      recipes.append(card);
    }
    result.append(recipes);
  }
  return result;
}
function scrollablePaneBody(label) {
  const body = node('div', null, 'configuration-pane__body');
  body.tabIndex = 0;
  body.setAttribute('role', 'region');
  body.setAttribute('aria-label', label);
  return body;
}
function renderConfigure(entry) {
  const panel = node('div', null, 'configuration-layout');
  const manifests = node('section', null, 'configuration-pane configuration-manifests');
  manifests.setAttribute('aria-label', 'Deployment manifests');
  manifests.append(node('h2', 'Manifests'));
  const manifestBody = scrollablePaneBody('Manifest files and download controls');
  manifestBody.classList.add('configuration-manifests__body');
  for (const artifact of entry.artifacts) {
    const manifest = node('div', null, 'configuration-manifest');
    manifest.append(node('h3', artifact.kinds.join(', ')), sourceLink(artifact.source, 'Artifact source'), drawer(artifact.name, artifact.body));
    manifestBody.append(manifest);
  }
  manifests.append(manifestBody);
  const details = node('section', null, 'configuration-pane configuration-details');
  details.setAttribute('aria-label', 'Configuration details');
  details.append(node('h2', 'Configuration details'));
  const detailsBody = scrollablePaneBody('Configuration details content');
  details.append(detailsBody);
  if (entry.custom_labels?.length) detailsBody.append(renderContributorLabels(entry));
  const inventory = entry.hardware.data.accelerators.count_per_node;
  const summary = table(['Property', 'Value'], [
    ['Checkpoint', entry.serving.model], ['Precision (declared)', entry.quantization || 'Not specified'],
    ['Hardware', `${inventory} ${entry.hardware.data.accelerators.model} GPUs per node`],
    ['Platform', platformKey(entry)],
    ['Deployment scope', { 'single-node': 'Single node', 'multi-node': 'Multiple nodes' }[entry.scope] || entry.scope],
    ['Deployment type', isDisaggregated(entry) ? 'Separate prefill and decode' : 'Combined prefill and decode'],
    ...parallelismRows(entry.gpu_allocation.parallelism),
    ['Benchmark workload target', workloadLabel(entry.workload_profile)]
  ]);
  summary.classList.add('configuration-summary');
  detailsBody.append(summary);
  if (isDisaggregated(entry)) detailsBody.append(node('p', 'These parallelism settings describe the recipe’s serving configuration, not the total GPU count across prefill and decode. The manifest defines each role.'));
  for (const [role, args] of Object.entries(entry.roles)) {
    if (args.length) { detailsBody.append(node('h3', `${role} arguments`)); detailsBody.append(table(['Flag', 'Value', 'Why'], args.map(arg => [arg.flag, arg.value ?? null, arg.why]))); }
  }
  detailsBody.append(renderRecipeTechnical(entry));
  panel.append(manifests, details);
  return panel;
}
// ---- Benchmark charts ----

const CHART_COLORS = { primary: '#3987e5', secondary: '#d95926', tertiary: '#199e70' };
const CHART_INSTANCES = [];

function destroyCharts() {
  while (CHART_INSTANCES.length) CHART_INSTANCES.pop().destroy();
}

const PERCENTILE_COLORS = {
  p50: '#3987e5', p90: '#8b5cf6', p95: '#d95926', p99: '#dc2626',
};
const PERCENTILE_DASHES = {
  p50: [], p90: [6, 3], p95: [4, 4], p99: [2, 3],
};

function sweepChart(container, yLabel, xValues, datasets) {
  const canvas = document.createElement('canvas');
  container.append(canvas);
  const chart = new Chart(canvas, {
    type: 'line',
    data: {
      labels: xValues.map(String),
      datasets: datasets.map((ds, i) => ({
        label: ds.label,
        data: ds.data,
        borderColor: ds.color || [CHART_COLORS.primary, CHART_COLORS.secondary, CHART_COLORS.tertiary][i % 3],
        backgroundColor: (ds.color || [CHART_COLORS.primary, CHART_COLORS.secondary, CHART_COLORS.tertiary][i % 3]) + '18',
        borderDash: ds.dash || [],
        borderWidth: 2,
        pointRadius: 4,
        pointHoverRadius: 6,
        tension: 0.25,
        fill: datasets.length === 1 && !ds.hidden,
        hidden: ds.hidden || false,
      })),
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      color: '#4d4d4d',
      font: { family: '"Red Hat Text", sans-serif', weight: 500 },
      plugins: {
        legend: { display: datasets.length > 1, position: 'bottom', labels: { boxWidth: 12, padding: 10, usePointStyle: true, pointStyle: 'circle', font: { size: 11 } } },
        tooltip: { callbacks: { label: ctx => `${ctx.dataset.label}: ${ctx.raw}${unitSuffix(yLabel)}` } },
      },
      scales: {
        x: { title: { display: true, text: 'Concurrency', font: { size: 11 } }, grid: { display: false } },
        y: { title: { display: true, text: yLabel, font: { size: 11 } }, beginAtZero: true, grid: { color: 'rgba(0,0,0,0.06)' } },
      },
    },
  });
  CHART_INSTANCES.push(chart);
}

function unitSuffix(label) {
  if (label.includes('ms')) return ' ms';
  if (label.includes('tok/s')) return ' tok/s';
  if (label.includes('%')) return '%';
  return '';
}

function latencyDatasets(sweep, prefix, defaultOn) {
  const pctls = [
    { key: `${prefix}_p50`, label: 'p50', pctl: 'p50' },
    { key: `${prefix}_p90`, label: 'p90', pctl: 'p90' },
    { key: `${prefix}_p95`, label: 'p95', pctl: 'p95' },
    { key: `${prefix}_p99`, label: 'p99', pctl: 'p99' },
  ];
  return pctls
    .filter(p => sweep.some(pt => pt[p.key] != null))
    .map(p => ({
      label: p.label,
      data: sweep.map(pt => pt[p.key] ?? null),
      color: PERCENTILE_COLORS[p.pctl],
      dash: PERCENTILE_DASHES[p.pctl],
      hidden: !defaultOn.includes(p.pctl),
    }));
}

function statCard(value, label, sub) {
  const card = node('div', null, 'stat-card');
  card.append(node('div', value, 'stat-card__value'), node('div', label, 'stat-card__label'));
  if (sub) card.append(node('div', sub, 'stat-card__sub'));
  return card;
}

function renderSweepCharts(sweep, completeness) {
  const fragment = document.createDocumentFragment();
  const concurrencies = sweep.map(p => p.concurrency);

  // Summary stats from highest concurrency
  const peak = sweep[sweep.length - 1];
  const statsRow = node('div', null, 'stat-row');
  if (peak.output_tok_s != null) statsRow.append(statCard(`${Math.round(peak.output_tok_s)}`, 'Output tok/s', `at C=${peak.concurrency}`));
  if (peak.ttft_ms_p50 != null) statsRow.append(statCard(`${Math.round(peak.ttft_ms_p50)}ms`, 'TTFT p50', `at C=${peak.concurrency}`));
  if (peak.ttft_ms_p95 != null) statsRow.append(statCard(`${Math.round(peak.ttft_ms_p95)}ms`, 'TTFT p95', `at C=${peak.concurrency}`));
  if (peak.itl_ms_p50 != null) statsRow.append(statCard(`${Math.round(peak.itl_ms_p50 * 10) / 10}ms`, 'ITL p50', `at C=${peak.concurrency}`));
  if (peak.itl_ms_p95 != null) statsRow.append(statCard(`${Math.round(peak.itl_ms_p95 * 10) / 10}ms`, 'ITL p95', `at C=${peak.concurrency}`));
  if (peak.context_overflow_rate != null) statsRow.append(statCard(`${(peak.context_overflow_rate * 100).toFixed(1)}%`, 'Context overflow', `at C=${peak.concurrency}`));
  if (peak.ttft_ms_avg != null) statsRow.append(statCard(`${Math.round(peak.ttft_ms_avg)}ms`, 'TTFT avg', `at C=${peak.concurrency}`));
  if (peak.itl_ms_avg != null) statsRow.append(statCard(`${Math.round(peak.itl_ms_avg * 10) / 10}ms`, 'ITL avg', `at C=${peak.concurrency}`));
  if (statsRow.children.length) fragment.append(statsRow);
  if (sweep.length <= 2 || completeness === 'smoke') return fragment;
  if (typeof Chart === 'undefined') {
    fragment.append(node('p', 'Charts unavailable. Summary statistics and run evidence remain available.', 'banner'));
    return fragment;
  }

  // Charts grid
  const grid = node('div', null, 'chart-grid');
  const defaultOn = ['p50', 'p95'];

  // TTFT chart — percentile series, p50 and p95 on by default
  const ttftSets = latencyDatasets(sweep, 'ttft_ms', defaultOn);
  if (ttftSets.length) {
    const card = node('div', null, 'chart-card');
    card.append(node('h3', 'Time to First Token (TTFT)'));
    const container = node('div', null, 'chart-container');
    sweepChart(container, 'TTFT (ms)', sweep.map(p => p.concurrency), ttftSets);
    card.append(container); grid.append(card);
  }

  // ITL chart — percentile series, p50 and p95 on by default
  const itlSets = latencyDatasets(sweep, 'itl_ms', defaultOn);
  if (itlSets.length) {
    const card = node('div', null, 'chart-card');
    card.append(node('h3', 'Inter-Token Latency (ITL)'));
    const container = node('div', null, 'chart-container');
    sweepChart(container, 'ITL (ms)', sweep.map(p => p.concurrency), itlSets);
    card.append(container); grid.append(card);
  }

  // Throughput chart — average, single series
  const tputData = sweep.filter(p => p.output_tok_s != null);
  if (tputData.length > 1) {
    const card = node('div', null, 'chart-card');
    card.append(node('h3', 'Output Throughput'));
    const container = node('div', null, 'chart-container');
    sweepChart(container, 'Output tok/s', tputData.map(p => p.concurrency), [{ label: 'avg tok/s', data: tputData.map(p => p.output_tok_s) }]);
    card.append(container); grid.append(card);
  }

  // Context overflow / failed request rate (AIPerf)
  const rateData = sweep.filter(p => p.context_overflow_rate != null || p.failed_request_rate != null);
  if (rateData.length > 1) {
    const card = node('div', null, 'chart-card');
    card.append(node('h3', 'Error Rates'));
    const container = node('div', null, 'chart-container');
    const datasets = [];
    if (rateData.some(p => p.context_overflow_rate != null)) datasets.push({ label: 'Context overflow (%)', data: rateData.map(p => p.context_overflow_rate != null ? +(p.context_overflow_rate * 100).toFixed(2) : null) });
    if (rateData.some(p => p.failed_request_rate != null)) datasets.push({ label: 'Failed requests (%)', data: rateData.map(p => p.failed_request_rate != null ? +(p.failed_request_rate * 100).toFixed(2) : null) });
    sweepChart(container, 'Rate (%)', rateData.map(p => p.concurrency), datasets);
    card.append(container); grid.append(card);
  }

  if (grid.children.length) fragment.append(grid);
  return fragment;
}

const HARNESS_META = {
  'guidellm': { name: 'GuideLLM', description: 'See each run for workload and completeness' },
  'aiperf': { name: 'AIPerf', description: 'See each run for workload and completeness' },
};

function harnessKey(item) {
  const raw = item.run.harness || item.result.harness || '';
  if (/guidellm/i.test(raw)) return 'guidellm';
  if (/aiperf/i.test(raw)) return 'aiperf';
  return raw || 'unknown';
}

function harnessHeader(key, raw) {
  const meta = HARNESS_META[key];
  const section = node('div', null, 'harness-section');
  const header = node('div', null, 'harness-header');
  const title = node('h2', meta ? meta.name : raw || 'Benchmark');
  header.append(title);
  if (meta) header.append(node('span', meta.description, 'harness-description'));
  else if (raw) {
    const code = node('code', raw);
    const label = node('span', null, 'harness-description');
    label.append(code);
    header.append(label);
  }
  section.append(header);
  return section;
}

function testedPlatform(run) {
  const primary = run.platform, legacy = run.environment?.platform;
  const complete = platform => platform?.stack && platform?.version;
  if (primary && legacy && (!complete(primary) || !complete(legacy) || primary.stack !== legacy.stack || primary.version !== legacy.version)) return null;
  const platform = primary || legacy;
  return complete(platform) ? `${platform.stack} ${platform.version}` : null;
}
function renderAttribution(item, entry) {
  return renderRunAttribution(item, entry, {node, sourceLink, testedPlatform});
}
function testedImage(run) {
  if (run.environment?.image_visibility === 'private') return 'Withheld (private pre-release image)';
  return run.environment?.image || run.environment?.image_reference;
}
function renderManualEvidence(item, entry) {
  const fragment = document.createDocumentFragment();
  let qualification = 'Manually collected AIPerf — contributor-controlled evidence, not independent validation. Full-sweep describes declared concurrency coverage only.';
  if (!item.attribution) qualification += ' Historical evidence; equivalence to the selected serving configuration has not been established.';
  fragment.append(node('p', qualification, 'evidence-qualification'));
  if (item.run.environment?.qualification) fragment.append(node('p', item.run.environment.qualification, 'evidence-qualification'));
  const datasets = item.run.workload?.input_config?.datasets || [];
  const caps = datasets.map((dataset, index) => [
    `Context cap — ${dataset.name || dataset.dataset || `dataset ${index + 1}`}`,
    dataset.max_context_length == null ? 'Not recorded (not assumed unlimited)' : `${dataset.max_context_length.toLocaleString('en-US')} tokens`
  ]);
  fragment.append(table(['Recorded manual run', 'Value'], [
    ['Workload profile', item.run.workload?.profile],
    ['Tested platform', testedPlatform(item.run)],
    ['Tested engine', item.run.environment?.vllm_version],
    ['Tested image', testedImage(item.run)],
    ...(caps.length ? caps : [['Context cap', 'Not recorded (not assumed unlimited)']])
  ]));
  return fragment;
}
function renderEvidenceDetail(item, entry) {
  const detail = document.createDocumentFragment();
  const environment = item.run.environment || {};
  const details = node('details', null, 'evidence-detail');
  details.append(node('summary', `Run: ${item.run.run_id}`));
  details.append(sourceLink(item.source, 'Run source'), node('span', ' '), sourceLink(item.result_source, 'Result source'));
  const forge = item.run.forge;
  if (forge) {
    const link = (url, label) => {
      const anchor = sourceLink({ url }, label);
      if (anchor.tagName !== 'A') return;
      anchor.target = '_blank';
      details.append(node('span', ' · '), anchor);
    };
    link(forge.mlflow_run_url, 'View run in MLflow');
    link(`${forge.mlflow_tracking_uri}/#/experiments/${encodeURIComponent(forge.mlflow_experiment_id)}/runs/${encodeURIComponent(forge.mlflow_parent_run_id)}?workspace=${encodeURIComponent(forge.mlflow_workspace)}`, 'View Forge execution');
    if (forge.prow_job_url) link(forge.prow_job_url, 'Prow job');
    details.append(table(['Forge provenance', 'Value'], [
      ['Tested revision', forge.tested_revision], ['Completeness', forge.completeness],
      ['Model revision', environment.model_revision], ['Image digest', environment.image_digest],
      ['Cluster alias', [...new Set((item.run.workload?.tests || []).map(test => test.cluster).filter(Boolean))].join(', ') || null],
      ['Prow job', forge.prow_job_id], ['PR', forge.pr_number]
    ]));
  }
  details.append(table(['Original run attribution', 'Value'], [
    ['Platform', testedPlatform(item.run)],
    ['Engine', environment.vllm_version], ['Image', testedImage(item.run)],
    ['Hardware profile', item.run.hardware_profile], ['Profile revision when tested', item.run.hardware_profile_revision],
    ['Scope', item.run.deployment_scope]
  ]));
  if (item.attribution?.configuration.state !== 'proven') details.append(node('p', item.attribution?.configuration.reason || 'Historical evidence for this recipe; equivalence to the selected serving configuration has not been established.'));
  details.append(table(['Metric', 'Value / explicit units and statistics'], Object.entries(item.result.metrics)));
  if (item.run.command) details.append(drawer('benchmark-command.sh', item.run.command));
  details.append(drawer('run.yaml', item.run_body), drawer('result.json', item.result_body));
  detail.append(details);
  return detail;
}

function testedOn(item) {
  return item.attribution ? item.attribution.tested_platform : item.run.platform;
}
function benchmarkEvidence(entry, workload) {
  const matching = entry.evidence.filter(item => !workload || recordedWorkloads(item).includes(workload));
  const direct = matching.filter(item => samePlatform(testedOn(item), entry.platform));
  if (direct.length) return direct;
  if (entry.platform.stack === 'rhoai') {
    const upstream = matching.filter(item => testedOn(item)?.stack === 'vllm');
    if (upstream.length) return upstream;
  }
  // Historical versions remain inspectable, but never confer filtered coverage.
  return workload ? [] : matching.filter(item => testedOn(item)?.stack === entry.platform.stack);
}
function rhoaiBenchmarkTarget(entry, workload) {
  const engineVersion = entry.engine?.version;
  if (entry.blocked || entry.platform.stack !== 'vllm' || !engineVersion ||
      benchmarkEvidence(entry, workload).length) return null;
  for (const item of entry.evidence) {
    if (testedOn(item)?.stack !== 'rhoai' || !item.attribution?.origin_entry_id ||
        (workload && !recordedWorkloads(item).includes(workload))) continue;
    const target = CATALOG?.entries.find(other => other.id === item.attribution.origin_entry_id &&
      !other.blocked && other.model_id === entry.model_id && other.recipe_id === entry.recipe_id &&
      samePlatform(testedOn(item), other.platform) && other.engine?.version === engineVersion);
    if (target) return target;
  }
  return null;
}
function rhoaiBenchmarkLink(target) {
  const link = node('a', `View RHOAI ${target.platform.version} benchmarks →`, 'rhoai-benchmark-link');
  link.href = `?${new URLSearchParams({model: target.model_id, entry: target.id, tab: 'benchmark'})}`;
  return link;
}
function renderBenchmark(entry) {
  destroyCharts();
  const panel = node('div');
  if (!entry.evidence.length) { panel.append(node('div', 'No committed benchmark evidence for this recipe', 'banner')); return panel; }
  const evidence = benchmarkEvidence(entry, state.filters.workload);
  const target = rhoaiBenchmarkTarget(entry, state.filters.workload);
  if (target) {
    const notice = node('div', null, 'banner');
    notice.append(node('strong', 'No standalone vLLM benchmarks for this selection'),
      node('p', 'This manifest is an alternative deployment option. Measurements for this selection are available on Red Hat OpenShift AI.'),
      rhoaiBenchmarkLink(target));
    panel.append(notice);
    return panel;
  }
  if (!evidence.length) { panel.append(node('div', 'No benchmark evidence identified for this workload and platform', 'banner')); return panel; }
  if (entry.platform.stack === 'rhoai' && testedOn(evidence[0])?.stack === 'vllm') {
    panel.append(node('div', 'Upstream reference only. These measurements were collected on standalone vLLM. No direct RHOAI results are available for this selection.', 'banner companion-notice'));
  } else if (!samePlatform(testedOn(evidence[0]), entry.platform)) {
    panel.append(node('div', 'Historical measurements from a different platform version. No direct results are available for this version.', 'banner companion-notice'));
  }

  // Group evidence by harness
  const groups = new Map();
  for (const item of evidence) {
    const key = harnessKey(item);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(item);
  }

  for (const [key, items] of groups) {
    const raw = items[0].run.harness || items[0].result.harness || '';
    const section = harnessHeader(key, raw);

    // Distinct runs/workloads are not points on one performance curve.
    for (const item of items) {
      const runSection = node('section', null, 'benchmark-run');
      runSection.append(renderAttribution(item, entry));
      if (item.run.evidence_source === 'local-aiperf') runSection.append(renderManualEvidence(item, entry));
      if (item.run.environment?.image_visibility === 'private') {
        runSection.append(node('p', 'Results collected using a private pre-release image. Image identity is withheld.', 'evidence-qualification'));
      }
      const sweep = item.result.sweep;
      if (Array.isArray(sweep) && sweep.length > 0) {
        const completeness = item.run.forge?.completeness || item.result.completeness;
        runSection.append(node('h3', `${item.run.run_id}${completeness ? ` · ${completeness}` : ''}`));
        runSection.append(renderSweepCharts([...sweep].sort((a, b) => a.concurrency - b.concurrency), completeness));
      }
      runSection.append(renderEvidenceDetail(item, entry));
      section.append(runSection);
    }

    panel.append(section);
  }
  return panel;
}
function renderNotes(entry, quickstart = false) {
  const panel = node('div');
  if (quickstart && !entry.notes?.quickstart?.length) {
    panel.append(node('p', 'No deployment walkthrough has been supplied for this recipe.'),
      node('p', 'Open Configuration to review and download the manifests. Cluster setup and verification instructions still need to be documented.'));
    return panel;
  }
  if (!entry.notes) return node('p', 'No optional notes supplied.');
  panel.append(sourceLink(entry.notes_source, 'Notes source'));
  if (quickstart) {
    panel.append(node('p', 'Follow the steps in order. Commands are for you to review and run; this page does not execute them.'));
    for (const step of entry.notes.quickstart || []) {
      const section = node('section', null, 'quickstart-step');
      section.append(node('h2', step.step));
      if (step.detail) section.append(node('p', step.detail));
      if (step.commands) section.append(drawer('Commands', step.commands, false));
      if (step.expected) section.append(node('p', `Expected result: ${step.expected}`, 'quickstart-expected'));
      panel.append(section);
    }
  } else {
    panel.append(node('p', 'Contributor notes are source prose, not measured benchmark evidence; final deployment artifacts remain authoritative.'));
    panel.append(drawer('recipe-notes.json', JSON.stringify(entry.notes, null, 2)));
  }
  return panel;
}
function renderTabs(entry) {
  const tabs = [['start', 'Quick start'], ['config', 'Configuration'], ['bench', 'Benchmark']];
  if (entry.notes) tabs.push(['notes', 'Notes']);
  if (!tabs.some(([id]) => id === state.tab)) state.tab = 'config';
  const result = node('div', null, 'tabs');
  result.setAttribute('role', 'group');
  result.setAttribute('aria-label', 'Recipe details');
  for (const [id, label] of tabs) {
    const selected = state.tab === id;
    const button = node('button', label, `tab${selected ? ' tab--active' : ''}`);
    button.type = 'button';
    button.id = `recipe-view-${id}`;
    button.setAttribute('aria-controls', 'recipe-view');
    button.setAttribute('aria-pressed', String(selected));
    button.dataset.focusKey = `tab:${id}`;
    button.addEventListener('click', () => { state.tab = id; updateUrl(); render(); });
    result.append(button);
  }
  return result;
}
function render() {
  const focusKey = app.contains(document.activeElement) ? document.activeElement.dataset.focusKey : null;
  function restoreFocus() {
    if (!focusKey) return;
    const controls = [...app.querySelectorAll('[data-focus-key]')].filter(control => !control.matches(':disabled'));
    // A removed tab returns to Configure; a removed or disabled control returns to the selected recipe
    // or the selected model radio. Do not steal focus on initial load or from outside the app.
    const target = controls.find(control => control.dataset.focusKey === focusKey)
      || (focusKey.startsWith('tab:') && controls.find(control => control.dataset.focusKey === 'tab:config'))
      || controls.find(control => control.dataset.focusKey === `recipe:${state.entryId}`)
      || controls.find(control => control.dataset.focusKey === (modelsExpanded ? `model:${state.modelId}` : 'model-toggle'));
    if (target) target.focus({ preventScroll: true });
    else { app.tabIndex = -1; app.focus({ preventScroll: true }); }
  }
  app.replaceChildren();
  ComparisonSelection.read();
  if (ComparisonSelection.readFailed()) {
    const warning = node('p', 'Saved comparison selections could not be read. Selection is retained only on this page.', 'banner');
    warning.setAttribute('role', 'status'); app.append(warning);
  }
  if (!CATALOG.models.length) {
    app.append(node('h1', 'Model catalog', 'catalog-state-heading'), node('p', 'No models are available.', 'banner'));
    restoreFocus();
    return;
  }
  const model = currentModel(), entry = currentView();
  const layout = document.createDocumentFragment();
  navModel.value = model.id;
  const overview = node('div', null, 'model-overview');
  overview.append(renderModelPicker(), renderModelCard(model, entry));
  layout.append(overview, renderSelectors());
  if (!entry) layout.append(node('p', 'No recipes match this model and selection.', 'banner'));
  else if (entry.blocked) {
    const blocked = node('div', entry.reason || 'This platform entry is blocked.', 'banner--pending');
    if (entry.custom_labels?.length) blocked.append(renderContributorLabels(entry), sourceLink(entry.source, 'Recipe source'));
    layout.append(blocked);
  }
  else {
    layout.append(renderTabs(entry));
    const panel = node('section', null, state.tab === 'config' ? 'panel' : 'panel panel--surface');
    panel.id = 'recipe-view';
    panel.setAttribute('aria-labelledby', `recipe-view-${state.tab}`);
    panel.append(state.tab === 'bench' ? renderBenchmark(entry) : state.tab === 'notes' ? renderNotes(entry) : state.tab === 'start' ? renderNotes(entry, true) : renderConfigure(entry));
    layout.append(panel);
  }
  layout.append(node('p', `Build: ${CATALOG.build.source_sha || 'local'}${CATALOG.build.dirty ? ' — uncommitted local preview' : ''}`, 'catalog-build'));
  app.append(layout);
  restoreFocus();
}
async function boot() {
  const loading = node('p', 'Loading model catalog…', 'banner');
  loading.setAttribute('role', 'status');
  app.append(loading);
  try {
    const response = await fetch('./catalog.json');
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    CATALOG = await response.json();
    if (CATALOG.schema_version !== 2 || !Array.isArray(CATALOG.models) || !Array.isArray(CATALOG.entries)) throw new Error('Unsupported catalog contract');
    chooseLocation(); mountModelSwitcher(); render(); mountSearch();
    window.addEventListener('popstate', () => { chooseLocation(); render(); });
  } catch (error) {
    const failure = node('p', `Failed to load catalog: ${error.message}. Preview the generated site over HTTP, not file://.`, 'banner');
    failure.setAttribute('role', 'alert');
    app.replaceChildren(node('h1', 'Model catalog', 'catalog-state-heading'), failure);
  }
}
document.addEventListener('DOMContentLoaded', boot);
