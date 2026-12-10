"""Both coding scopes from saved project settings through agents and XLSX output."""
import copy
import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from pydantic import ValidationError

from app import database
from app.api import runtime
from app.codebook import coding_schema, default_catalog, validate_rows
from app.coding_policy import resolve_policy
from app.inference import InferenceError
from app.workflow import agentic_workflow
from app.workflow.pydantic_models import MatrizVaciadoRaw
from test_inference import ROW, REVIEW
from test_storage import StorageFixture


class PolicyValidationTests(unittest.TestCase):
    def test_both_scopes_validate_exact_labels_and_required_codes(self):
        catalog = default_catalog()
        schemas = [coding_schema(catalog, {'code_probes': value}) for value in (False, True)]
        for flag in (False, True):
            for kind in ('evaluada', 'sondeo'):
                for code in ('', ROW['codigo'], 'Código inventado'):
                    row = {**ROW, 'tipo': kind, 'codigo': code}
                    valid = (code == ROW['codigo']) if kind == 'evaluada' or flag else code == ''
                    with self.subTest(flag=flag, kind=kind, code=code):
                        if valid:
                            schemas[flag].model_validate({'filas': [row]})
                            validate_rows([row], catalog, policy={'code_probes': flag})
                        else:
                            with self.assertRaises(ValueError):
                                schemas[flag].model_validate({'filas': [row]})
                            with self.assertRaises(ValueError):
                                validate_rows([row], catalog, policy={'code_probes': flag})
        # Creating an all-questions schema must not modify the shared default schema.
        with self.assertRaises(ValidationError):
            MatrizVaciadoRaw(filas=[{**ROW, 'tipo': 'sondeo'}])
        self.assertNotIn('coding_policy', schemas[True].model_json_schema()['properties'])

    def test_policy_rejects_typos_and_nonboolean_values(self):
        for value in ({'code_probe': True}, {'code_probes': 'false'}, {'code_probes': 1}):
            with self.assertRaises(ValidationError):
                resolve_policy(value)


class PolicyStorageTests(StorageFixture):
    def project(self, project_id=None):
        return self.client.get('/api/projects/' + (project_id or self.a)).json()['project']

    def set_policy(self, flag):
        return self.client.patch('/api/projects/' + self.a, json={'coding_policy': {'code_probes': flag}})

    def test_project_policy_is_isolated_partial_and_blocks_edits_during_run(self):
        self.assertEqual(self.project()['coding_policy'], {'code_probes': False})
        self.client.patch('/api/projects/' + self.a, json={'context': 'Contexto conservado'})
        self.assertEqual(self.set_policy(True).status_code, 200)
        self.client.patch('/api/projects/' + self.a, json={'context': 'Contexto actualizado'})
        self.assertEqual(self.project()['coding_policy'], {'code_probes': True})
        self.assertEqual(self.project()['context'], 'Contexto actualizado')
        self.assertEqual(self.project(self.b)['coding_policy'], {'code_probes': False})
        self.assertEqual(self.client.patch('/api/projects/' + self.a, json={'coding_policy': {'code_probes': 'yes'}}).status_code, 422)
        self.seed(self.a)
        job_id, _ = self.start(self.a)
        self.assertEqual(self.set_policy(False).status_code, 409)
        self.assertTrue(self.project()['coding_policy']['code_probes'])
        with self.Session() as db:
            self.assertTrue(db.get(database.Execution, job_id).inputs['coding_policy']['code_probes'])

    def test_existing_database_migrates_once_and_legacy_history_uses_old_scope(self):
        self.client.patch('/api/projects/' + self.a, json={'context': 'Estudio anterior'})
        with self.engine.begin() as connection:
            connection.exec_driver_sql('ALTER TABLE projects DROP COLUMN coding_policy')
        database.init_database()
        database.init_database()
        self.assertEqual(self.project()['context'], 'Estudio anterior')
        self.assertEqual(self.project()['coding_policy'], {'code_probes': False})
        self.set_policy(True)
        with self.Session.begin() as db:
            db.add(database.Execution(id='legacy', project_id=self.a, context='', snapshot={}, inputs={}))
        history = self.client.get(f'/api/projects/{self.a}/executions').json()['executions']
        self.assertEqual(history[0]['coding_policy'], {'code_probes': False})

    def test_request_scope_is_captured_instead_of_stale_project_settings(self):
        self.seed(self.a)
        inference = {'mode': 'local', **{f'{stage}_model': 'synthetic' for stage in ('extraction', 'coding', 'review')}}
        with patch('app.api.routes.workflow.threading.Thread'):
            response = self.client.post('/workflow/start', json={
                'project_id': self.a, 'contexto_estudio': 'Estudio',
                'coding_policy': {'code_probes': True}, 'inference': inference,
            }).json()
        self.assertTrue(response['success'], response)
        with self.Session() as db:
            self.assertEqual(db.get(database.Execution, response['job_id']).inputs['coding_policy'], {'code_probes': True})
        self.assertTrue(self.project()['coding_policy']['code_probes'])

    def test_both_scopes_reach_agents_results_and_excel_using_execution_snapshot(self):
        for flag in (False, True):
            with self.subTest(code_probes=flag):
                project_id = self.a if not flag else self.b
                self.client.patch('/api/projects/' + project_id, json={'coding_policy': {'code_probes': flag}})
                original_name = 'Entrevista María - caso 01.pdf' if not flag else 'Entrevista José - caso 02.docx'
                self.upload(project_id, name=original_name)
                self.upload(project_id, 'csv', b'evaluadas;sondeos\nP1;S1\n;S2\n')
                job_id, args = self.start(project_id)
                # Even a later direct DB edit must not change an execution's frozen scope.
                with self.Session.begin() as db:
                    db.get(database.Project, project_id).coding_policy = {'code_probes': not flag}
                source = [dict(fila_ref=f'tabla_1_fila_{index}', pregunta=f'{item}. Pregunta', transcripcion='Respuesta')
                          for index, item in enumerate(('P1', 'S1', 'S2'), 2)]
                stages = []
                def generate(stage, prompt, schema, context):
                    stages.append(stage)
                    self.assertIn(resolve_policy({'code_probes': flag}).instructions, prompt)
                    if stage == 'review':
                        return schema.model_validate(REVIEW)
                    ids = ('P1', 'S1') if "'id': 'P1'" in prompt else ('S2',)
                    rows = [{**ROW, 'id': item, 'tipo': 'evaluada' if item == 'P1' else 'sondeo',
                             'codigo': ROW['codigo'] if item == 'P1' or flag else ''} for item in ids]
                    return schema.model_validate({'filas': rows})
                with patch('app.api.runtime.test_inference', return_value={'success': True}), \
                     patch('app.workflow.convert_docling.convertir_documento_estructurado', return_value=('# Entrevista', source)), \
                     patch('app.workflow.sub_agent.generate_structured', side_effect=generate), redirect_stdout(io.StringIO()):
                    runtime.run_workflow_job(*args)
                self.assertEqual(stages.count('coding'), 2)
                self.assertEqual(stages.count('review'), 2)
                with self.Session() as db:
                    job = db.get(database.Execution, job_id)
                    self.assertEqual(job.snapshot['status'], 'completed', job.snapshot)
                results = self.client.get(f'/api/projects/{project_id}/executions/{job_id}/results').json()['results']
                rows = results[0]['rows']
                self.assertEqual([(r['id'], r['tipo']) for r in rows], [('P1', 'evaluada'), ('S1', 'sondeo'), ('S2', 'sondeo')])
                for row in rows:
                    coded = flag or row['tipo'] == 'evaluada'
                    self.assertEqual(row['codigo'], ROW['codigo'] if coded else '')
                    self.assertEqual(row['macrocategoria'], 'Otros' if coded else '')
                download = self.client.get(results[0]['download_url'])
                self.assertEqual(download.status_code, 200)
                # Verify actual exported probe cells, in addition to the stored JSON.
                with ZipFile(io.BytesIO(download.content)) as archive:
                    ns = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
                    strings = [''.join(item.itertext()) for item in ET.fromstring(archive.read('xl/sharedStrings.xml'))]
                    sheet = ET.fromstring(archive.read('xl/worksheets/sheet1.xml'))
                    cells = {cell.attrib['r']: strings[int(cell.find('s:v', ns).text)]
                             for cell in sheet.findall('.//s:c[@t="s"]', ns)}
                    self.assertEqual(cells['A1'], 'nombre_archivo')
                    for row_number in range(2, 5):
                        self.assertEqual(cells[f'A{row_number}'], original_name)
                    self.assertEqual(cells['B3'], 'S1')
                    self.assertEqual(cells.get('E3', ''), ROW['codigo'] if flag else '')
                    self.assertEqual(cells.get('P3', ''), 'Otros' if flag else '')
                history = self.client.get(f'/api/projects/{project_id}/executions').json()['executions']
                self.assertEqual(history[0]['coding_policy'], {'code_probes': flag})
                # Export validation rejects a mismatched macro under either scope.
                corrupt = copy.deepcopy(rows)
                corrupt[1]['macrocategoria'] = 'Categoría ajena'
                with self.assertRaises(InferenceError):
                    agentic_workflow.exportar_matriz_xlsx({'codebook': default_catalog(), 'coding_policy': {'code_probes': flag}, 'revision_matriz': {'rows': corrupt}})
