(() => {
  const storageKey = 'workflow.inference.v1';
  const defaults = {mode: 'openai', profile: 'ollama', base_url: 'http://localhost:11434/v1', extraction_model: 'gpt-5-mini', coding_model: 'gpt-5', review_model: 'gpt-5', local_concurrency: 1, authentication: 'none'};
  const profiles = {ollama: 'http://localhost:11434/v1', 'llama.cpp': 'http://localhost:8080/v1', omlx: 'http://localhost:8000/v1', compatible: 'http://localhost:8080/v1'};
  const fields = {mode: 'mode', profile: 'profile', base_url: 'url', extraction_model: 'extraction', coding_model: 'coding', review_model: 'review', local_concurrency: 'concurrency', authentication: 'auth'};
  const el = id => document.getElementById('inference-' + id);
  let capabilities = null;
  let testing = false;
  // Memory only. Keys are scoped to their provider and exact local destination.
  const keys = new Map();
  let keyScope = '';
  let preferences = {...defaults};
  const canonicalUrl = value => {
    try {
      const url = new URL(value);
      if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) return null;
      return url.origin + url.pathname.replace(/\/+$/, '');
    } catch { return null; }
  };
  function valid(p) {
    return p && ['openai', 'local'].includes(p.mode) && Object.hasOwn(profiles, p.profile)
      && ['none', 'api_key'].includes(p.authentication) && canonicalUrl(p.base_url)
      && Number.isInteger(p.local_concurrency) && p.local_concurrency >= 1 && p.local_concurrency <= 256
      && ['extraction_model', 'coding_model', 'review_model'].every(k => typeof p[k] === 'string' && p[k].trim() && p[k].length <= 200);
  }
  function read() {
    return Object.fromEntries(Object.entries(fields).map(([key, id]) => [key, key === 'local_concurrency' ? Number(el(id).value) : el(id).value.trim()]));
  }
  function managed(p) {
    return capabilities && (p.mode === 'openai' ? capabilities.openai_key_available : capabilities.local_key_available && canonicalUrl(p.base_url) === capabilities.local_base_url);
  }
  function needsKey(p) { return !managed(p) && (p.mode === 'openai' || p.authentication === 'api_key'); }
  function scope(p) { return p.mode === 'openai' ? 'openai' : 'local:' + canonicalUrl(p.base_url); }
  function refresh() {
    const p = read();
    const nextScope = scope(p);
    if (nextScope !== keyScope) {
      keyScope = nextScope;
      el('key').value = keys.get(keyScope) || '';
    }
    const local = p.mode === 'local';
    document.querySelectorAll('[data-local]').forEach(node => { node.hidden = !local; });
    el('parallel').hidden = local;
    el('auth-field').hidden = !local || managed(p);
    el('managed').hidden = !managed(p);
    el('key-field').hidden = !needsKey(p);
    el('test').disabled = testing || !ready();
    if (typeof checkCanCode === 'function') checkCanCode();
  }
  function ready() {
    const p = read();
    return !!capabilities && valid(p) && (!needsKey(p) || !!el('key').value.trim());
  }
  function persist() {
    // Explicit allowlist: no DOM values outside these preferences enter storage.
    const p = read();
    if (!valid(p)) return;
    preferences = {...p};
    try { localStorage.setItem(storageKey, JSON.stringify({version: 1, preferences: p})); } catch { /* Storage may be disabled. */ }
  }
  function payload() {
    const p = read();
    return {inference: p, ...(needsKey(p) ? {api_key: el('key').value.trim()} : {})};
  }
  async function initialize() {
    try {
      const saved = JSON.parse(localStorage.getItem(storageKey));
      if (saved?.version === 1 && valid(saved.preferences)) {
        preferences = Object.fromEntries(Object.keys(defaults).map(k => [k, saved.preferences[k]]));
      }
    } catch { /* Recover to defaults on invalid or unavailable storage. */ }
    Object.entries(fields).forEach(([key, id]) => { el(id).value = preferences[key]; });
    Object.values(fields).forEach(id => el(id).addEventListener('input', () => {
      if (id === 'profile') el('url').value = profiles[el('profile').value];
      el('results').textContent = '';
      persist(); refresh();
    }));
    el('key').addEventListener('input', () => { keys.set(keyScope, el('key').value); refresh(); });
    el('same-model').addEventListener('click', () => {
      el('coding').value = el('extraction').value; el('review').value = el('extraction').value;
      persist(); refresh();
    });
    el('test').addEventListener('click', async () => {
      const snapshot = payload();
      testing = true;
      el('test').disabled = true;
      el('results').textContent = 'Viendo conexión y JSON Schema de las tres etapas… Puede tardar varios minutos.';
      try {
        const response = await fetch('/workflow/test-inference', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(snapshot)});
        const result = await response.json();
        const labels = {extraction: 'Extracción', coding: 'Codificación', review: 'Revisión'};
        el('results').replaceChildren();
        const title = document.createElement('p');
        title.textContent = `Prueba de ${snapshot.inference.mode === 'local' ? snapshot.inference.base_url : 'OpenAI'} · ${snapshot.inference.extraction_model} / ${snapshot.inference.coding_model} / ${snapshot.inference.review_model}`;
        el('results').append(title);
        if (!result.stages?.length) {
          const message = document.createElement('p'); message.textContent = result.message || 'No se pudo realizar la prueba.'; el('results').append(message);
        }
        (result.stages || []).forEach(item => {
          const line = document.createElement('p');
          line.className = item.success ? 'text-success' : 'text-danger';
          line.textContent = `${labels[item.stage]}: ${item.message}`;
          el('results').append(line);
        });
      } catch { el('results').textContent = 'No se pudo conectar con la aplicación. Intenta nuevamente.'; }
      finally { testing = false; refresh(); }
    });
    try {
      const response = await fetch('/workflow/inference-capabilities');
      if (!response.ok) throw new Error();
      capabilities = await response.json();
      if (capabilities.local_base_url && preferences.base_url === defaults.base_url) el('url').value = capabilities.local_base_url;
    } catch { el('results').textContent = 'No se pudo cargar la configuración del servidor. Recarga para volver a intentar.'; }
    refresh();
  }
  window.inferenceUI = {initialize, payload, ready};
})();
