/* Shared qualification renderer; omitted entry means standalone run inspection. */
function renderRunAttribution(item, entry, {node, sourceLink, testedPlatform}) {
  const block = node('div', null, 'evidence-attribution');
  const attribution = item.attribution;
  const platform = attribution?.tested_platform;
  const label = platform ? `${platform.stack} ${platform.version}` : testedPlatform(item.run);
  const origin = attribution?.origin || 'unknown';
  let text = !entry ? (label ? `Measured on ${label}.` : 'Tested platform unknown or conflicting.')
    : origin === 'unknown'
      ? `Tested platform unknown or conflicting; these numbers cannot be attributed to the selected configuration. ${attribution?.origin_reason || ''}`
      : `Measured on ${label}.`;
  if (entry && origin === 'other-platform') text += ` The selected platform, ${entry.platform.stack} ${entry.platform.version}, was not benchmarked by this run.`;
  block.append(node('p', text));
  const config = attribution?.configuration;
  if (entry && config?.state !== 'proven') block.append(node('p', config?.reason || 'Equivalence to the selected current configuration has not been established.'));
  if (!entry) block.append(node('p', 'Recorded run configuration is historical. Current recipe configuration is shown separately.'));
  if (item.run.evidence_source === 'contributor-forge') block.append(node('p', 'Contributor-controlled evidence, not independent validation.'));
  if (!entry && item.run.evidence_source === 'local-aiperf') block.append(node('p', 'Manually collected AIPerf — contributor-controlled evidence, not independent validation.'));
  if (!entry && item.run.environment?.image_visibility === 'private') block.append(node('p', 'Results collected using a private pre-release image.'));
  if (!entry && item.run.environment?.qualification) block.append(node('p', item.run.environment.qualification));
  const testedEngine = attribution?.tested_engine || item.run.environment?.vllm_version;
  if (testedEngine && (!entry || attribution?.engine_relation !== 'same-engine')) {
    const prefix = entry && attribution?.engine_relation === 'earlier-engine' ? 'Measured on earlier engine' : 'Recorded engine';
    block.append(node('p', `${prefix}: vLLM ${testedEngine}${entry ? `; selected engine: ${entry.engine?.version || 'unknown'}` : ''}.`));
  }
  const sources = node('p', null, 'evidence-attribution__sources');
  const compactSource = (source, label) => {
    const link = sourceLink(source, label);
    if (source?.path && link.tagName === 'SPAN') {
      link.textContent = `${label} (local preview)`;
      link.title = source.path;
    }
    return link;
  };
  const separator = () => {
    const dot = node('span', '•', 'evidence-attribution__separator');
    dot.setAttribute('aria-hidden', 'true');
    return dot;
  };
  sources.append(compactSource(attribution?.run_source || item.source, 'Run source'), separator(),
    compactSource(attribution?.result_source || item.result_source, 'Result source'));
  if (attribution?.tested_revision_source) sources.append(separator(), compactSource(attribution.tested_revision_source, 'Tested recipe revision'));
  block.append(sources);
  if (entry && attribution?.origin_entry_id) {
    const link = node('a', 'Browse originating platform (current configuration)');
    const query = new URLSearchParams({model: entry.model_id, entry: attribution.origin_entry_id});
    link.href = `?${query}`;
    sources.append(separator(), link);
  }
  return block;
}
