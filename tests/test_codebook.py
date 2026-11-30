"""Strict CSV, inference integrity and isolated persistent codebook contracts."""
import copy
import csv
import io
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.codebook import (CatalogError, default_catalog, template_bytes, parse_catalog,
                          coding_schema, prompt_book, validate_rows)
from app.inference import InferenceError
from app.workflow.pydantic_models import MatrizVaciadoRaw
import test_storage as storage_fixture
from test_inference import ROW, GROUP


class CatalogTests(unittest.TestCase):
    def test_defaults_and_template_roundtrip(self):
        catalog = default_catalog()
        self.assertEqual(len(catalog), 27)
        self.assertEqual(len({r['codigo'] for r in catalog}), 27)
        self.assertEqual(parse_catalog(template_bytes()), catalog)
        # Golden digest pins every original label, definition, correspondence and order.
        import hashlib
        self.assertEqual(hashlib.sha256(json.dumps(catalog, ensure_ascii=False, sort_keys=True).encode()).hexdigest(),
                         '0afb397923e2962dfb61cd132a1b9ea64c85865eaed487d38153de20418e4222')

    def test_encodings_delimiters_quotes_extras_and_blanks(self):
        catalog = [{'codigo': 'Código: válido', 'definicion': 'Acentos, "sí";\ny más', 'macrocategoria': 'Área'}]
        for delimiter in ',;':
            for bom in ('', '\ufeff'):
                out = io.StringIO(newline='')
                writer = csv.writer(out, delimiter=delimiter)
                writer.writerow([' codigo ', 'definicion', 'macrocategoria', 'extra'])
                writer.writerow(['  Código: válido ', catalog[0]['definicion'], ' Área ', 'ignorar'])
                writer.writerow(['', '', '', ''])
                self.assertEqual(parse_catalog((bom + out.getvalue()).encode()), catalog)

    def test_invalid_csv_reports_columns_and_physical_rows(self):
        cases = [
            ('codigo,definicion\na,b', 1, 'macrocategoria'),
            ('codigo,definicion,macrocategoria,codigo\na,b,c,d', 1, 'codigo'),
            ('codigo,definicion,macrocategoria\nUno,b,c\n UNO ,d,e', 3, 'codigo'),
            ('codigo,definicion,macrocategoria\na,,c', 2, 'definicion'),
            ('codigo,definicion,macrocategoria\na,b', 2, 'macrocategoria'),
            ('codigo,definicion,macrocategoria\n\n,,', 2, 'codigo'),
        ]
        for content, row, column in cases:
            with self.subTest(content=content), self.assertRaises(CatalogError) as cm:
                parse_catalog(content.encode())
            self.assertTrue(any(e['row'] == row and e['column'] == column for e in cm.exception.errors))
        with self.assertRaises(CatalogError):
            parse_catalog(b'\xff')
        with self.assertRaises(CatalogError):
            parse_catalog(b'codigo,definicion,macrocategoria\n"unterminated')

    def test_dynamic_schema_and_type_rules(self):
        catalog = [{'codigo': 'Etiqueta: exacta', 'definicion': 'Definición', 'macrocategoria': 'SECRETO SOLO PYTHON'}]
        schema = coding_schema(catalog)
        self.assertIn('Etiqueta: exacta', json.dumps(schema.model_json_schema()))
        self.assertNotIn('SECRETO SOLO PYTHON', prompt_book(catalog))
        for code in ['Etiqueta: exacta', '', 'desconocido', 'Etiqueta: exacta: explicación']:
            for kind in ['evaluada', 'sondeo']:
                row = {**ROW, 'tipo': kind, 'codigo': code}
                if (kind == 'evaluada' and code == 'Etiqueta: exacta') or (kind == 'sondeo' and code == ''):
                    validate_rows([row], catalog)
                    schema.model_validate({'filas': [row]})
                else:
                    with self.assertRaises(ValueError):
                        schema.model_validate({'filas': [row]})
                    with self.assertRaises(ValueError):
                        validate_rows([row], catalog)

    def test_coding_corrections_and_exhaustion(self):
        from app.workflow.sub_agent import codificacion_cognitivas
        from pydantic import BaseModel
        class Response(BaseModel):
            filas: list[dict]
        state = dict(codebook=default_catalog(), bloque=GROUP, intentos=0, contexto_estudio_sub='', comentarios_revision='')
        good = Response(filas=[ROW])
        bad = Response(filas=[{**ROW, 'codigo': 'Pregunta vaga: explicación'}])
        with patch('app.workflow.sub_agent.generate_structured', side_effect=[bad, bad, good]) as generate:
            result = codificacion_cognitivas(state, SimpleNamespace(context=None))
            self.assertEqual(result['intentos'], 1)
            self.assertEqual(generate.call_count, 3)
            self.assertIn('Error de validación', generate.call_args.args[1])
        with patch('app.workflow.sub_agent.generate_structured', return_value=bad) as generate:
            with self.assertRaisesRegex(InferenceError, 'dos correcciones'):
                codificacion_cognitivas(state, SimpleNamespace(context=None))
            self.assertEqual(generate.call_count, 3)

    def test_join_exact_order_and_many_to_one(self):
        from app.workflow.agentic_workflow import agregar_macrocategoria
        catalog = [{'codigo': 'Con: dos puntos', 'definicion': 'Texto', 'macrocategoria': 'Personalizada'}]
        rows = [{**ROW, 'id': 'z', 'codigo': 'Con: dos puntos'}, {**ROW, 'id': 'a', 'codigo': '', 'tipo': 'sondeo'}, {**ROW, 'id': 'z', 'codigo': 'Con: dos puntos'}]
        state = {'codebook': catalog, 'revision_matriz': {'rows': rows}}
        result = agregar_macrocategoria(state)['revision_matriz']['rows']
        self.assertEqual([r['id'] for r in result], ['z', 'a', 'z'])
        self.assertEqual([r['macrocategoria'] for r in result], ['Personalizada', '', 'Personalizada'])
        for code in ['', 'Con', 'Con: dos puntos: extra']:
            with self.assertRaisesRegex(InferenceError, 'integridad'):
                agregar_macrocategoria({**state, 'revision_matriz': {'rows': [{**ROW, 'codigo': code}]}})
        with self.assertRaises(Exception):
            agregar_macrocategoria({**state, 'codebook': catalog * 2})


class CodebookStorageTests(storage_fixture.StorageFixture):
    def url(self, project=None):
        return f'/api/projects/{project or self.a}/codebook'

    def put_book(self, content=None):
        return self.client.post(self.url(), files={'file': ('mi_libro.csv', content or template_bytes())})

    def test_modes_replacement_isolation_and_snapshot(self):
        initial = self.client.get(self.url()).json()
        self.assertEqual(initial['mode'], 'default')
        self.assertTrue(initial['ready'])
        self.assertEqual(self.client.get('/api/codebooks/template').content, template_bytes())
        self.client.patch(self.url(), json={'mode': 'custom'})
        self.assertFalse(self.client.get(self.url()).json()['ready'])
        self.seed(self.a)
        response = self.client.post('/workflow/start', json={'project_id': self.a, 'contexto_estudio': 'Test', 'inference': {'mode': 'local'}})
        self.assertFalse(response.json()['success'])
        active = self.put_book().json()
        self.assertEqual(active['mode'], 'custom')
        self.assertEqual(active['custom']['codes'], 27)
        self.assertIsNone(self.client.get(self.url(self.b)).json()['custom'])
        invalid = self.put_book(b'codigo,definicion,macrocategoria\na,,c')
        self.assertEqual(invalid.status_code, 422)
        self.assertEqual(invalid.json()['message'], 'No se reemplazó el libro activo')
        self.assertEqual(self.client.get(self.url()).json(), {k: v for k, v in active.items() if k != 'message'})
        self.client.patch(self.url(), json={'mode': 'default'})
        self.assertEqual(self.client.get(self.url()).json()['custom'], active['custom'])
        self.client.patch(self.url(), json={'mode': 'custom'})
        job_id, args = self.start(self.a)
        from app import database
        from app.api import runtime
        with database.Session() as db:
            old = copy.deepcopy(db.get(database.Execution, job_id).inputs['codebook'])
        self.assertEqual(old['catalog'], default_catalog())
        self.assertEqual(old['source'], 'custom')
        self.assertEqual(self.client.patch(self.url(), json={'mode': 'default'}).status_code, 409)
        self.assertEqual(self.put_book().status_code, 409)
        runtime.WORKFLOW_STATE['running'] = False
        self.put_book(b'codigo,definicion,macrocategoria\nNuevo,Texto,Macro')
        database.init_database()
        self.assertEqual(self.client.get(self.url()).json()['custom']['codes'], 1)
        with database.Session() as db:
            self.assertEqual(db.get(database.Execution, job_id).inputs['codebook'], old)
        history = self.client.get(f'/api/projects/{self.a}/executions').json()['executions']
        self.assertEqual(history[0]['codebook'], old)
        from app.workflow.agentic_workflow import workflow_app
        captured = []
        def invoke(state, **kwargs):
            captured.append(state['codebook'])
            return {'md_text': 'Transcripción simulada', 'revision_matriz': {'rows': []}}
        with patch('app.api.runtime.test_inference', return_value={'success': True}), patch.object(workflow_app, 'invoke', side_effect=invoke):
            runtime.run_workflow_job(*args)
        self.assertEqual(captured, [old['catalog']])

    def test_historical_books_are_not_inferred(self):
        from app import database
        with database.Session.begin() as db:
            db.add(database.Execution(id='old', project_id=self.a, context='', snapshot={}, inputs={}))
        history = self.client.get(f'/api/projects/{self.a}/executions').json()['executions']
        self.assertIsNone(history[0]['codebook'])

