(() => {
  let state = null, busy = false, running = false;
  const get = id => document.getElementById(`codebook-${id}`);
  const endpoint = () => `/api/projects/${encodeURIComponent(window.projectId)}/codebook`;
  function message(text, error = false) {
    get('message').textContent = text;
    get('message').className = `form-text ${error ? 'text-danger' : ''}`;
  }
  function render() {
    get('controls').disabled = busy || running || !state;
    get('settings').setAttribute('aria-busy', String(busy));
    if (!state) return;
    document.querySelectorAll('[name="codebook-mode"]').forEach(radio => { radio.checked = radio.value === state.mode; });
    get('upload').hidden = state.mode !== 'custom';
    get('template').hidden = state.mode !== 'custom';
    const book = state.mode === 'custom' ? state.custom : state.default;
    get('summary').textContent = book ? `${book.name} · ${book.codes} códigos · ${book.macrocategories} macrocategorías` : 'No hay un libro personalizado activo.';
    get('preview').hidden = !book;
    get('rows').replaceChildren();
    for (const row of book?.catalog || []) {
      const tr = document.createElement('tr');
      for (const key of ['codigo', 'definicion', 'macrocategoria']) {
        const td = document.createElement('td'); td.textContent = row[key]; tr.append(td);
      }
      get('rows').append(tr);
    }
  }
  async function request(options, success) {
    busy = true; render(); checkCanCode();
    message(options?.method === 'POST' ? 'Validando libro de códigos…' : 'Guardando selección…');
    try {
      const response = await fetch(endpoint(), options);
      const result = await response.json();
      if (!response.ok || !result.success) {
        const errors = (result.errors || []).map(e => `${e.row ? 'Fila ' + e.row : 'Archivo'}${e.column ? ', ' + e.column : ''}: ${e.message}`).join(' · ');
        throw new Error([result.message || result.detail || 'No se pudo guardar el libro.', errors].filter(Boolean).join('. '));
      }
      state = result;
      message(state.ready ? success : 'Carga un libro de códigos válido o selecciona el predeterminado para poder codificar.', !state.ready);
      get('retry').hidden = true;
    } catch (error) {
      message(error.message || 'No se pudo conectar. Intenta nuevamente.', true);
      get('retry').hidden = !!state;
    } finally {
      busy = false; render(); checkCanCode();
    }
  }
  window.codebookUI = {
    ready: () => !!state?.ready && !busy,
    lock(value) { running = value; get('controls').disabled = running || busy || !state; },
    load: () => request(undefined, 'Libro de códigos listo.')
  };
  document.addEventListener('DOMContentLoaded', () => {
    document.querySelectorAll('[name="codebook-mode"]').forEach(radio => radio.addEventListener('change', () => {
      return request({method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({mode: radio.value})}, 'Selección guardada.');
    }));
    get('file').addEventListener('change', () => {
      const file = get('file').files[0];
      if (!file || running || busy) return;
      const form = new FormData(); form.append('file', file);
      get('file').value = '';
      return request({method: 'POST', body: form}, 'Libro de códigos activado.');
    });
    get('retry').addEventListener('click', () => window.codebookUI.load());
  });
})();
