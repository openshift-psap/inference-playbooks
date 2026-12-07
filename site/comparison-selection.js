/* Session-local explicit selection shared by the dashboard and comparison page. */
window.ComparisonSelection = (() => {
  const key = 'inference-playbooks.comparison.v1';
  let memory = {version: 1, run_ids: [], disabled_run_ids: [], load: null, active_point_id: null};
  function read() {
    try {
      const value = JSON.parse(sessionStorage.getItem(key));
      if (value?.version === 1 && Array.isArray(value.run_ids)) memory = {
        version: 1, run_ids: [...new Set(value.run_ids.filter(id => typeof id === 'string'))],
        disabled_run_ids: Array.isArray(value.disabled_run_ids) ? [...new Set(value.disabled_run_ids.filter(id => typeof id === 'string' && value.run_ids.includes(id)))] : [],
        load: value.load || null, active_point_id: typeof value.active_point_id === 'string' ? value.active_point_id : null
      };
    } catch (_) { /* Keep navigation usable if storage is unavailable or malformed. */ }
    return {...memory, run_ids: [...memory.run_ids], disabled_run_ids: [...memory.disabled_run_ids]};
  }
  function write(value) {
    memory = {...value, version: 1, run_ids: [...new Set(value.run_ids)],
      disabled_run_ids: [...new Set((value.disabled_run_ids || []).filter(id => value.run_ids.includes(id)))]};
    try { sessionStorage.setItem(key, JSON.stringify(memory)); }
    catch (_) { return false; }
    return true;
  }
  function toggle(id, selected) {
    const value = read();
    value.run_ids = selected ? [...new Set([...value.run_ids, id])] : value.run_ids.filter(other => other !== id);
    value.disabled_run_ids = value.disabled_run_ids.filter(other => other !== id);
    return write(value);
  }
  return {read, write, toggle};
})();
