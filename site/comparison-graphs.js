/* Local SVG sweep plots: numeric axes, measured markers and keyboard inspection. */
window.ComparisonGraphs = (() => {
  const colors = ['#0066cc', '#c43c08', '#19805c', '#8535b3', '#ad2368', '#247d88', '#725400', '#454545'];
  const color = index => colors[index % colors.length];
  const svgNode = (tag, attributes = {}, text) => {
    const element = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
    if (text != null) element.textContent = text;
    return element;
  };
  const format = value => Number(value.toPrecision(4)).toLocaleString('en-US');
  function render(container, series, definition, {indexOf, inspect}) {
    const title = `${definition.label} · ${definition.statistic} (${definition.unit})`;
    const graph = svgNode('svg', {viewBox: '0 0 560 295', role: 'group', 'aria-label': `${title} versus concurrency`,
      class: 'comparison-graph'});
    graph.append(svgNode('title', {}, `${title} versus concurrency`));
    const points = series.flatMap(item => item.points), numeric = points.filter(point => point.y !== null);
    if (!numeric.length) {
      const empty = document.createElement('p');
      empty.className = 'comparison-empty'; empty.textContent = 'No recorded numeric values for this metric.';
      container.append(empty); return;
    }
    const left = 88, right = 528, top = 35, bottom = 240;
    const maxX = Math.max(...points.map(point => point.x));
    const minY = Math.min(0, ...numeric.map(point => point.y));
    const maxY = Math.max(0, ...numeric.map(point => point.y));
    const range = maxY - minY || 1;
    const yTop = maxY + range * 0.08;
    const x = value => left + value / maxX * (right - left);
    const y = value => bottom - (value - minY) / (yTop - minY) * (bottom - top);
    for (let tick = 0; tick <= 4; tick++) {
      const value = minY + (yTop - minY) * tick / 4, position = y(value);
      graph.append(svgNode('line', {x1: left, y1: position, x2: right, y2: position, class: 'comparison-gridline'}),
        svgNode('text', {x: left - 12, y: position + 5, 'text-anchor': 'end'}, format(value)));
    }
    for (const value of new Set(Array.from({length: 5}, (_, index) => Math.round(maxX * index / 4)))) {
      graph.append(svgNode('text', {x: x(value), y: bottom + 24, 'text-anchor': 'middle'}, String(value)));
    }
    graph.append(svgNode('line', {x1: left, y1: top, x2: left, y2: bottom, class: 'comparison-axis'}),
      svgNode('line', {x1: left, y1: bottom, x2: right, y2: bottom, class: 'comparison-axis'}),
      svgNode('text', {x: (left + right) / 2, y: 288, 'text-anchor': 'middle'}, 'Concurrency'),
      svgNode('text', {x: 16, y: 18}, definition.unit));
    for (const {run, points} of series) {
      const index = indexOf(run), stroke = color(index);
      let path = '', connected = false;
      for (const point of points) {
        if (point.y === null) { connected = false; continue; }
        path += `${connected ? ' L' : ' M'} ${x(point.x)} ${y(point.y)}`;
        connected = true;
      }
      graph.append(svgNode('path', {d: path, fill: 'none', stroke, 'stroke-width': 2,
        'stroke-dasharray': '5 4', 'aria-hidden': 'true', 'data-run-id': run.id}));
      for (const point of points.filter(point => point.y !== null)) {
        const label = `Run ${index + 1}: ${run.id}; concurrency ${point.x}; ${title}: ${point.y}`;
        const marker = svgNode('circle', {cx: x(point.x), cy: y(point.y), r: 6, fill: stroke,
          'stroke-width': 1.5, tabindex: 0, role: 'button', 'aria-label': label,
          'data-run-id': run.id, 'data-point-id': point.id, 'data-concurrency': point.x,
          'data-value': point.y, 'data-metric-id': definition.id, 'data-source-pointer': point.source.pointer});
        marker.append(svgNode('title', {}, label));
        marker.addEventListener('click', () => inspect(run, point, definition));
        marker.addEventListener('keydown', event => {
          if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault(); inspect(run, point, definition);
          }
        });
        graph.append(marker);
      }
    }
    container.append(graph);
  }
  return {render, color};
})();
