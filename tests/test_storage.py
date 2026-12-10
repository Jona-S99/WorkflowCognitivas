"""Persistence contracts with a real temporary SQLite database and disk files."""
import copy
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app import database
from app.api import runtime
from app.inference import ServerSettings
from app.main import app


class StorageFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.engine = create_engine('sqlite:///' + str(self.root / 'test.sqlite3'), connect_args={'check_same_thread': False})
        event.listen(self.engine, 'connect', database.configure_sqlite)
        self.addCleanup(self.engine.dispose)
        self.Session = sessionmaker(self.engine, expire_on_commit=False)
        for name, value in [('engine', self.engine), ('Session', self.Session), ('DATA_DIR', self.root)]:
            p = patch.object(database, name, value)
            p.start()
            self.addCleanup(p.stop)
        (self.root / '.legacy-imported').touch()
        self.saved_state = copy.deepcopy(runtime.WORKFLOW_STATE)
        runtime.WORKFLOW_STATE.update(project_id=None, running=False, job_id=None, files=[], logs=[])
        self.addCleanup(lambda: runtime.WORKFLOW_STATE.update(self.saved_state))
        self.client = TestClient(app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        app.state.inference_settings = ServerSettings()
        self.a = self.create('Proyecto A')
        self.b = self.create('Proyecto B')

    def create(self, name):
        r = self.client.post('/api/projects', json={'name': name})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()['project']['id']

    def upload(self, project, kind='document', contents=b'synthetic-pdf', name=None):
        name = name or ('interview.pdf' if kind == 'document' else 'guide.csv')
        return self.client.post('/upload/' + kind, params={'project': project}, files={'file': (name, contents)})

    def seed(self, project):
        self.assertTrue(self.upload(project).json()['success'])
        self.assertTrue(self.upload(project, 'csv', b'id,question\n1,Test').json()['success'])

    def start(self, project):
        with patch('app.api.routes.workflow.threading.Thread') as thread:
            response = self.client.post('/workflow/start', json={'project_id': project, 'contexto_estudio': 'Contexto persistido', 'inference': {'mode': 'local', 'authentication': 'api_key', **{f'{stage}_model': 'synthetic' for stage in ('extraction', 'coding', 'review')}}, 'api_key': 'never-store-this-key'})
        self.assertTrue(response.json()['success'], response.text)
        return response.json()['job_id'], thread.call_args.kwargs['args']


class StorageTests(StorageFixture):
    def test_home_summary_uses_latest_execution_and_live_state(self):
        summary = self.client.get('/api/projects/summary').json()
        self.assertEqual(summary['total'], 2)
        self.assertEqual(summary['counts']['pending'], 2)
        with self.Session.begin() as db:
            db.add(database.Execution(id='old', project_id=self.a, context='',
                snapshot={'status': 'failed'}, created_at='2026-01-01'))
            db.add(database.Execution(id='new', project_id=self.a, context='',
                snapshot={'status': 'completed'}, created_at='2026-02-01'))
            db.add(database.Execution(id='attention', project_id=self.b, context='',
                snapshot={'status': 'completed_with_errors'}, created_at='2026-02-01'))
        summary = self.client.get('/api/projects/summary').json()
        self.assertEqual(summary['counts'], dict(pending=0, running=0, completed=1, attention=1))
        runtime.WORKFLOW_STATE.update(project_id=self.a, job_id='new', running=True, status='running')
        summary = self.client.get('/api/projects/summary').json()
        self.assertEqual(summary['counts']['running'], 1)
        self.assertEqual(summary['counts']['completed'], 0)
        self.assertEqual(summary['active'], [{'id': self.a, 'name': 'Proyecto A'}])
        runtime.WORKFLOW_STATE.update(running=False, status='completed')
        self.client.delete('/api/projects/' + self.b)
        summary = self.client.get('/api/projects/summary').json()
        self.assertEqual(summary['total'], 1)
        self.assertEqual(summary['counts']['attention'], 0)
        self.client.delete('/api/projects/' + self.a)
        self.assertEqual(self.client.get('/api/projects/summary').json()['total'], 0)

    def test_projects_context_files_and_history_survive_new_client(self):
        self.seed(self.a)
        self.client.patch('/api/projects/' + self.a, json={'context': 'Objetivo del estudio'})
        with TestClient(app) as fresh:
            self.assertEqual(fresh.get('/api/projects/' + self.a).json()['project']['context'], 'Objetivo del estudio')
            self.assertEqual(len(fresh.get('/upload/state', params={'project': self.a}).json()['documents']), 1)
            self.assertEqual(fresh.get('/upload/state', params={'project': self.b}).json()['documents'], [])
            self.assertEqual(len(fresh.get('/api/projects').json()['projects']), 2)
            self.assertEqual(fresh.get('/config', params={'project': 'missing'}, follow_redirects=False).status_code, 303)

    def test_project_scoped_hashes_csv_replacement_and_validation(self):
        first = self.upload(self.a).json()
        self.assertTrue(first['success'])
        self.assertTrue(self.upload(self.a).json()['duplicate'])
        self.assertTrue(self.upload(self.b).json()['success'])
        self.upload(self.a, 'csv', b'old')
        self.upload(self.b, 'csv', b'other-project')
        r = self.upload(self.a, 'csv', b'new').json()
        self.assertEqual(r['replaced_count'], 1)
        self.assertEqual(self.upload(self.a, 'csv', b'').status_code, 400)
        with self.Session() as db:
            files = list(db.scalars(select(database.Document).where(database.Document.kind == 'csv')))
            self.assertEqual(len(files), 2)
            self.assertEqual({Path(f.path).read_bytes() for f in files}, {b'new', b'other-project'})
        self.assertEqual(self.upload('missing').status_code, 404)
        self.assertEqual(self.client.get('/upload/state').status_code, 422)
        self.assertEqual(self.upload(self.a, name='bad.txt').status_code, 400)
        self.assertEqual(self.client.post('/api/projects', json={'name': '   '}).status_code, 422)

    def test_execution_saves_results_downloads_and_keeps_secrets_in_memory(self):
        self.seed(self.a)
        job_id, args = self.start(self.a)
        from app.workflow.agentic_workflow import workflow_app
        rows = [{'id': 'P1', 'codigo': 'Correcto'}]
        def invoke(state, context):
            self.assertEqual(context._credential.get_secret_value(), 'never-store-this-key')
            self.assertEqual(state['csv_text'], 'id,question\n1,Test')
            self.assertIn(self.a, state['document_path'])
            export = Path(state['output_dir']) / (Path(state['document_path']).stem + '.xlsx')
            export.write_bytes(b'export-test')
            return {'md_text': '# Entrevista', 'revision_matriz': {'rows': rows}}
        with patch('app.api.runtime.test_inference', return_value={'success': True}), patch.object(workflow_app, 'invoke', side_effect=invoke), redirect_stdout(io.StringIO()):
            runtime.run_workflow_job(*args)
        with self.Session() as db:
            job = db.get(database.Execution, job_id)
            self.assertEqual(job.snapshot['status'], 'completed')
            self.assertEqual(job.inputs['documents'][0]['hash'], __import__('hashlib').sha256(b'synthetic-pdf').hexdigest())
            self.assertEqual(db.scalar(select(database.Document).where(database.Document.kind == 'document')).markdown, '# Entrevista')
        with TestClient(app) as fresh:
            history = fresh.get(f'/api/projects/{self.a}/executions')
            self.assertNotIn('never-store-this-key', history.text)
            self.assertEqual(history.json()['executions'][0]['status'], 'completed')
            result = fresh.get(f'/api/projects/{self.a}/executions/{job_id}/results').json()['results'][0]
            self.assertEqual(result['rows'], rows)
            self.assertEqual(fresh.get(result['download_url']).content, b'export-test')
            self.assertEqual(fresh.get(f'/api/projects/{self.b}/results/{result["id"]}/download').status_code, 404)
            self.assertEqual(fresh.get(f'/api/projects/{self.b}/executions/{job_id}/results').status_code, 404)
        with self.engine.connect() as connection:
            dump = '\n'.join(connection.connection.driver_connection.iterdump())
            self.assertNotIn('never-store-this-key', dump)

    def test_restart_marks_inflight_job_interrupted_and_preserves_completed_results(self):
        self.seed(self.a)
        job_id, _ = self.start(self.a)
        with self.Session.begin() as db:
            job = db.get(database.Execution, job_id)
            state = dict(job.snapshot)
            state['files'] = [{'name': 'done', 'status': 'completed'}, {'name': 'pending', 'status': 'processing'}]
            job.snapshot = state
        database.init_database()
        with self.Session() as db:
            state = db.get(database.Execution, job_id).snapshot
        self.assertFalse(state['running'])
        self.assertEqual(state['status'], 'interrupted')
        self.assertEqual(state['summary']['completed'], 1)
        self.assertEqual(state['summary']['errors'], 1)
        self.assertEqual(state['summary']['processing'], 0)
        self.assertEqual(self.client.get('/workflow/status', params={'project': self.b}).json()['status'], 'idle')

    def test_mutations_blocked_during_job_and_history_survives_removal(self):
        self.seed(self.a)
        _, _ = self.start(self.a)
        self.assertEqual(self.upload(self.a, contents=b'new').status_code, 409)
        self.assertEqual(self.client.delete('/upload/documents', params={'project': self.a}).status_code, 409)
        self.assertEqual(self.client.delete('/api/projects/' + self.a).status_code, 409)
        self.assertTrue(self.upload(self.b).json()['success'])
        runtime.WORKFLOW_STATE['running'] = False
        self.client.delete('/upload/documents', params={'project': self.a})
        with self.Session() as db:
            job = db.scalar(select(database.Execution))
            self.assertTrue(job.inputs['documents'])
            root = database.project_dirs(self.a)[0]
            self.assertTrue((root / job.inputs['documents'][0]['name']).exists())
        self.assertTrue(self.client.delete('/api/projects/' + self.a).json()['success'])
        self.assertEqual(self.client.get('/api/projects/' + self.a).status_code, 404)
        self.assertEqual(len(self.client.get('/api/projects').json()['projects']), 1)

    def test_project_deletion_removes_all_related_records_and_files_only_for_target(self):
        self.seed(self.a)
        self.seed(self.b)
        a_root = database.project_dirs(self.a)[0].parent
        b_root = database.project_dirs(self.b)[0].parent
        with self.Session.begin() as db:
            for project in (self.a, self.b):
                db.add(database.Execution(id=project + '-job', project_id=project, context='context', snapshot={'logs': [{'message': 'test'}]}, inputs={}))
            db.flush()
            for project in (self.a, self.b):
                export = database.project_dirs(project)[3] / 'matrix.xlsx'
                export.write_bytes(b'export')
                db.add(database.Result(execution_id=project + '-job', document_name='test.pdf', rows=[{'codigo': 'test'}], markdown='# Test', export_path=str(export)))
        # Removed inputs no longer have DB metadata, but must also disappear.
        (a_root / 'csv' / 'replaced.csv').write_text('old')
        self.client.delete('/upload/documents', params={'project': self.a})
        response = self.client.delete('/api/projects/' + self.a)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(a_root.exists())
        self.assertTrue(b_root.exists())
        with self.Session() as db:
            self.assertIsNone(db.get(database.Project, self.a))
            self.assertIsNone(db.get(database.Execution, self.a + '-job'))
            self.assertEqual([d.project_id for d in db.scalars(select(database.Document))], [self.b, self.b])
            results = list(db.scalars(select(database.Result)))
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].execution_id, self.b + '-job')
            self.assertTrue(Path(results[0].export_path).exists())
        self.assertEqual(self.client.delete('/api/projects/' + self.a).status_code, 404)

    def test_project_deletion_rolls_back_database_if_file_cleanup_fails(self):
        self.seed(self.a)
        with patch('app.api.routes.projects.shutil.rmtree', side_effect=PermissionError('denied')):
            response = self.client.delete('/api/projects/' + self.a)
        self.assertEqual(response.status_code, 500)
        with self.Session() as db:
            self.assertIsNotNone(db.get(database.Project, self.a))
            self.assertEqual(len(list(db.scalars(select(database.Document)))), 2)
        self.assertTrue(self.client.delete('/api/projects/' + self.a).json()['success'])

    def test_initialization_repeats_and_foreign_keys_are_enforced(self):
        database.init_database()
        database.init_database()
        with self.engine.connect() as connection:
            tables = set(connection.scalars(text("SELECT name FROM sqlite_master WHERE type='table'")))
            self.assertEqual(tables, {'projects', 'documents', 'executions', 'results', 'classification_variables', 'classification_values'})
            self.assertEqual(connection.scalar(text('PRAGMA foreign_keys')), 1)
        with self.assertRaises(IntegrityError), self.Session.begin() as db:
            db.add(database.Execution(id='orphan', project_id='missing', context='', snapshot={}, inputs={}))

    def test_legacy_import_is_idempotent_and_preserves_sources(self):
        import os
        previous = Path.cwd()
        try:
            os.chdir(self.root)
            folder = Path('app/docs/transcripciones')
            folder.mkdir(parents=True)
            source = folder / 'old.pdf'
            source.write_bytes(b'old-content')
            md = Path('app/docs/markdown')
            md.mkdir(parents=True)
            (md / 'old.md').write_text('# Old')
            (self.root / '.legacy-imported').unlink()
            database.import_legacy_files()
            database.import_legacy_files()
            with self.Session() as db:
                files = list(db.scalars(select(database.Document).where(database.Document.project_id == 'legacy-import')))
                self.assertEqual(len(files), 1)
                self.assertEqual(files[0].markdown, '# Old')
                self.assertEqual(Path(files[0].path).read_bytes(), source.read_bytes())
            self.assertTrue(source.exists())
        finally:
            os.chdir(previous)

class ProgressiveCodingTests(StorageFixture):
    def state(self, project=None):
        return self.client.get('/upload/state', params={'project': project or self.a}).json()

    def request_start(self, **kwargs):
        with patch('app.api.routes.workflow.threading.Thread'):
            return self.client.post('/workflow/start', json={
                'project_id': self.a, 'contexto_estudio': 'Estudio', 'inference': {'mode': 'local', 'authentication': 'api_key', **{f'{stage}_model': 'synthetic' for stage in ('extraction', 'coding', 'review')}}, 'api_key': 'test-only', **kwargs}).json()

    def finish(self, job_id, fail_ids=()):
        with self.Session.begin() as db:
            job = db.get(database.Execution, job_id)
            files = []
            for doc in job.inputs['documents']:
                failed = doc['id'] in fail_ids
                files.append({**doc, 'status': 'error' if failed else 'completed', 'error': 'Fallo simulado' if failed else None})
                if not failed:
                    export = self.root / (job_id + doc['id'] + '.xlsx')
                    export.write_bytes(b'matrix')
                    db.add(database.Result(execution_id=job_id, document_name=doc['name'], rows=[], markdown='', export_path=str(export)))
            snapshot = {**job.snapshot, 'running': False, 'status': 'completed_with_errors' if fail_ids else 'completed', 'files': files}
            job.snapshot = snapshot
            runtime.WORKFLOW_STATE.update(snapshot)

    def test_three_then_two_and_manual_recode_keeps_previous_download(self):
        self.upload(self.a, 'csv', b'id,question\n1,Q')
        for i in range(3):
            self.upload(self.a, contents=f'first-{i}'.encode())
        first = self.request_start()['job_id']
        self.finish(first)
        self.assertEqual(self.state()['counts'], {'pending': 0, 'completed': 3})
        self.assertFalse(self.request_start()['success'])
        for i in range(2):
            self.upload(self.a, contents=f'new-{i}'.encode())
        self.assertEqual(self.state()['counts'], {'pending': 2, 'completed': 3})
        self.assertEqual(self.client.get('/api/projects/summary').json()['counts']['pending'], 2)
        with self.Session() as db:
            self.assertEqual(len(list(db.scalars(select(database.Execution)))), 1)
        completed = next(d for d in self.state()['documents'] if d['status'] == 'completed')
        self.assertFalse(self.request_start(mode='selected', document_ids=[completed['id'], 'foreign-or-missing'])['success'])
        second = self.request_start()['job_id']
        with self.Session() as db:
            self.assertEqual(len(db.get(database.Execution, second).inputs['documents']), 2)
        self.finish(second)
        self.assertEqual(self.state()['counts'], {'pending': 0, 'completed': 5})
        doc = self.state()['documents'][0]
        old_url = doc['download_url']
        self.upload(self.a, 'csv', b'updated guide')
        self.assertEqual(self.state()['counts']['pending'], 0)
        third = self.request_start(mode='selected', document_ids=[doc['id']])['job_id']
        self.finish(third, [doc['id']])
        state = self.state()
        self.assertEqual(state['counts'], {'pending': 1, 'completed': 4})
        failed = next(d for d in state['documents'] if d['id'] == doc['id'])
        self.assertEqual(failed['download_url'], old_url)
        self.assertEqual(self.client.get(old_url).content, b'matrix')
        retry = self.request_start()['job_id']
        self.finish(retry)
        self.assertEqual(self.state()['counts'], {'pending': 0, 'completed': 5})

    def test_invalid_selection_and_concurrent_start_do_not_create_jobs(self):
        self.seed(self.a)
        self.seed(self.b)
        own = self.state()['documents'][0]['id']
        other = self.state(self.b)['documents'][0]['id']
        for ids in ([], [own], [other], ['missing']):
            self.assertFalse(self.request_start(mode='selected', document_ids=ids)['success'])
        with self.Session() as db:
            self.assertEqual(len(list(db.scalars(select(database.Execution)))), 0)
        first = self.request_start()
        self.assertTrue(first['success'])
        self.assertFalse(self.request_start()['success'])
        with self.Session() as db:
            self.assertEqual(len(list(db.scalars(select(database.Execution)))), 1)

    def test_legacy_success_survives_interruption_and_failed_recode_is_pending(self):
        self.seed(self.a)
        doc = self.state()['documents'][0]
        with self.Session.begin() as db:
            db.add(database.Execution(id='legacy-success', project_id=self.a, context='', inputs={'documents': [{'name': doc['name']}]}, snapshot={'running': True, 'files': [{'name': doc['name'], 'status': 'processing'}]}))
            db.flush()
            db.add(database.Result(execution_id='legacy-success', document_name=doc['name'], rows=[], markdown='', export_path='/tmp/legacy.xlsx'))
        database.init_database()
        self.assertEqual(self.state()['counts'], {'pending': 0, 'completed': 1})
        job = self.request_start(mode='selected', document_ids=[doc['id']])['job_id']
        runtime.WORKFLOW_STATE.update(project_id=None, job_id=None, running=False)
        database.init_database()
        self.assertEqual(self.state()['documents'][0]['status'], 'error')
        self.assertIsNotNone(self.state()['documents'][0]['download_url'])
        self.assertTrue(self.request_start()['success'])
