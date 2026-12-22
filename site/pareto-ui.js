/* Pareto-local controls and inspection; never owns candidate or selection state. */
window.ParetoUI = (() => {
  const states = new Map();
  let redraw, width = window.innerWidth, pendingResize;
  window.addEventListener('resize', () => {
    if (width === window.innerWidth) return;
    width = window.innerWidth;
    cancelAnimationFrame(pendingResize);
    pendingResize = requestAnimationFrame(() => redraw?.());
  });
  const svg = (tag, attrs = {}, text) => {
    const element = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [key, value] of Object.entries(attrs)) element.setAttribute(key, value);
    if (text != null) element.textContent = text;
    return element;
  };
  function render(container, runs, harness, {node, sourceLink, inspect, indexOf, rerender}) {
    redraw = rerender;
    if (!states.has(harness)) states.set(harness, {percentile: 'p95', active: null});
    const state = states.get(harness), evaluation = Comparison.evaluateParetoSelection(runs);
    const section = node('section', null, 'pareto-panel'); section.dataset.paretoHarness = harness;
    section.append(node('h2', 'Measured cross-concurrency Pareto frontier'),
      node('p', 'Non-dominated among all selected measured evidence for this workload, across mixed concurrency loads. This is not a matched-load comparison, recommendation, or performance guarantee.'));
    container.append(section);
    if (!evaluation.eligible) {
      section.append(node('p', `Pareto unavailable: ${evaluation.reasons.join(', ')}.`, 'pareto-exclusions comparison-empty'));
      return;
    }
    const result = Pareto.project(runs, state.percentile);
    const controls = node('div', null, 'pareto-controls');
    function control(name, label, options, value, change) {
      const id = `pareto-${harness}-${name}`, select = node('select'), caption = node('label', label);
      select.id = id; select.dataset.focusKey = id; caption.htmlFor = id;
      for (const [key, text] of options) {
        const option = node('option', text); option.value = key; select.append(option);
      }
      select.value = value;
      select.addEventListener('change', () => { change(select.value); rerender(); });
      controls.append(caption, select);
    }
    control('percentile', 'Pareto ITL percentile',
      Pareto.percentiles.map(p => [p, `${p} (${result.coverage[p]}/${result.total} recorded)`]), state.percentile,
      value => { state.percentile = value; });
    section.append(controls, node('p', `Workload: ${runs[0].workload.key} · Harness: ${harness} · All measured concurrencies. Normalization: cited deployment-wide GPU totals, recorded or configuration-derived, including replicas and prefill/decode roles.`));
    if (runs.some(run => run.tested?.gpu_allocation?.kind === 'configuration-derived'))
      section.append(node('p', 'Configuration-derived GPU counts are present — not runtime-observed or independently verified allocation.'));
    section.append(node('p', 'Maximize output throughput (tokens/s/GPU); minimize ITL (ms). Missing selected percentiles or cited allocation are excluded, never substituted. Allocation totals are declared with cited evidence; checksum replay checks integrity, not independent verification of deployment allocation. Outline diamonds mark frontier points; circles mark dominated points. Dashed lines guide measured progression within each run in increasing numeric concurrency, not dominance order. Intervening performance is not measured or interpolated; missing pairs break lines.'));
    const plotted = result.points.filter(point => point.status !== 'not-plotted');
    const exclusions = node('ul', null, 'pareto-exclusions');
    for (const point of result.points.filter(point => point.status === 'not-plotted'))
      exclusions.append(node('li', `${point.run.id} · concurrency ${point.point.load.concurrency}: not plotted — ${point.reasons.join('; ')}.`));
    section.append(node('p', `${plotted.length}/${result.total} measured observations plotted; ITL ${state.percentile} coverage: ${result.coverage[state.percentile]}/${result.total}.`), exclusions);
    if (!plotted.length) { section.append(node('p', 'No eligible numeric pairs to plot.', 'comparison-empty')); return; }
    const inspection = node('section', null, 'pareto-inspection');
    inspection.setAttribute('aria-live', 'polite');
    let selectedAnnotation;
    function activate(point) {
      state.active = point.id;
      const allocationLabel = point.allocation.kind === 'configuration-derived' ? 'Configuration-derived deployment allocation'
        : point.allocation.kind === 'recipe-derived' ? 'Recipe-derived deployment allocation' : 'Declared deployment allocation';
      for (const control of section.querySelectorAll('[data-pareto-point-id]'))
        control.setAttribute('aria-pressed', String(control.dataset.paretoPointId === point.id));
      selectedAnnotation?.remove();
      const label = `Run ${indexOf(point.run) + 1} · C${point.point.load.concurrency}`;
      const labelWidth = label.length * (narrow ? 10 : 8) + 12;
      const labelX = Math.max(left, Math.min(x(point.latency.value) + 12, right - labelWidth));
      const labelY = Math.max(top + 20, Math.min(y(point.throughput) - 14, bottom - 8));
      selectedAnnotation = svg('g', {class: 'pareto-selected-annotation', 'pointer-events': 'none'});
      selectedAnnotation.append(
        svg('rect', {x: labelX - 4, y: labelY - 20, width: labelWidth, height: 26,
          fill: 'var(--surface)', stroke: ComparisonGraphs.color(indexOf(point.run)), rx: 3}),
        svg('text', {x: labelX, y: labelY}, label));
      graph.append(selectedAnnotation);
      inspection.replaceChildren(node('h3', `Pareto point: ${point.id}`),
        node('p', `${point.status === 'frontier' ? 'Non-dominated (frontier)' : 'Dominated'} · ${point.run.recipe_id} · ${point.run.completeness || 'Coverage not recorded'}`),
        node('p', `Recorded output throughput: ${point.output.value} tokens/s. ${allocationLabel}: ${point.allocation.total_gpus} GPUs. Derived output throughput: ${point.throughput} tokens/s/GPU. Recorded ITL ${state.percentile}: ${point.latency.value} ms. Concurrency: ${point.point.load.concurrency}.`),
        sourceLink(point.run.sources.result, 'Recorded result source'), node('code', `${point.output.pointer} ; ${point.latency.pointer}`),
        sourceLink(point.allocation.source, 'GPU allocation evidence'), node('code', point.allocation.source.pointer || 'Configuration-derived; operands below'),
        node('p', `Allocation evidence checksum: ${point.allocation.source.checksum}`),
        node('p', point.allocation.qualification || 'Declared deployment total with cited evidence; source integrity replayed, not independently verified allocation.'),
        sourceLink(point.allocation.record, 'Allocation declaration'), node('code', point.allocation.record?.pointer || '/gpu_allocation'),
        inspect(point.run));
      if (point.allocation.kind === 'configuration-derived') {
        inspection.append(node('p', point.allocation.derivation.formula));
        for (const operand of point.allocation.derivation.operands)
          inspection.append(node('code', `${operand.pointer} = ${operand.value}`));
        for (const operand of point.allocation.derivation.support_operands || [])
          inspection.append(node('code', `Supporting overlay ${operand.pointer} = ${operand.value}; target ${operand.target_pointer}`));
        for (const source of [point.allocation.source, ...point.allocation.supporting_sources]) {
          inspection.append(sourceLink(source, 'Preserved configuration snapshot'),
            node('span', ' · '),
            sourceLink({url: source.git_url, path: source.git_path}, 'Original tested Git source'),
            node('p', `${source.git_path} @ ${source.tested_revision}; ${source.checksum}`));
        }
        if (point.allocation.composite_semantics)
          inspection.append(node('p', 'Composite GPU/NIC pairing: one GPU per unit is maintainer-reviewed supporting semantics, not machine-proven from the resource name or prose.'));
      }
    }
    // The parent builds harness sections off-DOM; use viewport policy, not a
    // detached element's zero clientWidth, when choosing the initial layout.
    const narrow = window.innerWidth <= 600;
    const graph = svg('svg', {viewBox: narrow ? '0 0 320 350' : '0 0 760 390', role: 'group',
      'aria-label': `Output throughput per GPU versus ITL ${state.percentile}`, class: 'pareto-graph'});
    graph.dataset.layout = narrow ? 'narrow' : 'wide';
    const left = narrow ? 55 : 90, right = narrow ? 285 : 720, top = narrow ? 50 : 30, bottom = narrow ? 265 : 310;
    const maxX = Math.min(Number.MAX_VALUE, Math.max(...plotted.map(p => p.latency.value), 1) * 1.08);
    const maxY = Math.min(Number.MAX_VALUE, Math.max(...plotted.map(p => p.throughput), 1) * 1.08);
    const x = value => left + value / maxX * (right - left);
    const y = value => bottom - value / maxY * (bottom - top);
    const format = value => narrow && value >= 10000 ? value.toExponential(1)
      : Number(value.toPrecision(narrow ? 3 : 4)).toLocaleString('en-US');
    const ticks = narrow ? 2 : 4;
    for (let i = 0; i <= ticks; i++) {
      graph.append(svg('line', {x1: left, x2: right, y1: y(maxY * (i / ticks)), y2: y(maxY * (i / ticks)), class: 'comparison-gridline'}),
        svg('text', {x: left - 10, y: y(maxY * (i / ticks)) + 5, 'text-anchor': 'end'}, format(maxY * (i / ticks))),
        svg('text', {x: x(maxX * (i / ticks)), y: bottom + 24, 'text-anchor': 'middle'}, format(maxX * (i / ticks))));
    }
    graph.append(svg('line', {x1: left, x2: left, y1: top, y2: bottom, class: 'comparison-axis'}),
      svg('line', {x1: left, x2: right, y1: bottom, y2: bottom, class: 'comparison-axis'}),
      svg('text', {x: narrow ? 10 : 90, y: 18}, narrow ? 'Output tokens/s/GPU' : 'Output tokens/s/GPU ↑ maximize'),
      svg('text', {x: narrow ? 160 : 400, y: narrow ? 325 : 365, 'text-anchor': 'middle'}, `ITL ${state.percentile} (ms) ← minimize`));
    if (narrow) graph.append(svg('text', {x: 10, y: 40}, '↑ maximize'));
    const legend = node('ul', null, 'comparison-legend');
    for (const run of runs) {
      const color = ComparisonGraphs.color(indexOf(run));
      // Absolute inventory index keeps identity stable through filtering/on/off.
      const dash = `${5 + indexOf(run) * 2} 4`;
      const item = node('li'), swatch = svg('svg', {width: 64, height: 16,
        viewBox: '0 0 64 16', 'aria-hidden': 'true'});
      swatch.append(svg('line', {x1: 0, x2: 64, y1: 8, y2: 8,
        stroke: color, 'stroke-width': 3, 'stroke-dasharray': dash}));
      item.dataset.runId = run.id;
      item.append(swatch, node('span', ` Run ${indexOf(run) + 1}: ${run.id}`));
      legend.append(item);
      let path = '', connected = false;
      for (const point of result.points.filter(point => point.run === run)) {
        if (point.status === 'not-plotted') { connected = false; continue; }
        path += `${connected ? ' L' : ' M'} ${x(point.latency.value)} ${y(point.throughput)}`;
        connected = true;
      }
      graph.append(svg('path', {d: path, fill: 'none', stroke: color, 'stroke-width': 2,
        'stroke-dasharray': dash, 'aria-hidden': 'true', 'data-run-id': run.id, class: 'pareto-run-path'}));
    }
    const chooser = node('div', null, 'pareto-point-controls');
    chooser.setAttribute('role', 'group'); chooser.setAttribute('aria-label', 'Inspect every Pareto observation, including overlapping points');
    for (const point of plotted) {
      const px = x(point.latency.value), py = y(point.throughput);
      const label = `Run ${indexOf(point.run) + 1}: ${point.run.id}; concurrency ${point.point.load.concurrency}; ${point.status}; ${point.throughput} tokens/s/GPU; ITL ${state.percentile} ${point.latency.value} ms`;
      const attrs = {tabindex: 0, role: 'button', 'aria-label': label,
        'data-point-id': point.id, 'data-focus-key': `pareto-marker:${point.id}`, 'data-status': point.status,
        'data-pareto-point-id': point.id, 'aria-pressed': 'false',
        stroke: ComparisonGraphs.color(indexOf(point.run)), 'stroke-width': 3,
        fill: point.status === 'frontier' ? 'var(--surface)' : ComparisonGraphs.color(indexOf(point.run))};
      const marker = point.status === 'frontier'
        ? svg('path', {...attrs, d: `M ${px} ${py - 8} L ${px + 8} ${py} L ${px} ${py + 8} L ${px - 8} ${py} Z`})
        : svg('circle', {...attrs, cx: px, cy: py, r: 5});
      marker.append(svg('title', {}, label));
      marker.addEventListener('click', () => activate(point));
      marker.addEventListener('keydown', event => {
        if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); activate(point); }
      });
      graph.append(marker);
      // A separate control reaches each exact tie by pointer as well as keyboard.
      const button = node('button', `Inspect run ${indexOf(point.run) + 1} · concurrency ${point.point.load.concurrency} · ${point.status}`);
      button.type = 'button'; button.setAttribute('aria-label', label);
      button.dataset.paretoPointId = point.id; button.setAttribute('aria-pressed', 'false');
      button.dataset.focusKey = `pareto-inspect:${point.id}`;
      button.addEventListener('click', () => activate(point)); chooser.append(button);
    }
    const coincident = new Map();
    for (const point of plotted) {
      const key = JSON.stringify([point.latency.value, point.throughput]);
      if (!coincident.has(key)) coincident.set(key, []);
      coincident.get(key).push(point);
    }
    const tieNotes = node('ul', null, 'pareto-tie-identities');
    for (const group of coincident.values()) {
      if (group.length < 2) continue;
      const point = group[0];
      const names = group.map(p => `Run ${indexOf(p.run) + 1}: ${p.run.id} · concurrency ${p.point.load.concurrency}`).join('; ');
      const badge = svg('text', {x: x(point.latency.value) + 12, y: y(point.throughput) - 12,
        class: 'pareto-tie-count', role: 'img', 'aria-label': `${group.length} coincident observations: ${names}`}, `×${group.length}`);
      badge.append(svg('title', {}, `${group.length} observations at these exact coordinates: ${names}`));
      graph.append(badge);
      tieNotes.append(node('li', `×${group.length} coincident observations: ${group.map(p => `Inspect run ${indexOf(p.run) + 1} · concurrency ${p.point.load.concurrency}`).join(', ')}. These controls inspect the same measured coordinates.`));
    }
    section.append(legend, graph, inspection, node('p', '×N indicates coincident observations at unchanged measured coordinates. Use the individual Inspect run controls to reach each one.'), tieNotes, chooser);
    const active = plotted.find(point => point.id === state.active);
    if (active) activate(active);
    else { state.active = null; inspection.append(node('p', 'Select a marker or Inspect run button for exact values and evidence.')); }
  }
  return {render};
})();
