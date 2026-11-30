(() => {
  'use strict';
  const total = document.getElementById('home-project-total');
  const counts = document.getElementById('home-project-counts');
  const activity = document.getElementById('home-activity');
  const activityText = document.getElementById('home-activity-text');
  const error = document.getElementById('home-summary-error');
  let loading = false;

  async function refresh() {
    if (loading || document.hidden) return;
    loading = true;
    try {
      const response = await fetch('/api/projects/summary', {cache: 'no-store', signal: AbortSignal.timeout(10000)});
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (!data.success) throw new Error();
      total.textContent = `${data.total} ${data.total === 1 ? 'proyecto' : 'proyectos'}`;
      for (const [state, count] of Object.entries(data.counts)) {
        document.getElementById(`home-count-${state}`).textContent = count;
      }
      counts.hidden = data.total === 0;
      activity.hidden = false;
      activity.classList.toggle('is-running', data.counts.running > 0);
      activityText.textContent = data.active.length
        ? `En ejecución: ${data.active.map(project => project.name).join(', ')}`
        : data.total ? 'Sin procesos en ejecución.' : 'Crea tu primer proyecto para comenzar.';
      error.hidden = true;
    } catch {
      total.textContent = 'Estado no disponible';
      counts.hidden = true;
      activity.hidden = true;
      error.hidden = false;
    } finally {
      loading = false;
    }
  }
  document.getElementById('home-summary-retry').addEventListener('click', refresh);
  document.addEventListener('visibilitychange', refresh);
  refresh();
  window.setInterval(refresh, 5000);
})();
