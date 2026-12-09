(() => {
  'use strict';
  let initialized = false, busy = false, failed = false, running = false;
  const get = id => document.getElementById(`coding-policy-${id}`);
  const payload = () => ({code_probes: get('scope').value === 'all'});

  function render() {
    get('controls').disabled = !initialized || busy || running;
    get('controls').setAttribute('aria-busy', String(busy));
    get('retry').disabled = busy || running;
    get('hint').textContent = payload().code_probes
      ? 'Evaluadas y sondeos reciben un código y su macrocategoría del libro. La opción se aplica a futuras codificaciones.'
      : 'Solo las evaluadas reciben código y macrocategoría. Los sondeos conservan comentarios, extractos y reflexión. La opción se aplica a futuras codificaciones.';
  }

  async function save() {
    if (!initialized || busy || running) return;
    busy = true; failed = false; render(); checkCanCode();
    get('status').textContent = 'Guardando selección…';
    get('status').className = 'form-text';
    get('retry').hidden = true;
    try {
      const response = await fetch(`/api/projects/${encodeURIComponent(window.projectId)}`, {
        method: 'PATCH', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({coding_policy: payload()}), keepalive: true,
      });
      const result = await response.json();
      if (!response.ok || !result.success) throw new Error();
      get('status').textContent = 'Selección guardada.';
    } catch {
      failed = true;
      get('status').textContent = 'No se pudo guardar la selección. Reintenta antes de codificar.';
      get('status').className = 'form-text text-danger';
      get('retry').hidden = false;
    } finally {
      busy = false; render(); checkCanCode();
    }
  }

  window.codingPolicyUI = {
    initialize(project) {
      get('scope').value = project.coding_policy?.code_probes ? 'all' : 'evaluated';
      initialized = true; render();
      get('scope').addEventListener('change', save);
      get('retry').addEventListener('click', save);
    },
    ready: () => initialized && !busy && !failed,
    payload,
    lock(value) { running = value; render(); },
  };
})();
