let interviewDocuments = [];
let interviewTab = 'pending';
let interviewPage = 1;
const selectedInterviews = new Set();

function codingInterviewCount() {
  return interviewTab === 'completed' ? selectedInterviews.size
    : interviewDocuments.filter(d => d.status !== 'completed').length;
}

function changeInterviewTab(tab) {
  interviewTab = tab;
  interviewPage = 1;
  selectedInterviews.clear();
  renderInterviews();
  checkCanCode();
}

function renderInterviews() {
  for (const tab of ['pending', 'completed']) {
    const button = document.getElementById(`tab-${tab}`);
    const count = interviewDocuments.filter(d => (d.status === 'completed') === (tab === 'completed')).length;
    button.textContent = `${tab === 'pending' ? 'Pendientes' : 'Codificadas'} (${count})`;
    button.classList.toggle('active', tab === interviewTab);
    button.setAttribute('aria-selected', String(tab === interviewTab));
    button.tabIndex = tab === interviewTab ? 0 : -1;
    button.onkeydown = event => {
      if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) {
        event.preventDefault();
        const next = event.key === 'Home' ? 'pending' : event.key === 'End' ? 'completed' : interviewTab === 'pending' ? 'completed' : 'pending';
        changeInterviewTab(next);
        document.getElementById(`tab-${next}`).focus();
      }
    };
  }
  document.getElementById('interview-panel').setAttribute('aria-labelledby', `tab-${interviewTab}`);
  document.getElementById('recoding-hint').hidden = interviewTab !== 'completed';
  const query = document.getElementById('interview-search').value.trim().toLocaleLowerCase();
  const filtered = interviewDocuments.filter(d => (d.status === 'completed') === (interviewTab === 'completed') && (d.original_name || d.name).toLocaleLowerCase().includes(query));
  const pages = Math.max(1, Math.ceil(filtered.length / 20));
  interviewPage = Math.max(1, Math.min(pages, interviewPage));
  document.getElementById('interview-page').textContent = `Página ${interviewPage} de ${pages} · ${filtered.length} entrevistas`;
  document.getElementById('interview-prev').disabled = interviewPage === 1;
  document.getElementById('interview-next').disabled = interviewPage === pages;
  document.getElementById('interview-empty').textContent = filtered.length ? '' : query ? 'No hay coincidencias.' : interviewTab === 'pending' ? 'No hay entrevistas pendientes. Puedes cargar nuevas entrevistas.' : 'Aún no hay entrevistas codificadas.';
  const list = document.getElementById('interview-list');
  list.replaceChildren();
  for (const doc of filtered.slice((interviewPage - 1) * 20, interviewPage * 20)) {
    const item = document.createElement('div');
    item.className = 'upload-file-item';
    const row = document.createElement('div');
    row.className = 'd-flex align-items-start gap-2';
    if (interviewTab === 'completed') {
      const checkbox = document.createElement('input');
      checkbox.type = 'checkbox';
      checkbox.className = 'form-check-input';
      checkbox.setAttribute('aria-label', `Seleccionar ${doc.original_name || doc.name}`);
      checkbox.checked = selectedInterviews.has(doc.id);
      checkbox.disabled = workflowRunning;
      checkbox.onchange = () => {
        if (checkbox.checked) selectedInterviews.add(doc.id);
        else selectedInterviews.delete(doc.id);
        checkCanCode();
      };
      row.append(checkbox);
    }
    const content = document.createElement('div');
    content.className = 'flex-grow-1 min-width-0';
    const name = document.createElement('p');
    name.className = 'fw-bold mb-1 upload-file-name';
    name.textContent = doc.original_name || doc.name;
    const state = document.createElement('p');
    state.className = 'small mb-1';
    state.textContent = {pending: 'Sin codificar', processing: 'En curso', completed: 'Codificada', error: 'Error'}[doc.status];
    content.append(name, state);
    if (doc.error) {
      const error = document.createElement('p');
      error.className = 'small text-danger mb-1 interview-error';
      error.textContent = doc.error;
      content.append(error);
    }
    if (doc.download_url) {
      const date = document.createElement('p');
      date.className = 'small text-muted mb-1';
      date.textContent = `Última codificación exitosa: ${doc.last_success_at}`;
      const link = document.createElement('a');
      link.href = doc.download_url;
      link.textContent = 'Descargar último resultado válido';
      content.append(date, link);
      if (typeof window !== 'undefined' && window.classificationUI) {
        content.append(window.classificationUI.exportButton(doc.download_url));
      }
    }
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'btn btn-sm btn-outline-danger';
    remove.textContent = 'Retirar';
    remove.setAttribute('aria-label', `Retirar ${doc.original_name || doc.name}`);
    remove.disabled = workflowRunning;
    remove.onclick = () => deleteUploadedDocument(encodeURIComponent(doc.name));
    row.append(content, remove);
    item.append(row);
    list.append(item);
  }
}
