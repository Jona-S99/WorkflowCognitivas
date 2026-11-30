(() => {
  'use strict';
  const projectId = new URLSearchParams(window.location.search).get('project');
  window.projectId = projectId;
  window.projectSession = (async () => {
    if (!projectId) { window.location.replace('/projects'); return null; }
    const response = await fetch(`/api/projects/${encodeURIComponent(projectId)}`);
    if (response.status === 404) { window.location.replace('/projects'); return null; }
    if (!response.ok) throw new Error('No se pudo recuperar el proyecto. Recarga la página.');
    const {project} = await response.json();
    document.getElementById('coding-project-name').textContent = project.name;
    document.title = `${project.name} - Codificación`;
    document.getElementById('study-context').value = project.context;
    return project;
  })();
})();
