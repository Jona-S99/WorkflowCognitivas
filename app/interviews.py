"""Project interview states derived from immutable execution history."""
from sqlalchemy import select
from app.database import Document, Execution, Result


def interview_states(db, project_id):
    documents = list(db.scalars(select(Document).where(Document.project_id == project_id, Document.kind == 'document').order_by(Document.modified_at.desc())))
    jobs = list(db.scalars(select(Execution).where(Execution.project_id == project_id).order_by(Execution.created_at.desc(), Execution.id.desc())))
    results = {}
    for result in db.scalars(select(Result).join(Execution).where(Execution.project_id == project_id)):
        results[(result.execution_id, result.document_name)] = result
    from app.api.runtime import WORKFLOW_STATE
    items = []
    for doc in documents:
        attempts = []
        for job in jobs:
            inputs = job.inputs.get('documents', [])
            matching = next((x for x in inputs if (x.get('id') == doc.id if x.get('id') else x.get('name') == doc.name) and (not x.get('hash') or x['hash'] == doc.sha256)), None)
            snapshot = WORKFLOW_STATE if WORKFLOW_STATE.get('job_id') == job.id and WORKFLOW_STATE.get('project_id') == project_id else job.snapshot
            file = next((x for x in snapshot.get('files', []) if x.get('name') == doc.name), None)
            result = results.get((job.id, doc.name))
            if matching or (not inputs and (file or result)):
                attempts.append((job, snapshot, file, result))
        successful = next((a for a in attempts if a[3] is not None), None)
        state, error = 'pending', None
        if attempts:
            job, snapshot, file, result = attempts[0]
            if result is not None:
                state = 'completed'
            elif snapshot.get('running'):
                state = 'processing'
            else:
                state, error = 'error', (file or {}).get('error') or 'La codificación no terminó. Vuelve a intentarlo.'
        items.append(dict(id=doc.id, name=doc.name, original_name=doc.original_name, size=doc.size,
                          modified_at=doc.modified_at, status=state, error=error,
                          last_success_at=(successful[1].get('finished_at') or successful[0].created_at) if successful else None,
                          download_url=f'/api/projects/{project_id}/results/{successful[3].id}/download' if successful else None))
    return items
