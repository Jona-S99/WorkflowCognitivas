"""Classification belongs to a case across executions, not to generated rows."""
import io
import zipfile
from xml.etree import ElementTree as ET

from sqlalchemy import select

from app import database
from test_storage import StorageFixture


class ClassificationTests(StorageFixture):
    def setUp(self):
        super().setUp()
        self.upload(self.a, contents=b'case-one', name='Uno.pdf')
        self.upload(self.a, contents=b'case-two', name='Dos.pdf')
        self.url = f'/api/projects/{self.a}/classification'
        self.cases = self.client.get(self.url).json()['cases']

    def variable(self, name='NSE', kind='select', options=None):
        response = self.client.post(self.url + '/variables', json={'name': name, 'kind': kind, 'options': options if options is not None else ['Bajo', 'Medio']})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def values(self, variable, value, ids=None, version=None):
        return self.client.put(self.url + f'/variables/{variable["id"]}/values', json={
            'version': version or variable['version'], 'value': value,
            'document_ids': ids or [c['id'] for c in self.cases]})

    def test_add_variables_after_cases_and_keep_them_after_restart(self):
        variable = self.variable()
        self.assertTrue(all(c['values'] == {} for c in self.client.get(self.url).json()['cases']))
        self.assertEqual(self.values(variable, 'Bajo').status_code, 200)
        extra = self.variable('Tipo de pauta', options=['A', 'B'])
        database.init_database()
        data = self.client.get(self.url).json()
        self.assertEqual([v['name'] for v in data['variables']], ['NSE', 'Tipo de pauta'])
        self.assertTrue(all(c['values'] == {variable['id']: 'Bajo'} for c in data['cases']))
        self.assertEqual(self.values(extra, 'A').status_code, 200)
        self.assertEqual(self.client.get(f'/api/projects/{self.b}/classification').json(), {'variables': [], 'cases': []})

    def test_strict_types_blank_vs_zero_and_atomic_scope_validation(self):
        number = self.variable('Edad', 'number')
        for value in [True, '18', 'NaN', 10 ** 400]:
            self.assertEqual(self.values(number, value).status_code, 422)
        self.assertEqual(self.values(number, 0).status_code, 200)
        self.assertTrue(all(c['values'][number['id']] == 0 for c in self.client.get(self.url).json()['cases']))
        self.assertEqual(self.values(number, None).status_code, 200)
        self.assertTrue(all(c['values'] == {} for c in self.client.get(self.url).json()['cases']))
        ids = [self.cases[0]['id'], 'another-project-or-removed-case']
        self.assertEqual(self.values(number, 20, ids).status_code, 404)
        self.assertTrue(all(c['values'] == {} for c in self.client.get(self.url).json()['cases']))
        variable = self.variable()
        self.assertEqual(self.values(variable, 'Alto').status_code, 422)
        self.assertEqual(self.values(variable, 12).status_code, 422)
        foreign = self.client.put(f'/api/projects/{self.b}/classification/variables/{variable["id"]}/values', json={'document_ids': ids, 'value': 'Bajo', 'version': 1})
        self.assertEqual(foreign.status_code, 404)

    def test_schema_edits_require_confirmation_and_reject_stale_writes(self):
        variable = self.variable()
        self.values(variable, 'Bajo')
        url = self.url + f'/variables/{variable["id"]}'
        payload = {'name': 'Nivel socioeconómico', 'kind': 'select', 'options': ['Bajo', 'Medio', 'Alto'], 'version': 1}
        self.assertEqual(self.client.patch(url, json=payload).status_code, 200)
        self.assertEqual(self.values(variable, 'Medio').status_code, 409)
        payload.update(version=2, kind='number')
        denied = self.client.patch(url, json=payload)
        self.assertEqual(denied.status_code, 409)
        self.assertTrue(denied.json()['detail']['requires_confirmation'])
        payload['confirm_loss'] = True
        updated = self.client.patch(url, json=payload).json()
        self.assertEqual(updated['version'], 3)
        self.assertTrue(all(c['values'] == {} for c in self.client.get(self.url).json()['cases']))
        self.values(updated, 23)
        self.assertEqual(self.client.delete(url, params={'version': 3}).status_code, 409)
        self.assertEqual(self.client.delete(url, params={'version': 3, 'confirm_loss': True}).status_code, 200)
        with self.Session() as db:
            self.assertEqual(list(db.scalars(select(database.ClassificationValue))), [])

    def test_invalid_duplicate_names_and_options(self):
        self.variable()
        for payload in [
            {'name': ' nse ', 'kind': 'text'}, {'name': ' ', 'kind': 'text'},
            {'name': 'Edad', 'kind': 'select', 'options': ['Bajo', 'bajo']},
            {'name': 'Edad', 'kind': 'select', 'options': []},
        ]:
            self.assertEqual(self.client.post(self.url + '/variables', json=payload).status_code, 422)

    def seed_result(self, result_id, job_id):
        with self.Session.begin() as db:
            doc = db.get(database.Document, self.cases[0]['id'])
            db.add(database.Execution(id=job_id, project_id=self.a, context='', snapshot={}, inputs={'documents': [{'id': doc.id, 'name': doc.name, 'original_name': doc.original_name}]}))
            db.flush()
            original = self.root / f'{result_id}.xlsx'
            original.write_bytes(b'original-workbook')
            db.add(database.Result(id=result_id, execution_id=job_id, document_name=doc.name, rows=[{'id': 'P1', 'codigo': 'C1'}, {'id': 'P2', 'codigo': 'C2'}], export_path=str(original)))
        return original

    def read_matrix(self, content):
        ns = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            shared = ET.fromstring(archive.read('xl/sharedStrings.xml'))
            strings = [''.join(si.itertext()) for si in shared]
            sheet = ET.fromstring(archive.read('xl/worksheets/sheet1.xml'))
            rows = []
            for row in sheet.findall('.//m:sheetData/m:row', ns):
                values = {}
                for cell in row.findall('m:c', ns):
                    value = cell.findtext('m:v', default='', namespaces=ns)
                    values[cell.attrib['r']] = strings[int(value)] if cell.attrib.get('t') == 's' else value
                    self.assertIsNone(cell.find('m:f', ns), 'User text must never become a formula')
                rows.append(values)
            return rows

    def test_exports_repeat_typed_values_preserve_original_and_survive_recoding_and_retirement(self):
        number = self.variable('Edad', 'number')
        text = self.variable('Nota', 'text')
        self.values(number, 0)
        self.values(text, '=HYPERLINK("https://example.org")')
        original = self.seed_result('result-one', 'job-one')
        self.seed_result('result-two', 'job-two')
        for result_id in ['result-one', 'result-two']:
            url = f'/api/projects/{self.a}/results/{result_id}'
            preview = self.client.get(url + '/classification-preview').json()
            self.assertEqual(preview['case_id'], self.cases[0]['id'])
            response = self.client.get(url + '/classification-export', params=[('variable_ids', number['id']), ('variable_ids', text['id'])])
            self.assertEqual(response.status_code, 200, response.text if response.status_code != 200 else '')
            rows = self.read_matrix(response.content)
            self.assertEqual(rows[0]['E1'], 'clasificacion:Edad')
            self.assertEqual(rows[1]['E2'], '0')
            self.assertEqual(rows[2]['E3'], '0')
            self.assertEqual(rows[1]['F2'], '=HYPERLINK("https://example.org")')
        self.assertEqual(original.read_bytes(), b'original-workbook')
        with self.Session() as db:
            doc = db.get(database.Document, self.cases[0]['id'])
            name = doc.name
        self.client.delete('/upload/document/' + name, params={'project': self.a})
        preview = self.client.get(f'/api/projects/{self.a}/results/result-one/classification-preview').json()
        self.assertEqual(preview['values'][number['id']], 0)
        self.assertEqual(self.client.get(f'/api/projects/{self.b}/results/result-one/classification-export', params={'variable_ids': number['id']}).status_code, 404)
        self.assertEqual(self.client.delete(f'/api/projects/{self.a}').status_code, 200)
        with self.Session() as db:
            self.assertEqual(list(db.scalars(select(database.ClassificationVariable))), [])
            self.assertEqual(list(db.scalars(select(database.ClassificationValue))), [])
