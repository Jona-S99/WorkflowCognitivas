(() => {
  'use strict';
  const $ = id => document.getElementById(`classification-${id}`);
  const state = {variables: [], cases: [], selected: new Set(), page: 1, editing: null, busy: false, saving: false, reload: false, documentKey: null};
  const base = () => `/api/projects/${encodeURIComponent(window.projectId)}`;
  const path = suffix => `${base()}/classification${suffix}`;
  const node = (tag, text, className) => {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = text;
    if (className) element.className = className;
    return element;
  };
  function status(message, error = false) {
    $('status').textContent = message;
    $('status').className = error ? 'text-danger' : 'text-muted';
  }
  async function request(url, options = {}, confirmLoss = false) {
    const response = await fetch(url, options);
    const data = await response.json();
    if (!response.ok) {
      if (confirmLoss && data.detail?.requires_confirmation && window.confirm(data.detail.message)) {
        if (options.body) options.body = JSON.stringify({...JSON.parse(options.body), confirm_loss: true});
        else url += '&confirm_loss=true';
        return request(url, options);
      }
      const detail = data.detail;
      throw new Error(typeof detail === 'string' ? detail : detail?.message || (Array.isArray(detail) ? detail.map(d => d.msg).join(' ') : 'No se pudo guardar. Intenta nuevamente.'));
    }
    return data;
  }
  const json = (method, data) => ({method, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data)});

  async function load() {
    if (state.busy || state.saving) { state.reload = true; return; }
    state.busy = true;
    $('refresh').disabled = true;
    try {
      const data = await request(path(''));
      state.variables = data.variables;
      state.cases = data.cases;
      const ids = new Set(state.cases.map(c => c.id));
      for (const id of state.selected) if (!ids.has(id)) state.selected.delete(id);
      status('');
      render();
    } catch (error) { status(error.message, true); }
    finally {
      state.busy = false; $('refresh').disabled = false;
      if (state.reload) { state.reload = false; load(); }
    }
  }
  function valueInput(variable, value, label) {
    const input = node(variable.kind === 'select' ? 'select' : 'input');
    input.className = variable.kind === 'select' ? 'form-select form-select-sm' : 'form-control form-control-sm';
    input.setAttribute('aria-label', label);
    if (variable.kind === 'select') {
      const blank = node('option', 'Sin completar'); blank.value = ''; input.append(blank);
      for (const option of variable.options) { const item = node('option', option); item.value = option; input.append(item); }
    } else {
      input.type = variable.kind === 'number' ? 'number' : 'text';
      if (variable.kind === 'number') input.step = 'any';
      else input.maxLength = 2000;
      input.placeholder = 'Sin completar';
    }
    input.value = value ?? '';
    return input;
  }
  function readInput(input, variable) {
    if (!input.reportValidity()) throw new Error('Revisa el valor ingresado.');
    if (input.value.trim() === '') return null;
    if (variable.kind !== 'number') return input.value;
    const value = Number(input.value);
    if (!Number.isFinite(value)) throw new Error('Escribe un número válido.');
    return value;
  }
  function progress() {
    const complete = state.cases.filter(c => state.variables.every(v => c.values[v.id] !== undefined && c.values[v.id] !== null)).length;
    $('progress').textContent = state.variables.length ? `${complete} de ${state.cases.length} casos con clasificación completa` : 'Aún no has definido variables.';
  }
  function selectedStatus() {
    $('bulk').hidden = !state.selected.size || !state.variables.length;
    $('selected').textContent = `${state.selected.size} casos seleccionados`;
  }
  async function save(variable, ids, value) {
    state.saving = true;
    const controls = [...$('panel').querySelectorAll('button:not(:disabled), input:not(:disabled), select:not(:disabled)')];
    controls.forEach(control => { control.disabled = true; });
    try {
      await request(path(`/variables/${variable.id}/values`), json('PUT', {document_ids: ids, version: variable.version, value}));
      const selected = new Set(ids);
      for (const c of state.cases) if (selected.has(c.id)) {
        if (value === null) delete c.values[variable.id];
        else c.values[variable.id] = value;
      }
      progress();
      status(ids.length === 1 ? 'Clasificación guardada.' : `Clasificación guardada en ${ids.length} casos.`);
    } finally {
      state.saving = false;
      controls.forEach(control => { control.disabled = false; });
      if (state.reload) { state.reload = false; load(); }
    }
  }
  function renderBulkInput() {
    const variable = state.variables.find(v => v.id === $('bulk-variable').value);
    $('bulk-input').replaceChildren();
    if (variable) $('bulk-input').append(valueInput(variable, null, `Valor de ${variable.name} para los casos seleccionados`));
  }
  function render() {
    $('variables').replaceChildren();
    for (const variable of state.variables) {
      const group = node('div', undefined, 'classification-variable');
      group.append(node('span', variable.name));
      const edit = node('button', 'Editar', 'btn btn-sm btn-link'); edit.type = 'button';
      edit.setAttribute('aria-label', `Editar variable ${variable.name}`); edit.onclick = () => editVariable(variable);
      const remove = node('button', 'Eliminar', 'btn btn-sm btn-link text-danger'); remove.type = 'button';
      remove.setAttribute('aria-label', `Eliminar variable ${variable.name}`);
      remove.onclick = async () => {
        if (!window.confirm(`¿Eliminar la variable «${variable.name}»?`)) return;
        remove.disabled = true;
        try { await request(path(`/variables/${variable.id}?version=${variable.version}`), {method: 'DELETE'}, true); await load(); }
        catch (error) { status(error.message, true); }
        finally { remove.disabled = false; }
      };
      group.append(edit, remove); $('variables').append(group);
    }
    const previous = $('bulk-variable').value;
    $('bulk-variable').replaceChildren();
    for (const variable of state.variables) { const option = node('option', variable.name); option.value = variable.id; $('bulk-variable').append(option); }
    if (state.variables.some(v => v.id === previous)) $('bulk-variable').value = previous;
    renderBulkInput(); selectedStatus(); progress(); renderTable();
  }
  function renderTable() {
    const head = node('tr');
    const selectHeader = node('th'); selectHeader.scope = 'col';
    const all = node('input'); all.type = 'checkbox'; all.className = 'form-check-input';
    all.setAttribute('aria-label', 'Seleccionar casos de esta página'); selectHeader.append(all);
    const caseHeader = node('th', 'Caso'); caseHeader.scope = 'col'; head.append(selectHeader, caseHeader);
    for (const v of state.variables) { const th = node('th', v.name); th.scope = 'col'; head.append(th); }
    $('head').replaceChildren(head); $('body').replaceChildren();
    const query = $('search').value.trim().toLocaleLowerCase();
    const cases = state.cases.filter(c => c.name.toLocaleLowerCase().includes(query));
    const pages = Math.max(1, Math.ceil(cases.length / 20)); state.page = Math.min(state.page, pages);
    const visible = cases.slice((state.page - 1) * 20, state.page * 20);
    const updateAll = () => {
      all.checked = visible.length > 0 && visible.every(c => state.selected.has(c.id));
      all.indeterminate = !all.checked && visible.some(c => state.selected.has(c.id));
    };
    all.disabled = !visible.length;
    all.onchange = () => { for (const c of visible) { if (all.checked) state.selected.add(c.id); else state.selected.delete(c.id); } renderTable(); selectedStatus(); };
    updateAll();
    for (const c of visible) {
      const tr = node('tr'); const td = node('td'); const check = node('input');
      check.type = 'checkbox'; check.className = 'form-check-input'; check.checked = state.selected.has(c.id);
      check.setAttribute('aria-label', `Seleccionar caso ${c.name}`);
      check.onchange = () => { if (check.checked) state.selected.add(c.id); else state.selected.delete(c.id); updateAll(); selectedStatus(); };
      td.append(check); const caseName = node('th', c.name); caseName.scope = 'row'; tr.append(td, caseName);
      for (const v of state.variables) {
        const cell = node('td'); const input = valueInput(v, c.values[v.id], `${v.name} de ${c.name}`);
        input.onchange = async () => {
          try { const value = readInput(input, v); await save(v, [c.id], value); input.removeAttribute('aria-invalid'); }
          catch (error) { input.value = c.values[v.id] ?? ''; input.setAttribute('aria-invalid', 'true'); status(error.message, true); }
          finally { input.disabled = false; }
        };
        cell.append(input); tr.append(cell);
      }
      $('body').append(tr);
    }
    if (!visible.length) { const tr = node('tr'); const td = node('td', query ? 'No hay coincidencias.' : 'Carga transcripciones para completar la clasificación de los casos.'); td.colSpan = 2 + state.variables.length; tr.append(td); $('body').append(tr); }
    $('page').textContent = `Página ${state.page} de ${pages} · ${cases.length} casos`;
    $('prev').disabled = state.page === 1; $('next').disabled = state.page === pages;
  }
  function editVariable(variable = null) {
    state.editing = variable;
    $('variable-title').textContent = variable ? 'Editar variable' : 'Agregar variable';
    $('variable-name').value = variable?.name || '';
    $('variable-kind').value = variable?.kind || 'select';
    $('variable-options').value = variable?.options.join('\n') || '';
    $('options-field').hidden = $('variable-kind').value !== 'select';
    $('variable-options').required = $('variable-kind').value === 'select';
    $('variable-error').textContent = '';
    $('variable-dialog').showModal();
  }
  $('variable-form').onsubmit = async event => {
    event.preventDefault(); $('variable-save').disabled = true;
    try {
      const payload = {name: $('variable-name').value, kind: $('variable-kind').value, options: $('variable-options').value.split('\n').filter(x => x.trim()), version: state.editing?.version};
      await request(path(`/variables${state.editing ? `/${state.editing.id}` : ''}`), json(state.editing ? 'PATCH' : 'POST', payload), true);
      $('variable-dialog').close(); await load();
    } catch (error) { $('variable-error').textContent = error.message; }
    finally { $('variable-save').disabled = false; }
  };
  $('variable-kind').onchange = () => { $('options-field').hidden = $('variable-kind').value !== 'select'; $('variable-options').required = $('variable-kind').value === 'select'; };
  $('variable-cancel').onclick = () => $('variable-dialog').close();
  $('add').onclick = () => editVariable();
  $('refresh').onclick = load;
  $('panel').addEventListener('toggle', () => { if ($('panel').open) load(); });
  $('search').oninput = () => { state.page = 1; renderTable(); };
  $('prev').onclick = () => { state.page--; renderTable(); };
  $('next').onclick = () => { state.page++; renderTable(); };
  $('bulk-variable').onchange = renderBulkInput;
  $('clear-selection').onclick = () => { state.selected.clear(); renderTable(); selectedStatus(); };
  $('apply').onclick = async () => {
    const variable = state.variables.find(v => v.id === $('bulk-variable').value);
    if (!variable || !state.selected.size) return;
    $('apply').disabled = true;
    try {
      const value = readInput($('bulk-input').firstElementChild, variable);
      if (!window.confirm(`¿${value === null ? 'Vaciar' : 'Actualizar'} «${variable.name}» en ${state.selected.size} casos seleccionados?`)) return;
      await save(variable, [...state.selected], value); renderTable();
    } catch (error) { status(error.message, true); }
    finally { $('apply').disabled = false; }
  };
  let exportData = null;
  function renderPreview() {
    const selected = [...$('export-options').querySelectorAll('input:checked')].map(input => input.value);
    $('export-preview').replaceChildren(); let missing = 0;
    for (const v of exportData.variables.filter(v => selected.includes(v.id))) {
      const value = exportData.preview.values[v.id]; if (value === undefined || value === null) missing++;
      const row = node('tr'); row.append(node('td', `clasificacion:${v.name}`), node('td', value ?? 'Sin completar')); $('export-preview').append(row);
    }
    $('export-status').textContent = `${exportData.preview.name} · ${exportData.preview.rows} filas. ${missing ? `${missing} variables sin completar se exportarán vacías.` : ''}`;
    $('export-download').disabled = !selected.length;
  }
  async function openExport(downloadUrl) {
    $('export-options').replaceChildren(); $('export-preview').replaceChildren();
    $('export-status').textContent = 'Cargando vista previa…'; $('export-download').disabled = true;
    $('export-dialog').showModal();
    try {
      const resultBase = downloadUrl.replace(/\/download$/, '');
      const [data, preview] = await Promise.all([request(path('')), request(`${resultBase}/classification-preview`)]);
      exportData = {variables: data.variables, preview, resultBase};
      for (const v of data.variables) {
        const label = node('label', undefined, 'classification-export-option'); const input = node('input');
        input.type = 'checkbox'; input.value = v.id; input.checked = true; input.onchange = renderPreview;
        label.append(input, document.createTextNode(v.name)); $('export-options').append(label);
      }
      renderPreview();
      if (!data.variables.length) $('export-status').textContent = 'Agrega variables de clasificación al proyecto para incluirlas en la exportación.';
    } catch (error) { $('export-status').textContent = error.message; }
  }
  $('export-cancel').onclick = () => $('export-dialog').close();
  $('export-download').onclick = async () => {
    $('export-download').disabled = true;
    try {
      const params = new URLSearchParams();
      for (const input of $('export-options').querySelectorAll('input:checked')) params.append('variable_ids', input.value);
      const response = await fetch(`${exportData.resultBase}/classification-export?${params}`);
      if (!response.ok) throw new Error('No se pudo exportar. Cierra y vuelve a abrir la vista previa para actualizar las variables.');
      const url = URL.createObjectURL(await response.blob()); const a = node('a');
      a.href = url; a.download = 'matriz_clasificada.xlsx'; document.body.append(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      $('export-status').textContent = 'Excel descargado con la clasificación actual.';
    } catch (error) { $('export-status').textContent = error.message; }
    finally { $('export-download').disabled = false; }
  };
  window.classificationUI = {
    documentsChanged(documents) {
      const key = documents.map(d => d.id).sort().join(',');
      if (state.documentKey !== key) { state.documentKey = key; if ($('panel').open) load(); }
    },
    exportButton(url) {
      const button = node('button', 'Exportar con clasificación', 'btn btn-sm btn-outline-secondary ms-2');
      button.type = 'button'; button.onclick = () => openExport(url); return button;
    },
  };
})();
