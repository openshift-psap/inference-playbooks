/* Standalone comparison surface. Selection rules belong to comparison.js. */
(() => {
  'use strict';
  const app = document.getElementById('comparison-app'), status = document.getElementById('comparison-status');
  let catalog, runs, selection = ComparisonSelection.read(), filter = '';
  let facets = {};
  const harnessMetrics = new Map(), openSections = new Map();
  let inventoryPage = 1, pageSize = 10;
  const harnessNames = {guidellm: 'GuideLLM', aiperf: 'AIPerf'};
  function collapsible(id, title) {
    const section = node('details', null, 'comparison-section');
    section.dataset.section = id;
    section.open = openSections.get(id) ?? (id !== 'inventory');
    const summary = node('summary', title); summary.dataset.focusKey = `section:${id}`;
    section.append(summary);
    return section;
  }
  let activeMetric = null;
  const node = (tag, text, className) => {
    const element = document.createElement(tag);
    if (text != null) element.textContent = String(text);
    if (className) element.className = className;
    return element;
  };
  function button(text, action) {
    const element = node('button', text); element.type = 'button';
    element.dataset.focusKey = text;
    element.addEventListener('click', action); return element;
  }
  function sourceLink(source, label) {
    if (!source?.url || !/^https?:\/\//i.test(source.url)) return node('span', `${label}: ${source?.path || 'Not recorded'} (local preview; no published link)`);
    const link = node('a', label); link.href = source.url; link.rel = 'noopener noreferrer'; return link;
  }
  function save() {
    if (!ComparisonSelection.write(selection)) status.textContent = 'Browser storage is unavailable; selection is retained only on this page.';
  }
  function setRun(id, checked) {
    selection.run_ids = checked ? [...new Set([...selection.run_ids, id])] : selection.run_ids.filter(value => value !== id);
    selection.disabled_run_ids = selection.disabled_run_ids.filter(value => value !== id);
    save(); render();
  }
  const platformLabel = run => run.tested.platform ? `${run.tested.platform.stack} ${run.tested.platform.version}` : 'Not recorded';
  const workloadLabel = run => run.workload.key || (run.workload.recorded_profile
    ? `${run.workload.recorded_profile} (recorded manual profile; equivalence unverified)` : 'Key not recorded');
  const runLabel = run => `${run.model_id} / ${run.recipe_id} · ${workloadLabel(run)} · ${run.workload.harness || 'Harness not recorded'} · Measured on ${platformLabel(run)} · ${run.completeness || 'Coverage not recorded'}`;
  function details(title, text) {
    const element = node('details'); element.append(node('summary', title), node('pre', text)); return element;
  }
  function inspect(run) {
    const element = node('details', null, 'comparison-inspector');
    element.append(node('summary', `Inspect ${run.id}`));
    const entry = catalog.entries.find(entry => entry.id === run.evidence_ref.entry_id);
    const evidence = entry?.evidence.find(item => item.run.run_id === run.id);
    if (!evidence) { element.append(node('p', 'Evidence reference unavailable.')); return element; }
    element.append(renderRunAttribution(evidence, null, {node, sourceLink, testedPlatform: () => run.tested.platform ? platformLabel(run) : null}));
    element.append(node('p', `Coverage: ${run.completeness || 'Not recorded'}; workload identity source: ${run.workload.identity_source || 'Not recorded'}.`));
    const allocation = run.tested.gpu_allocation;
    if (allocation?.kind === 'recipe-derived') {
      element.append(node('p', `${allocation.total_gpus} GPUs — ${allocation.qualification}`),
        node('p', allocation.derivation.formula));
      for (const source of [allocation.source, ...allocation.supporting_sources])
        element.append(sourceLink(source, 'Accepted recipe allocation source'),
          node('code', `${source.path}; ${source.checksum}`));
      for (const operand of allocation.derivation.operands)
        element.append(node('code', `${operand.pointer} = ${operand.value}`));
    }
    element.append(details('Recorded tested metadata', JSON.stringify(run.tested, null, 2)),
      details('Recorded workload / configuration', JSON.stringify(evidence.run.workload, null, 2)),
      details('run.yaml', evidence.run_body), details('result.json (including unknown metric fields)', evidence.result_body));
    const forge = evidence.run.forge;
    if (forge?.mlflow_run_url) element.append(sourceLink({url: forge.mlflow_run_url}, 'View run in MLflow'));
    if (forge?.prow_job_url) element.append(sourceLink({url: forge.prow_job_url}, 'Forge Prow job'));
    for (const artifact of run.sources.artifacts) {
      const line = node('p');
      line.append(sourceLink(artifact.source, artifact.type), node('span', ` · ${artifact.checksum || 'Checksum not recorded'}`));
      element.append(line);
    }
    const current = node('details'); current.append(node('summary', 'Current recipe configuration — not a tested snapshot'));
    for (const id of run.entry_ids) {
      const associated = catalog.entries.find(entry => entry.id === id);
      const link = node('a', `${associated.platform.stack} ${associated.platform.version}: browse current configuration`);
      link.href = `index.html?${new URLSearchParams({model: run.model_id, entry: id})}`;
      current.append(link, sourceLink(associated.source, 'Current recipe source'),
        details('Current serving configuration', JSON.stringify(associated.serving, null, 2)));
    }
    element.append(current);
    return element;
  }
  function renderGraphs(container, selected, harness) {
    if (!harnessMetrics.has(harness)) harnessMetrics.set(harness, ['output_tok_s', 'ttft_ms_p95', 'itl_ms_p95']);
    const metricIds = harnessMetrics.get(harness);
    container.append(node('h2', 'Measured concurrency sweeps'));
    container.append(node('p', 'Markers are measured points. Dashed lines connect observations from the same run as visual guides, not interpolated measurements. Unequal loads do not establish an equal-load winner. Select a marker to inspect its source.'));
    const legend = node('ul', null, 'comparison-legend');
    for (const run of selected) {
      const item = node('li'), swatch = node('span', '●');
      swatch.style.color = ComparisonGraphs.color(runs.indexOf(run));
      swatch.setAttribute('aria-hidden', 'true');
      item.append(swatch, node('span', ` Run ${runs.indexOf(run) + 1}: ${run.recipe_id} · Measured on ${platformLabel(run)} · ${run.completeness || 'Coverage not recorded'}${run.tested.image_qualification ? ` · ${run.tested.image_qualification}` : ''}${['local-aiperf', 'contributor-forge'].includes(run.evidence_source) ? ' · Contributor-controlled evidence' : ''}`));
      legend.append(item);
    }
    container.append(legend);
    const charts = node('div', null, 'comparison-charts');
    for (const [index, metricId] of metricIds.entries()) {
      const definition = Comparison.metricDefinition(metricId, catalog.comparison.metrics);
      const chart = node('section', null, 'comparison-chart');
      chart.dataset.metricId = metricId;
      const label = node('label', `Graph ${index + 1} metric`), selector = node('select');
      selector.id = `graph-metric-${harness}-${index}`; selector.dataset.focusKey = selector.id; label.htmlFor = selector.id;
      for (const metric of catalog.comparison.metrics) {
        const option = node('option', `${metric.label} · ${metric.statistic} (${metric.unit})`);
        option.value = metric.id; selector.append(option);
      }
      selector.value = metricId;
      selector.addEventListener('change', () => { metricIds[index] = selector.value; render(); });
      chart.append(label, selector);
      const {series} = Comparison.sweepSeries(selected, metricId);
      ComparisonGraphs.render(chart, series, definition, {
        indexOf: run => runs.indexOf(run),
        inspect: (run, point, metric) => {
          selection.active_point_id = point.id; activeMetric = metric.id; save(); render();
          document.getElementById('active-point')?.focus();
        }
      });
      for (const {run, points} of series) {
        const omitted = points.filter(point => point.reason);
        if (omitted.length) chart.append(node('p', `Run ${runs.indexOf(run) + 1}: not plotted at concurrency ${omitted.map(point => `${point.x} (${point.reason === 'not-recorded' ? 'Not recorded' : point.reason})`).join(', ')}.`, 'graph-omissions'));
      }
      charts.append(chart);
    }
    container.append(charts);
    for (const run of selected) {
      const point = run.points.find(point => point.id === selection.active_point_id);
      if (!point) continue;
      const panel = node('section'); panel.id = 'active-point'; panel.tabIndex = -1;
      panel.append(node('h3', `Active point: ${point.id}`));
      if (activeMetric) {
        const definition = Comparison.metricDefinition(activeMetric, catalog.comparison.metrics);
        const metric = Comparison.metricValue(point, activeMetric);
        panel.append(node('p', `${definition.label} · ${definition.statistic}: ${metric.value ?? 'Not recorded'} ${definition.unit} at concurrency ${point.load.concurrency}`),
          sourceLink(run.sources.result, 'Result source'), node('code', metric.pointer));
      }
      panel.append(details('Recorded point', JSON.stringify(point, null, 2)), inspect(run));
      container.append(panel); break;
    }
  }
  function render() {
    const focus = document.activeElement?.dataset.focusKey;
    const draft = app.querySelector('#run-id')?.value || '';
    for (const section of app.querySelectorAll('details[data-section]')) openSections.set(section.dataset.section, section.open);
    app.replaceChildren();
    if (ComparisonSelection.readFailed()) {
      const warning = node('p', 'Saved comparison selections could not be read. Selection is retained only on this page.', 'banner');
      warning.setAttribute('role', 'status'); app.append(warning);
    }
    const add = node('form', null, 'comparison-add-run'), input = node('input'); input.id = 'run-id'; input.required = true;
    input.dataset.focusKey = 'run-id';
    input.value = draft;
    const label = node('label', 'Add by exact run ID'); label.htmlFor = input.id;
    const submit = node('button', 'Add run'); submit.type = 'submit';
    const addControls = node('div', null, 'comparison-add-run__controls');
    addControls.append(input, submit); add.append(label, addControls);
    submit.dataset.focusKey = 'add-run';
    add.addEventListener('submit', event => {
      event.preventDefault();
      const result = Comparison.resolveRunIds(runs, [input.value.trim()]);
      if (result.unknownIds.length) { status.textContent = `Unknown run ID: ${result.unknownIds[0]}`; return; }
      status.textContent = `Added ${result.runs[0].id}`;
      input.value = '';
      setRun(result.runs[0].id, true);
    });
    const groups = Comparison.groupRuns(runs), selector = node('select'); selector.id = 'workload-group';
    selector.dataset.focusKey = 'workload';
    const groupLabel = node('label', 'Workload / harness'); groupLabel.htmlFor = selector.id;
    for (const [id, text] of [['', 'All runs'], ...groups.groups.map(group => [group.id, `${group.key} · ${group.harness}${group.unverified ? ' (unverified manual profile)' : ''}`]), ['ineligible', 'Unavailable for graphs']]) {
      const option = node('option', text); option.value = id; selector.append(option);
    }
    selector.value = filter;
    selector.addEventListener('change', () => { filter = selector.value; inventoryPage = 1; render(); });
    const workloadVisible = filter === 'ineligible' ? groups.ineligible : filter ? groups.groups.find(group => group.id === filter)?.runs || [] : runs;
    const visible = workloadVisible.filter(run => ComparisonBrowsing.matches(run, facets));
    const resolved = Comparison.resolveRunIds(runs, selection.run_ids);
    const selected = resolved.runs.filter(run => !selection.disabled_run_ids.includes(run.id));
    const unavailable = resolved.unknownIds.filter(id => !selection.disabled_run_ids.includes(id));
    const chosen = node('section'); chosen.id = 'selected-runs';
    const heading = node('div', null, 'comparison-selection-heading');
    heading.append(node('h2', `Selected runs (${selection.run_ids.length})`));
    chosen.append(heading);
    if (selection.run_ids.length) {
      heading.append(button('Reset comparison', () => {
        selection = {version: 1, run_ids: [], disabled_run_ids: [], load: null, active_point_id: null}; filter = ''; facets = {}; inventoryPage = 1; save(); render();
      }));
      chosen.append(node('p', 'Toggle a run off to hide its graphs while keeping it selected. Use × to remove it.'));
    } else {
      const empty = node('div', null, 'comparison-empty comparison-selection-empty');
      const browse = button('Browse available runs', () => {
        inventory.open = true;
        inventory.firstElementChild.focus();
      });
      browse.className = 'comparison-browse-action';
      empty.append(node('p', 'No runs selected. Choose benchmark runs from Available runs or add a run by ID.'), browse);
      chosen.append(empty);
    }
    const selectedGrid = node('div', null, 'selected-run-grid');
    for (const id of selection.run_ids) {
      const run = resolved.runs.find(run => run.id === id), card = node('article', null, 'selected-run-card');
      card.dataset.runId = id;
      const enabled = !selection.disabled_run_ids.includes(id);
      card.classList.toggle('selected-run-card--off', !enabled);
      const toggleLabel = node('label', null, 'selected-run-toggle'), toggle = node('input');
      toggle.type = 'checkbox'; toggle.setAttribute('role', 'switch'); toggle.checked = enabled;
      toggle.setAttribute('aria-label', `Include ${id} in graphs`); toggle.dataset.focusKey = `include:${id}`;
      toggle.addEventListener('change', () => {
        selection.disabled_run_ids = toggle.checked ? selection.disabled_run_ids.filter(value => value !== id)
          : [...new Set([...selection.disabled_run_ids, id])];
        save(); render();
      });
      toggleLabel.append(toggle, node('span', enabled ? 'On' : 'Off'));
      if (run) toggleLabel.append(node('strong', `${run.model_id} · ${harnessNames[run.workload.harness] || run.workload.harness}`));
      const description = node('div', null, 'selected-run-description');
      if (run) {
        const recipe = node('strong', run.recipe_id); recipe.title = run.recipe_id;
        const metadata = node('p', `${workloadLabel(run)} · Measured on ${platformLabel(run)}`);
        metadata.title = metadata.textContent;
        description.append(recipe, metadata);
      }
      const identifier = node('span', id, 'selected-run-id'); identifier.title = id;
      description.append(identifier);
      if (!run || !visible.includes(run)) description.append(node('small', !run ? '— no longer available'
        : !workloadVisible.includes(run) ? '— hidden by workload filter' : '— hidden by run filters'));
      const remove = button('×', () => setRun(id, false));
      remove.className = 'selected-run-remove'; remove.setAttribute('aria-label', `Remove ${id}`);
      remove.title = 'Remove run'; remove.dataset.focusKey = `remove:${id}`;
      card.append(toggleLabel, description, remove);
      selectedGrid.append(card);
    }
    if (selection.run_ids.length) chosen.append(selectedGrid);
    chosen.append(add);
    const output = node('section'); output.id = 'comparison-output';
    if (unavailable.length) output.append(node('p', 'Remove unavailable run IDs before comparing.', 'banner'));
    const harnesses = [...new Set(['guidellm', 'aiperf', ...selected.map(run => run.workload.harness || 'unknown')])];
    for (const harness of harnesses) {
      const cohort = selected.filter(run => (run.workload.harness || 'unknown') === harness);
      const total = resolved.runs.filter(run => (run.workload.harness || 'unknown') === harness).length;
      const section = collapsible(`harness:${harness}`, `${harnessNames[harness] || harness} (${total} selected · ${cohort.length} on)`);
      section.dataset.harness = harness;
      section.append(node('p', harness === 'guidellm'
        ? 'GuideLLM benchmark measurements. Workload keys identify the recorded request profile; throughput and latency are plotted at each measured concurrency.'
        : harness === 'aiperf'
          ? 'AIPerf benchmark measurements, including recorded AgentX and manual profiles. Inspect each run for dataset, context limits, harness configuration and provenance.'
          : 'Recorded benchmark measurements. Inspect each run for its harness and workload metadata.'));
      const evaluation = Comparison.evaluateSweepSelection(cohort);
      if (!cohort.length) section.append(node('p', total
        ? 'All selected runs for this harness are off. Turn one on in Selected runs to show its graphs.'
        : `Select ${harnessNames[harness] || harness} runs from Available runs or add their IDs above.`, 'comparison-empty'));
      else if (!unavailable.length) {
        if (!evaluation.eligible) section.append(node('p', `Graphs unavailable: ${evaluation.reasons.join(', ')}`, 'banner'));
        else {
          if (evaluation.warnings.includes('unverified-manual-profile')) section.append(node('p',
            'Recorded manual profiles are shown for exploration. Workload equivalence is unverified; these traces do not establish an equal-workload ranking.', 'banner'));
          if (cohort.length === 1) section.append(node('p', 'One run selected. Add another run to overlay its measured sweep.'));
          renderGraphs(section, cohort, harness);
        }
      }
      if (cohort.length && !unavailable.length) ParetoUI.render(section, cohort, harness, {
        node, sourceLink, inspect, indexOf: run => runs.indexOf(run), rerender: render
      });
      for (const run of cohort) {
        section.append(node('p', runLabel(run)));
        const entry = catalog.entries.find(entry => entry.id === run.evidence_ref.entry_id);
        const item = entry?.evidence.find(item => item.run.run_id === run.id);
        if (run.evidence_source === 'local-aiperf' || run.evidence_source === 'contributor-forge')
          section.append(node('p', 'Contributor-controlled evidence, not independent validation.', 'comparison-qualification'));
        if (run.tested.image_qualification) section.append(node('p', 'Results collected using a private pre-release image.', 'comparison-qualification'));
        else if (item?.run.environment?.qualification) section.append(node('p', item.run.environment.qualification, 'comparison-qualification'));
        section.append(inspect(run));
      }
      output.append(section);
    }
    app.append(chosen, output);
    const inventory = collapsible('inventory', `Available runs (${visible.length} of ${runs.length})`);
    const filters = node('fieldset', null, 'comparison-browse-filters');
    filters.append(node('legend', 'Filter available runs'));
    const workloadControl = node('div'); workloadControl.append(groupLabel, selector); filters.append(workloadControl);
    for (const {id, label: text} of ComparisonBrowsing.dimensions) {
      const control = node('div'), label = node('label', text), select = node('select');
      select.id = `run-facet-${id}`; select.dataset.focusKey = select.id; label.htmlFor = select.id;
      for (const item of [{value: '', label: 'All'}, ...ComparisonBrowsing.options(runs, id)]) {
        const option = node('option', item.label); option.value = item.value; select.append(option);
      }
      select.value = facets[id] || '';
      select.addEventListener('change', () => { facets[id] = select.value; inventoryPage = 1; render(); });
      control.append(label, select); filters.append(control);
    }
    filters.append(button('Clear run filters', () => { filter = ''; facets = {}; inventoryPage = 1; render(); }));
    inventory.append(node('p', 'Filters only narrow available runs. Selected runs and their on/off states are retained.'), filters);
    const pages = Math.max(1, Math.ceil(visible.length / pageSize));
    inventoryPage = Math.min(inventoryPage, pages);
    const start = (inventoryPage - 1) * pageSize;
    const pagination = node('nav', null, 'comparison-pagination'); pagination.setAttribute('aria-label', 'Available runs pages');
    const previous = button('Previous page', () => { inventoryPage--; render(); });
    const next = button('Next page', () => { inventoryPage++; render(); });
    previous.disabled = inventoryPage <= 1; next.disabled = inventoryPage >= pages;
    const pageInfo = node('span', `Page ${inventoryPage} of ${pages} · ${visible.length ? start + 1 : 0}–${Math.min(start + pageSize, visible.length)} of ${visible.length} runs`);
    pageInfo.setAttribute('role', 'status');
    pageInfo.tabIndex = -1; pageInfo.dataset.focusKey = 'pagination-status';
    const sizeLabel = node('label', 'Runs per page'), size = node('select'); size.id = 'runs-per-page';
    size.dataset.focusKey = 'page-size'; sizeLabel.htmlFor = size.id;
    for (const count of [10, 25, 50]) {
      const option = node('option', count); option.value = count; size.append(option);
    }
    size.value = pageSize;
    size.addEventListener('change', () => { pageSize = Number(size.value); inventoryPage = 1; render(); });
    pagination.append(previous, pageInfo, next, sizeLabel, size); inventory.append(pagination);
    if (!runs.length) inventory.append(node('p', 'No referenced benchmark evidence is available.', 'comparison-empty'));
    else if (!visible.length) {
      const empty = node('p', 'No runs match these filters. Clear run filters to show all available runs.', 'comparison-empty');
      empty.setAttribute('aria-live', 'polite'); inventory.append(empty);
    }
    for (const run of visible.slice(start, start + pageSize)) {
      const card = node('article', null, 'comparison-run'), label = node('label'), checkbox = node('input');
      checkbox.type = 'checkbox'; checkbox.checked = selection.run_ids.includes(run.id);
      checkbox.dataset.focusKey = run.id; checkbox.setAttribute('aria-label', `Select ${run.id}`);
      checkbox.addEventListener('change', () => setRun(run.id, checkbox.checked));
      label.append(checkbox, node('span', runLabel(run)));
      const hardware = node('p', `Recorded hardware: ${run.tested.accelerator_key || 'Not recorded'} · Profile: ${run.tested.hardware_profile || 'Not recorded'} · Revision: ${run.tested.hardware_profile_revision ?? 'Not recorded'}`);
      const id = node('input'); id.readOnly = true; id.value = run.id; id.setAttribute('aria-label', 'Copyable run ID');
      id.addEventListener('focus', () => id.select());
      const copyControls = node('div', null, 'comparison-copy-run');
      const copy = button('Copy run ID', async () => {
        try { await navigator.clipboard.writeText(run.id); status.textContent = 'Run ID copied.'; }
        catch (_) { id.focus(); id.select(); status.textContent = 'Run ID selected; use your browser’s copy command.'; }
      });
      id.dataset.focusKey = `copy-input:${run.id}`;
      copy.dataset.focusKey = `copy-button:${run.id}`;
      copyControls.append(id, copy);
      card.append(label, hardware, copyControls, node('p', Comparison.evaluateSweepSelection([run]).eligible ? (run.workload.key ? 'Measured sweep available' : 'Manual sweep available — workload equivalence unverified') : `Unavailable for graphs: ${run.eligibility.reasons.join(', ')}`), inspect(run));
      inventory.append(card);
    }
    app.append(inventory);
    if (focus) {
      const controls = [...app.querySelectorAll('[data-focus-key]')];
      let target = controls.find(element => element.dataset.focusKey === focus);
      if (target?.disabled) target = controls.find(element => element.dataset.focusKey === 'pagination-status');
      (target || chosen.querySelector('button'))?.focus();
    }
  }
  window.ComparisonUI = {renderGraphs};
  fetch('catalog.json').then(response => {
    if (!response.ok) throw new Error(`Catalog HTTP ${response.status}`);
    return response.json();
  }).then(value => {
    if (value.comparison?.version !== 1) throw new Error('Unsupported or missing comparison catalog version');
    catalog = value; runs = Comparison.getComparisonRuns(catalog);
    status.textContent = `${runs.length} unique referenced runs. Selection is saved for this browser tab.`;
    render();
  }).catch(error => {
    status.textContent = `Unable to load comparisons: ${error.message}`;
    app.replaceChildren(button('Retry', () => location.reload()));
  });
})();
