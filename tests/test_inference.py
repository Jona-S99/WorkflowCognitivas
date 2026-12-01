import contextlib
import copy
import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

import httpx
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langchain_core.tracers.context import collect_runs
from langgraph.runtime import Runtime
from pydantic import SecretStr, ValidationError

from app.inference import (InferenceConfig, InferenceContext, InferenceError,
                           ServerSettings, generate_structured, normalize_url,
                           resolve_context, list_local_models, test_inference as probe)
from app.workflow.pydantic_models import MatrizVaciadoRaw, RevisionCodificacion
from app.workflow.question_extraction import ReferenciaExtraccion

from app.codebook import default_catalog

GROUP = {"evaluadas": [{"id": "P1", "pregunta_evaluada": "Pregunta", "interaccion_textual": "Respuesta"}], "sondeos": []}
ROW = {"id": "P1", "tipo": "evaluada", "pregunta": "Pregunta", "codigo": "Responde correctamente", "comentario_pregunta": "Correcta", "extracto_1": "Respuesta", "extracto_2": "", "extracto_3": "", "reflexion_codigo": "Sin dificultad"}
REVIEW = {"score": 1.0, "revision": False, "comentarios_revision": "Correcto", "warning": False}
SAMPLES = {ReferenciaExtraccion: {"fila_ref": "tabla_1_fila_2", "estado": "asociada", "pauta_ref": "pauta_1"}, MatrizVaciadoRaw: {"filas": [ROW]}, RevisionCodificacion: REVIEW}


def local(**kwargs):
    return resolve_context(InferenceConfig(mode="local", **kwargs), None, ServerSettings())


class ModelCatalogTests(unittest.TestCase):
    def test_catalog_uses_selected_url_and_auth_without_redirects(self):
        original_client = httpx.Client
        def handle(request):
            self.assertEqual(str(request.url), 'http://localhost:8000/v1/models')
            self.assertEqual(request.headers['authorization'], 'Bearer catalog-secret')
            return httpx.Response(200, json={'data': [{'id':'qwen'}, {'id':'qwen'}, {'id':'llama'}, {'id':'catalog-secret'}, {'wrong':'entry'}]})
        class transport(original_client):
            def __init__(self, **kwargs):
                self_test.assertFalse(kwargs['follow_redirects'])
                self_test.assertFalse(kwargs['trust_env'])
                super().__init__(transport=httpx.MockTransport(handle), **kwargs)
        self_test = self
        context = resolve_context(InferenceConfig(authentication='api_key'), SecretStr('catalog-secret'), ServerSettings())
        with patch('app.inference.httpx.Client', transport):
            self.assertEqual(list_local_models(context), ['llama', 'qwen'])

    def test_catalog_errors_are_safe_and_empty_catalog_is_valid(self):
        original_client = httpx.Client
        for status, body in [(200, {'data': []}), (200, {'unexpected': []}), (401, {'secret':'private'}), (302, {})]:
            class transport(original_client):
                def __init__(self, **kwargs):
                    super().__init__(transport=httpx.MockTransport(lambda request: httpx.Response(status, json=body)), **kwargs)
            with patch('app.inference.httpx.Client', transport):
                if status == 200 and 'data' in body:
                    self.assertEqual(list_local_models(local()), [])
                else:
                    with self.assertRaises(InferenceError) as error:
                        list_local_models(local())
                    self.assertNotIn('private', str(error.exception))


class SettingsTests(unittest.TestCase):
    def test_environment_priority_and_empty_values(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / '.env'
            path.write_text('OPENAI_API_KEY=file-key\nLOCAL_LLM_API_KEY=local-key\nLOCAL_LLM_BASE_URL=http://localhost:8080/v1/\n')
            self.assertEqual(ServerSettings.load(path, {}).openai_key.get_secret_value(), 'file-key')
            settings = ServerSettings.load(path, {'OPENAI_API_KEY': 'process-key', 'LOCAL_LLM_API_KEY': ''})
            self.assertEqual(settings.openai_key.get_secret_value(), 'process-key')
            self.assertIsNone(settings.local_key)
            self.assertIsNone(ServerSettings.load(path, {'OPENAI_API_KEY': '  '}).openai_key)
            self.assertEqual(settings.local_url, 'http://localhost:8080/v1')

    def test_credentials_are_scoped_to_exact_destination(self):
        settings = ServerSettings(SecretStr('cloud-secret'), SecretStr('local-secret'), 'http://localhost:8080/v1')
        managed = resolve_context(InferenceConfig(mode='local', base_url='http://LOCALHOST:8080/v1/'), SecretStr('web-secret'), settings)
        self.assertEqual(managed._credential.get_secret_value(), 'local-secret')
        for destination in ['http://other:8080/v1', 'http://localhost:8080/v2', 'http://localhost:8081/v1']:
            config = InferenceConfig(mode='local', base_url=destination)
            self.assertIsNone(resolve_context(config, SecretStr('web-secret'), settings)._credential)
            with self.assertRaises(InferenceError):
                resolve_context(config.model_copy(update={'authentication': 'api_key'}), None, settings)
        first = resolve_context(InferenceConfig(mode='local', authentication='api_key'), SecretStr('alice'), settings)
        second = resolve_context(InferenceConfig(mode='local', authentication='api_key'), SecretStr('bob'), settings)
        self.assertEqual(first._credential.get_secret_value(), 'alice')
        self.assertEqual(second._credential.get_secret_value(), 'bob')
        self.assertNotIn('secret', json.dumps(settings.capabilities()))
        self.assertNotIn('secret', repr(settings))
        self.assertNotIn('alice', repr(first))
        self.assertEqual(copy.deepcopy(first), first)

    def test_openai_requires_own_key(self):
        with self.assertRaises(InferenceError):
            resolve_context(InferenceConfig(mode='openai'), None, ServerSettings(local_key=SecretStr('local')))
        cloud = resolve_context(InferenceConfig(mode='openai'), SecretStr('web'), ServerSettings())
        self.assertEqual(cloud._credential.get_secret_value(), 'web')
        self.assertIsNone(local()._credential)

    def test_validation_and_immutability(self):
        for url in ['file:///tmp/model', 'https://key:secret@host/v1', 'http://host/v1?key=secret', 'http://host:bad/v1']:
            with self.assertRaises((ValueError, ValidationError)):
                InferenceConfig(mode='local', base_url=url)
        for value in [0, -1, 257, 1.5, True]:
            with self.assertRaises(ValidationError):
                InferenceConfig(local_concurrency=value)
        ctx = local()
        with self.assertRaises(ValidationError):
            ctx.config.local_concurrency = 9
        with self.assertRaises(AttributeError):
            ctx.config = InferenceConfig()


class GenerationTests(unittest.TestCase):
    def fake_model(self, result):
        model = MagicMock()
        model.with_structured_output.return_value.invoke.return_value = result
        raw = (result or {}).get('raw')
        model.bind.return_value.invoke.return_value = AIMessage(
            content=json.dumps((result or {}).get('parsed')),
            response_metadata=getattr(raw, 'response_metadata', {}),
            additional_kwargs=getattr(raw, 'additional_kwargs', {}),
        )
        return model

    def test_all_stage_models_methods_and_schema_validation(self):
        for mode in ['local', 'openai']:
            ctx = resolve_context(InferenceConfig(mode=mode, extraction_model='extract', coding_model='code', review_model='review'), SecretStr('web'), ServerSettings())
            for stage, schema in zip(['extraction', 'coding', 'review'], SAMPLES):
                model = self.fake_model({'parsed': SAMPLES[schema], 'raw': AIMessage(content='{}')})
                with patch('app.inference.ChatOpenAI', return_value=model) as factory:
                    output = generate_structured(stage, 'synthetic', schema, ctx)
                self.assertIsInstance(output, schema)
                self.assertEqual(factory.call_args.kwargs['model'], {'extraction':'extract', 'coding':'code', 'review':'review'}[stage])
                self.assertEqual(factory.call_args.kwargs['max_retries'], 0)
                self.assertFalse(factory.call_args.kwargs['use_responses_api'])
                if mode == 'local':
                    self.assertEqual(model.bind.call_args.kwargs['response_format']['type'], 'json_schema')
                    model.with_structured_output.assert_not_called()
                else:
                    self.assertEqual(model.with_structured_output.call_args.kwargs['method'], 'function_calling')

    def test_invalid_truncated_and_refused_responses(self):
        for result in [
            {'parsed': None, 'parsing_error': Exception('secret')},
            {'parsed': {'score': 'invalid'}},
            {'parsed': REVIEW, 'raw': AIMessage(content='', response_metadata={'finish_reason': 'length'})},
            {'parsed': REVIEW, 'raw': AIMessage(content='', additional_kwargs={'refusal': 'secret'})},
        ]:
            with patch('app.inference.ChatOpenAI', return_value=self.fake_model(result)):
                with self.assertRaises(InferenceError) as raised:
                    generate_structured('review', 'test', RevisionCodificacion, local())
            self.assertNotIn('secret', str(raised.exception))

    def test_transport_retries_and_errors_sanitized(self):
        request = httpx.Request('POST', 'http://engine/v1/chat/completions')
        from openai import APIConnectionError, APIStatusError
        for status, expected in [(401, 1), (403, 1), (400, 1), (404, 1), (429, 3), (500, 3)]:
            error = APIStatusError('secret-body', response=httpx.Response(status, request=request), body={'key':'secret'})
            model = self.fake_model(None)
            model.bind.return_value.invoke.side_effect = error
            with patch('app.inference.ChatOpenAI', return_value=model), patch('app.inference.time.sleep'):
                with self.assertRaises(InferenceError) as raised:
                    generate_structured('review', 'test', RevisionCodificacion, local())
            self.assertEqual(model.bind.return_value.invoke.call_count, expected)
            self.assertNotIn('secret', str(raised.exception))
            self.assertIsNone(raised.exception.__cause__)
        model.bind.return_value.invoke.side_effect = [APIConnectionError(request=request), AIMessage(content=json.dumps(REVIEW))]
        with patch('app.inference.ChatOpenAI', return_value=model), patch('app.inference.time.sleep'):
            self.assertEqual(generate_structured('review', 'test', RevisionCodificacion, local()).score, 1)

    def test_real_langchain_wire_contract_and_no_auth_header(self):
        original_client = httpx.Client
        for mode, auth in [('local', False), ('local', True), ('openai', True)]:
            seen = []
            def handle(request):
                seen.append(request)
                if mode == 'openai':
                    message = {'role':'assistant', 'content': None, 'tool_calls':[{'id':'call_1', 'type':'function', 'function':{'name':'RevisionCodificacion', 'arguments':json.dumps(REVIEW)}}]}
                else:
                    message = {'role':'assistant', 'content':json.dumps(REVIEW)}
                return httpx.Response(200, json={'id':'chatcmpl-test','object':'chat.completion','created':1,'model':'test', 'choices':[{'index':0, 'finish_reason':'stop','message':message}]})
            class transport(original_client):
                def __init__(self, **kwargs):
                    super().__init__(transport=httpx.MockTransport(handle), **kwargs)
            ctx = resolve_context(InferenceConfig(mode=mode, authentication='api_key' if auth else 'none'), SecretStr('my-secret') if auth else None, ServerSettings())
            with patch('app.inference.httpx.Client', transport):
                self.assertEqual(generate_structured('review', 'test', RevisionCodificacion, ctx).score, 1)
            request = seen[0]
            body = json.loads(request.content)
            self.assertEqual(request.url.path, '/v1/chat/completions')
            self.assertEqual(request.url.host, 'api.openai.com' if mode == 'openai' else 'localhost')
            self.assertEqual(request.headers.get('authorization'), 'Bearer my-secret' if auth else None)
            if mode == 'local':
                self.assertEqual(body['response_format']['type'], 'json_schema')
                self.assertTrue(body['response_format']['json_schema']['strict'])
            else:
                self.assertIn('tools', body)

    def test_preflight_checks_all_three_schemas(self):
        calls = []
        def fake(stage, prompt, schema, ctx):
            calls.append((stage, schema))
            if stage == 'coding':
                raise InferenceError('Respuesta inválida.')
            return schema.model_validate(copy.deepcopy(SAMPLES[schema]))
        with patch('app.inference.generate_structured', side_effect=fake):
            result = probe(local())
        self.assertFalse(result['success'])
        self.assertEqual(len(result['stages']), 3)
        self.assertEqual([stage for stage, _ in calls], ['extraction', 'coding', 'review'])


class GraphTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.workflow import agentic_workflow, sub_agent
        cls.workflow = agentic_workflow
        cls.sub = sub_agent

    def execute_blocks(self, count, mode, limit, retry=False, fail=None):
        guard = threading.Lock()
        active = peak = 0
        coding_counts = {}
        ctx = resolve_context(InferenceConfig(mode=mode, local_concurrency=limit), SecretStr('private-key'), ServerSettings())
        def generate(stage, prompt, schema, context):
            nonlocal active, peak
            self.assertIs(context, ctx)
            with guard:
                active += 1
                peak = max(peak, active)
            try:
                time.sleep(0.02)
                if stage == 'coding':
                    index = next(i for i in range(count) if f"'id': 'block-{i}'" in prompt)
                    with guard:
                        coding_counts[index] = coding_counts.get(index, 0) + 1
                    if index == fail:
                        raise InferenceError('Respuesta inválida.')
                    return MatrizVaciadoRaw(filas=[{**ROW, 'id':f'block-{index}'}])
                return RevisionCodificacion(**{**REVIEW, 'revision':retry, 'score':0.2 if retry else 1})
            finally:
                with guard: active -= 1
        state = {'codebook': default_catalog(), 'bloque_preguntas': {'grupos':[{'evaluadas': [{'id':f'block-{i}'}], 'sondeos': []} for i in range(count)]}, 'contexto_estudio':'test'}
        with patch('app.workflow.sub_agent.generate_structured', side_effect=generate), contextlib.redirect_stdout(io.StringIO()):
            result = self.workflow.fanout_a_subagente(state, {}, Runtime(context=ctx))
        return result, peak, coding_counts

    def test_batch_limits_order_and_no_duplicates(self):
        for count, mode, limit, expected in [(20,'local',3,3), (5,'local',1,1), (5,'local',25,5), (40,'openai',1,40)]:
            with self.subTest(count=count, mode=mode, limit=limit):
                result, peak, counts = self.execute_blocks(count, mode, limit)
                self.assertLessEqual(peak, expected)
                if expected > 1: self.assertGreater(peak, 1)
                self.assertEqual([item['filas'][0]['id'] for item in result['matriz_vaciado_final']], [f'block-{i}' for i in range(count)])
                self.assertEqual(counts, {i:1 for i in range(count)})
                if mode == 'openai': self.assertGreater(peak, 32)

    def test_cognitive_retries_independent_from_transport(self):
        result, peak, counts = self.execute_blocks(4, 'local', 2, retry=True)
        self.assertEqual(list(counts.values()), [3]*4)
        self.assertTrue(all(item['intentos_codificacion'] == 3 for item in result['matriz_vaciado_final']))
        self.assertLessEqual(peak, 2)

    def test_failed_block_waits_for_other_tasks(self):
        with self.assertRaises(InferenceError):
            self.execute_blocks(7, 'local', 3, fail=1)

    def test_consolidation_and_excel_export(self):
        result, _, _ = self.execute_blocks(4, 'local', 2)
        state = {**self.workflow.construccion_matriz_final(result), "codebook": default_catalog()}
        state.update(self.workflow.agregar_macrocategoria(state))
        self.assertEqual([row['id'] for row in state['revision_matriz']['rows']], [f'block-{i}' for i in range(4)])
        with tempfile.TemporaryDirectory() as directory:
            original_path = Path
            def redirected(value):
                return original_path(directory) if value == 'matriz_vaciado' else original_path(value)
            with patch('app.workflow.agentic_workflow.Path', side_effect=redirected):
                self.workflow.exportar_matriz_xlsx({**state, 'document_name':'test'})
            self.assertTrue((Path(directory)/'test.xlsx').is_file())


class ApiTests(unittest.TestCase):
    def setUp(self):
        from app import database
        from sqlalchemy import create_engine, event
        from sqlalchemy.orm import sessionmaker
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        engine = create_engine('sqlite:///' + str(Path(self.directory.name) / 'test.sqlite3'), connect_args={'check_same_thread': False})
        event.listen(engine, 'connect', database.configure_sqlite)
        self.addCleanup(engine.dispose)
        for name, value in [('engine', engine), ('Session', sessionmaker(engine, expire_on_commit=False)), ('DATA_DIR', Path(self.directory.name))]:
            patcher = patch.object(database, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        # Existing folders must not be imported into a test database.
        Path(self.directory.name, '.legacy-imported').touch()
        from app.main import app
        from app.api import runtime
        self.runtime = runtime
        self.client = TestClient(app)
        self.client.__enter__()
        self.app = app
        runtime.WORKFLOW_STATE.update(project_id=None, running=False, inference=None, logs=[], files=[])

    def tearDown(self):
        self.client.__exit__(None, None, None)

    def test_capabilities_no_secrets_and_validation_redacted(self):
        self.app.state.inference_settings = ServerSettings(SecretStr('server-secret'))
        self.assertNotIn('server-secret', self.client.get('/workflow/inference-capabilities').text)
        response = self.client.post('/workflow/start', json={'api_key':'web-secret', 'inference':{'local_concurrency':0}})
        self.assertNotIn('web-secret', response.text)
        self.assertFalse(response.json()['success'])
        self.assertNotIn('web-secret', self.client.post('/workflow/start', json=['web-secret']).text)

    def test_project_start_and_snapshot(self):
        self.app.state.inference_settings = ServerSettings(SecretStr('server-secret'))
        project = self.client.post('/api/projects', json={'name': 'Test'}).json()['project']['id']
        self.client.post('/upload/document', params={'project': project}, files={'file': ('test.pdf', b'pdf', 'application/pdf')})
        self.client.post('/upload/csv', params={'project': project}, files={'file': ('guide.csv', b'id,text', 'text/csv')})
        with patch('app.api.routes.workflow.threading.Thread') as thread:
            response = self.client.post('/workflow/start', json={'project_id': project, 'contexto_estudio':'estudio', 'inference':{'extraction_model':'chosen', 'coding_model':'chosen', 'review_model':'chosen'}})
        self.assertTrue(response.json()['success'])
        args = thread.call_args.kwargs['args']
        context = args[2]
        self.assertEqual(context.config, InferenceConfig(extraction_model='chosen', coding_model='chosen', review_model='chosen'))
        self.assertEqual(context.config.mode, 'local')
        self.assertEqual(context.config.profile, 'omlx')
        self.assertIsNone(context._credential)
        self.assertNotIn('server-secret', self.client.get('/workflow/status', params={'project': project}).text)
        self.assertNotIn('server-secret', response.text)

    def test_model_catalog_endpoint_resolves_managed_local_key(self):
        self.app.state.inference_settings = ServerSettings(local_key=SecretStr('managed-local'), local_url='http://localhost:8000/v1')
        with patch('app.api.routes.workflow.list_local_models', return_value=['local-qwen']) as catalog:
            response = self.client.post('/workflow/local-models', json={})
        self.assertEqual(response.json(), {'success':True, 'models':['local-qwen']})
        self.assertEqual(catalog.call_args.args[0]._credential.get_secret_value(), 'managed-local')
        self.assertNotIn('managed-local', response.text)

    def test_test_endpoint_isolated_web_credentials(self):
        self.app.state.inference_settings = ServerSettings()
        contexts=[]
        def test(ctx):
            contexts.append(ctx)
            return {'success':True, 'stages':[]}
        with patch('app.api.routes.workflow.test_inference', side_effect=test):
            for key in ['alice-secret', 'bob-secret']:
                result = self.client.post('/workflow/test-inference', json={'api_key':key, 'inference':{'mode':'openai', 'extraction_model':'chosen', 'coding_model':'chosen', 'review_model':'chosen'}})
                self.assertTrue(result.json()['success'])
                self.assertNotIn(key, result.text)
            self.assertFalse(self.client.post('/workflow/test-inference', json={'inference':{'mode':'openai'}}).json()['success'])
        self.assertEqual([c._credential.get_secret_value() for c in contexts], ['alice-secret','bob-secret'])
        self.assertFalse(self.client.get('/workflow/inference-capabilities').json()['openai_key_available'])

    def test_runtime_preflight_before_documents_and_next_interview_after_failure(self):
        from app.workflow import agentic_workflow
        ctx = local()
        state = self.runtime.WORKFLOW_STATE
        state.update(job_id='job', running=True, summary={'errors':0}, files=[])
        docs=[{'name':'first.docx'}, {'name':'second.docx'}]
        order=[]
        def invoke(input, **kwargs):
            self.assertIs(kwargs['context'], ctx)
            order.append(input['document_path'])
            if len(order)==1: raise RuntimeError('raw-secret')
        with patch('app.api.runtime.test_inference', return_value={'success':True}), patch('app.api.runtime.read_latest_csv_text', return_value='csv'), patch('app.api.runtime.list_files', return_value=docs), patch.object(agentic_workflow.workflow_app, 'invoke', side_effect=invoke), contextlib.redirect_stdout(io.StringIO()) as output:
            self.runtime.run_workflow_job('job', 'context', ctx)
        self.assertEqual(len(order),2)
        self.assertEqual(state['status'],'completed_with_errors')
        self.assertNotIn('raw-secret', json.dumps(self.runtime.snapshot_workflow_state()))
        self.assertNotIn('raw-secret', output.getvalue())
        state.update(job_id='fail', running=True)
        with patch('app.api.runtime.test_inference', return_value={'success':False, 'stages':[{'success':False, 'stage':'coding', 'message':'Falla segura'}]}), patch('app.api.runtime.read_latest_csv_text') as read, contextlib.redirect_stdout(io.StringIO()):
            self.runtime.run_workflow_job('fail', 'context', ctx)
        read.assert_not_called()
        self.assertEqual(state['status'], 'failed')


class TraceTests(unittest.TestCase):
    def test_full_graph_batches_keep_trace_parent_and_exclude_credentials(self):
        from app.workflow import agentic_workflow
        from openinference.instrumentation.langchain import LangChainInstrumentor
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
        exporter = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        instrumentor = LangChainInstrumentor()
        instrumentor.instrument(tracer_provider=provider)
        original_client = httpx.Client
        secret = 'trace-private-credential'
        ctx = resolve_context(InferenceConfig(mode='local', local_concurrency=3), SecretStr(secret), ServerSettings(local_key=SecretStr(secret), local_url='http://localhost:8000/v1'))
        def handle(request):
            payload = json.loads(request.content)
            name = payload['response_format']['json_schema']['name']
            if name == 'ReferenciaExtraccion':
                data = json.loads(payload['messages'][-1]['content'].split('\n', 1)[1])
                ref = data['fila']['fila_ref']
                sample = dict(fila_ref=ref, estado='asociada', pauta_ref=f'pauta_{ref}')
            else:
                sample = {'MatrizCatalogo':{'filas':[ROW]}, 'RevisionCodificacion': REVIEW}[name]
            return httpx.Response(200,json={'id':'test','object':'chat.completion','created':1,'model':'test','choices':[{'index':0,'finish_reason':'stop','message':{'role':'assistant','content':json.dumps(sample)}}]})
        class transport(original_client):
            def __init__(self, **kwargs):
                super().__init__(transport=httpx.MockTransport(handle), **kwargs)
        converter = MagicMock()
        converter.convertir_documento_estructurado.return_value = (
            'Synthetic transcript', [dict(fila_ref=str(i), pregunta='Pregunta', transcripcion='Respuesta')
                                     for i in range(1, 6)],
        )
        try:
            with patch.dict('sys.modules', {'app.workflow.convert_docling': converter}), patch('app.inference.httpx.Client', transport), patch('app.observability.trace.get_tracer', return_value=provider.get_tracer('test-live-graph')), tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()) as output:
                original_path = Path
                def redirected(value):
                    return original_path(directory) if value == 'matriz_vaciado' else original_path(value)
                with patch('app.workflow.agentic_workflow.Path', side_effect=redirected):
                    result = agentic_workflow.workflow_app.invoke({'codebook': default_catalog(), 'document_path':'synthetic.docx','csv_text':'evaluadas;sondeos\n' + 'P1;\n'*5,'md_text':'','contexto_estudio':'Synthetic','matriz_vaciado_final':[],'revision_matriz':{}}, context=ctx)
                self.assertTrue((Path(directory)/'synthetic.xlsx').exists())
                self.assertNotIn(secret, output.getvalue())
            spans = exporter.get_finished_spans()
            self.assertTrue(spans)
            self.assertNotIn(secret, str([(dict(span.attributes), span.events) for span in spans]))
            self.assertNotIn(secret, json.dumps(result))
            self.assertEqual(len(result['matriz_vaciado_final']), 5)
            self.assertEqual(len(result['revision_matriz']['rows']), 5)
            self.assertEqual(len({span.context.trace_id for span in spans}), 1)
            self.assertTrue(any('codificacion_cognitivas' in span.name for span in spans))
            self.assertTrue(any(span.name == 'llm.coding' for span in spans))
            self.assertTrue(any(span.name == 'nodo.codificacion_cognitivas' for span in spans))
            self.assertFalse(any(span.name.endswith(('.inicio', '.esperando')) for span in spans))
            node_ids = {span.context.span_id for span in spans if span.name.startswith('nodo.')}
            self.assertTrue(all(span.parent and span.parent.span_id in node_ids
                                for span in spans if span.name.startswith('llm.')))
        finally:
            instrumentor.uninstrument()
            provider.shutdown()


if __name__ == '__main__':
    unittest.main()
