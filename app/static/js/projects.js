(() => {
  'use strict';

  const projects = [];
  const form = document.getElementById('project-form');
  const nameInput = document.getElementById('project-name');
  const description = document.getElementById('project-description');
  const nameError = document.getElementById('project-name-error');
  const sort = document.getElementById('project-sort');
  const list = document.getElementById('project-list');
  const empty = document.getElementById('projects-empty');
  const feedback = document.getElementById('project-feedback');
  const counter = document.getElementById('description-count');
  const dateFormat = new Intl.DateTimeFormat('es-CL', {
    day: '2-digit', month: '2-digit', year: 'numeric',
  });

  async function api(url, options) {
    const response = await fetch(url, options);
    const result = await response.json();
    if (!response.ok || !result.success) throw new Error(result.detail || 'No se pudo guardar el cambio.');
    return result;
  }

  async function loadProjects() {
    feedback.textContent = 'Cargando proyectos…';
    try {
      const result = await api('/api/projects');
      projects.splice(0, projects.length, ...result.projects.map(p => ({...p, createdAt: new Date(p.createdAt)})));
      renderProjects();
      feedback.textContent = '';
    } catch {
      feedback.textContent = 'No se pudieron cargar los proyectos. Recarga la página para volver a intentar.';
      empty.hidden = true;
    }
  }

  const deleteDialog = document.getElementById('delete-project-dialog');
  const cancelDelete = document.getElementById('cancel-project-delete');
  const deleteError = document.getElementById('delete-project-error');
  let pendingDelete = null;
  let deleteTrigger = null;

  cancelDelete.addEventListener('click', () => deleteDialog.close());
  deleteDialog.addEventListener('close', () => {
    pendingDelete = null;
    if (deleteTrigger?.isConnected) deleteTrigger.focus();
    deleteTrigger = null;
  });
  document.getElementById('confirm-project-delete').addEventListener('click', async () => {
    if (!pendingDelete) return;
    const project = pendingDelete;
    const remaining = projects.filter(entry => entry.id !== project.id);
    try {
      await api(`/api/projects/${encodeURIComponent(project.id)}`, {method: 'DELETE'});
    } catch {
      deleteError.hidden = false;
      return;
    }
    projects.splice(0, projects.length, ...remaining);
    deleteDialog.close();
    renderProjects();
    feedback.textContent = `Proyecto «${project.name}» eliminado definitivamente.`;
    (list.querySelector('.project-row-link') || nameInput).focus();
  });

  function renderProjects() {
    const ordered = [...projects].sort((a, b) => {
      if (sort.value === 'name') return a.name.localeCompare(b.name, 'es');
      return sort.value === 'oldest' ? a.createdAt - b.createdAt : b.createdAt - a.createdAt;
    });
    const fragment = document.createDocumentFragment();
    ordered.forEach(project => {
      const item = document.getElementById('project-template').content.cloneNode(true);
      item.querySelector('.project-name').textContent = project.name;
      const openLink = item.querySelector('.project-row-link');
      openLink.href = `/config?project=${encodeURIComponent(project.id)}`;
      openLink.setAttribute('aria-label', `Abrir proyecto: ${project.name}`);
      item.querySelector('.project-description').textContent = project.description || 'Sin descripción.';
      const time = item.querySelector('time');
      time.dateTime = project.createdAt.toISOString();
      time.textContent = dateFormat.format(project.createdAt);
      const deleteButton = item.querySelector('.project-delete');
      deleteButton.setAttribute('aria-label', `Eliminar proyecto ${project.name}`);
      deleteButton.addEventListener('click', () => {
        pendingDelete = project;
        deleteTrigger = deleteButton;
        document.getElementById('delete-project-name').textContent = project.name;
        deleteError.hidden = true;
        deleteDialog.showModal();
        cancelDelete.focus();
      });
      fragment.append(item);
    });
    list.replaceChildren(fragment);
    list.hidden = projects.length === 0;
    empty.hidden = projects.length > 0;
    document.getElementById('project-count').textContent = String(projects.length);
  }

  form.addEventListener('submit', async event => {
    event.preventDefault();
    const name = nameInput.value.trim();
    if (!name) {
      nameError.hidden = false;
      nameInput.setAttribute('aria-invalid', 'true');
      nameInput.focus();
      return;
    }
    let project;
    const submit = form.querySelector('[type="submit"]');
    submit.disabled = true;
    try {
      const result = await api('/api/projects', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({name, description: description.value.trim()})});
      project = {...result.project, createdAt: new Date(result.project.createdAt)};
    } catch {
      feedback.textContent = 'No se pudo guardar el proyecto. Revisa la conexión e inténtalo de nuevo.';
      return;
    } finally { submit.disabled = false; }
    projects.push(project);
    renderProjects();
    form.reset();
    counter.textContent = '0 / 300';
    nameError.hidden = true;
    nameInput.removeAttribute('aria-invalid');
    feedback.textContent = `Proyecto «${name}» creado. Selecciónalo para comenzar la codificación.`;
    nameInput.focus();
  });

  nameInput.addEventListener('input', () => {
    nameError.hidden = true;
    nameInput.removeAttribute('aria-invalid');
  });
  description.addEventListener('input', () => {
    counter.textContent = `${description.value.length} / 300`;
  });
  document.getElementById('focus-project-name').addEventListener('click', () => nameInput.focus());
  sort.addEventListener('change', renderProjects);
  loadProjects();
})();
