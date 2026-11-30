(() => {
  const storageKey = 'workflow.inference.v1';
  const defaults = {mode: 'local', profile: 'omlx', base_url: 'http://localhost:8000/v1', extraction_model: '', coding_model: '', review_model: '', local_concurrency: 1, authentication: 'api_key'};
  const profiles = {ollama: 'http://localhost:11434/v1', 'llama.cpp': 'http://localhost:8080/v1', omlx: 'http://localhost:8000/v1', compatible: 'http://localhost:8080/v1'};
  const fields = {mode: 'mode', profile: 'profile', base_url: 'url', extraction_model: 'extraction', coding_model: 'coding', review_model: 'review', local_concurrency: 'concurrency', authentication: 'auth'};
  const el = id => document.getElementById('inference-' + id);
  let capabilities = null;
  let catalogRequest = 0;
  let catalog = [];
  let catalogTimer;
  const stages = ['extraction', 'coding', 'review'];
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
      && ['extraction_model', 'coding_model', 'review_model'].every(k => typeof p[k] === 'string' && p[k].length <= 200);
  }
  function read() {
    return Object.fromEntries(Object.entries(fields).map(([key, id]) => [key, key === 'authentication' ? 'api_key' : key === 'local_concurrency' ? Number(el(id).value) : el(id).value.trim()]));
  }
  function managed(p) {
    return capabilities && (p.mode === 'openai' ? capabilities.openai_key_available : capabilities.local_key_available && canonicalUrl(p.base_url) === capabilities.local_base_url);
  }
  function needsKey(p) { return !managed(p); }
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
    stages.forEach(stage => {
      el(stage + '-label').htmlFor = 'inference-' + stage + (local ? '-local' : '');
      el(stage).hidden = local;
      el(stage + '-local').hidden = !local;
    });
    el('parallel').hidden = local;
    el('connection-heading').textContent = local ? 'Servidor local' : 'Acceso a OpenAI';
    el('access').hidden = false;
    el('managed').hidden = !managed(p);
    el('key-field').hidden = !needsKey(p);
    if (typeof checkCanCode === 'function') checkCanCode();
  }
  function ready() {
    const p = read();
    return !!capabilities && valid(p) && stages.every(stage => el(stage).value.trim()) && (!needsKey(p) || !!el('key').value.trim());
  }
  function persist() {
    // Explicit allowlist: no DOM values outside these preferences enter storage.
    const p = read();
    if (!valid(p)) return;
    preferences = {...p};
    try { localStorage.setItem(storageKey, JSON.stringify({version: 2, preferences: p})); } catch { /* Storage may be disabled. */ }
  }
  function payload() {
    const p = read();
    return {inference: p, ...(needsKey(p) ? {api_key: el('key').value.trim()} : {})};
  }
  function renderModels(models = catalog) {
    catalog = models;
    stages.forEach(stage => {
      const select = el(stage + '-local');
      const current = el(stage).value;
      select.replaceChildren();
      const placeholder = document.createElement('option');
      placeholder.value = '';
      placeholder.textContent = 'Selecciona un modelo';
      select.append(placeholder);
      const names = current && !models.includes(current) ? [current, ...models] : models;
      names.forEach(name => {
        const option = document.createElement('option');
        option.value = name;
        option.textContent = name + (models.includes(name) ? '' : ' (sin confirmar)');
        select.append(option);
      });
      select.value = current;
    });
  }
  function scheduleModels() {
    clearTimeout(catalogTimer);
    catalogRequest++;
    renderModels([]);
    el('models-refresh').disabled = false;
    if (read().mode !== 'local') return;
    el('models-status').textContent = 'Consultando modelos del servidor…';
    catalogTimer = setTimeout(loadModels, 400);
  }
  async function loadModels() {
    const requestId = ++catalogRequest;
    if (read().mode !== 'local') return;
    const snapshot = payload();
    if (!canonicalUrl(snapshot.inference.base_url)) {
      el('models-status').textContent = 'Ingresa una URL válida para consultar los modelos.';
      return;
    }
    if (needsKey(snapshot.inference) && !snapshot.api_key) {
      el('models-status').textContent = 'Ingresa la API key para consultar los modelos.';
      return;
    }
    el('models-refresh').disabled = true;
    el('models-status').textContent = 'Consultando modelos del servidor…';
    try {
      const response = await fetch('/workflow/local-models', {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(snapshot)
      });
      const result = await response.json();
      if (requestId !== catalogRequest) return;
      if (!response.ok || !result.success || !Array.isArray(result.models)) throw new Error(result.message || 'No se pudieron consultar los modelos. Revisa el servidor y actualiza la lista.');
      const models = result.models.filter(name => typeof name === 'string' && name.trim());
      renderModels(models);
      persist(); refresh();
      el('models-status').textContent = models.length
        ? `${models.length} modelo(s) disponible(s). Las selecciones sin confirmar no aparecen en el catálogo del servidor.`
        : 'El servidor no publica modelos. Instala o habilita un modelo y actualiza la lista.';
    } catch (error) {
      if (requestId === catalogRequest) el('models-status').textContent = error.message;
    } finally {
      if (requestId === catalogRequest) el('models-refresh').disabled = false;
    }
  }
  async function initialize() {
    try {
      const saved = JSON.parse(localStorage.getItem(storageKey));
      if ([1, 2].includes(saved?.version) && valid(saved.preferences)) {
        preferences = Object.fromEntries(Object.keys(defaults).map(k => [k, saved.preferences[k]]));
        if (saved.version === 1) {
          stages.forEach(stage => { preferences[stage + '_model'] = ''; });
        }
      }
    } catch { /* Recover to defaults on invalid or unavailable storage. */ }
    preferences.authentication = 'api_key';
    Object.entries(fields).forEach(([key, id]) => { el(id).value = preferences[key]; });
    renderModels();
    stages.forEach(stage => el(stage + '-local').addEventListener('input', () => {
      el(stage).value = el(stage + '-local').value;
      persist(); refresh();
    }));
    refresh();
    el('models-refresh').addEventListener('click', loadModels);
    Object.values(fields).forEach(id => el(id).addEventListener('input', () => {
      if (id === 'profile') el('url').value = profiles[el('profile').value];
      el('results').textContent = '';
      persist(); refresh();
      if (['mode', 'profile', 'url', 'auth'].includes(id)) scheduleModels();
    }));
    el('key').addEventListener('input', () => { keys.set(keyScope, el('key').value); refresh(); scheduleModels(); });
    try {
      const response = await fetch('/workflow/inference-capabilities');
      if (!response.ok) throw new Error();
      capabilities = await response.json();
      if (capabilities.local_base_url && preferences.base_url === defaults.base_url) el('url').value = capabilities.local_base_url;
    } catch { el('results').textContent = 'No se pudo cargar la configuración del servidor. Recarga para volver a intentar.'; }
    refresh();
    await loadModels();
  }
  window.inferenceUI = {initialize, payload, ready};
})();
