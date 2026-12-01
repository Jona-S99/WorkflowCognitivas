import json
import threading
import unittest
from unittest.mock import patch

import httpx
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from app.inference import InferenceConfig, InferenceError, ServerSettings, generate_structured, resolve_context
from app.observability import configure_observability, live_operation, observe_node
from app.workflow.pydantic_models import RevisionCodificacion
from langchain_core.messages import AIMessage
from pydantic import SecretStr


REVIEW = dict(score=1.0, revision=False, comentarios_revision='Correcto', warning=False)


class ConfigurationTests(unittest.TestCase):
    def test_setup_exports_each_span_and_uses_configured_http_endpoint(self):
        with patch('phoenix.otel.register') as register, patch(
            'openinference.instrumentation.langchain.LangChainInstrumentor'
        ) as instrumentor:
            provider = configure_observability(True, 'http://host.docker.internal:6006/v1/traces')
        self.assertIs(provider, register.return_value)
        self.assertFalse(register.call_args.kwargs['batch'])
        self.assertEqual(register.call_args.kwargs['protocol'], 'http/protobuf')
        self.assertEqual(register.call_args.kwargs['endpoint'], 'http://host.docker.internal:6006/v1/traces')
        instrumentor.return_value.instrument.assert_called_once_with(tracer_provider=provider)

    def test_disabled_or_failed_setup_does_not_break_app_or_log_exception_secrets(self):
        with patch('phoenix.otel.register', side_effect=RuntimeError('private-secret')) as register:
            self.assertIsNone(configure_observability(False))
            register.assert_not_called()
            with self.assertLogs('app.observability', level='WARNING') as logs:
                self.assertIsNone(configure_observability(True))
        self.assertNotIn('private-secret', str(logs.output))

    def test_endpoint_setting_respects_process_precedence(self):
        settings = ServerSettings.load('/nonexistent/.env', environ={
            'PHOENIX_ENABLED': 'true',
            'PHOENIX_COLLECTOR_ENDPOINT': 'http://host.docker.internal:6006/v1/traces',
        })
        self.assertTrue(settings.phoenix_enabled)
        self.assertEqual(settings.phoenix_endpoint, 'http://host.docker.internal:6006/v1/traces')


class LiveTracingTests(unittest.TestCase):
    def setUp(self):
        self.exporter = InMemorySpanExporter()
        self.provider = TracerProvider()
        self.provider.add_span_processor(SimpleSpanProcessor(self.exporter))
        self.tracer_patch = patch('app.observability.trace.get_tracer', return_value=self.provider.get_tracer('test-live'))
        self.tracer_patch.start()
        self.addCleanup(self.tracer_patch.stop)
        self.addCleanup(self.provider.shutdown)

    def spans(self, name):
        return [s for s in self.exporter.get_finished_spans() if s.name == name]

    def test_input_and_heartbeat_export_before_operation_finishes_and_output_at_end(self):
        with patch('app.observability.HEARTBEAT_SECONDS', 0.01):
            with live_operation('slow-node', inputs={'bloque': 'P1'}, attributes={
                'workflow.etapa': 'coding', 'llm.input_messages.0.message.content': 'prompt grande',
            }) as observation:
                self.assertEqual(len(self.spans('slow-node.inicio')), 1)
                self.assertEqual(json.loads(self.spans('slow-node.inicio')[0].attributes['input.value']), {'bloque': 'P1'})
                self.assertEqual(self.spans('slow-node'), [])
                arrived = threading.Event()
                original = self.exporter.export

                def export(spans):
                    result = original(spans)
                    if any(s.name == 'slow-node.esperando' for s in spans):
                        arrived.set()
                    return result

                with patch.object(self.exporter, 'export', side_effect=export):
                    self.assertTrue(arrived.wait(1), 'Heartbeat did not export while operation was open')
                self.assertGreater(self.spans('slow-node.esperando')[0].attributes['workflow.elapsed_seconds'], 0)
                self.assertNotIn('llm.input_messages.0.message.content', self.spans('slow-node.esperando')[0].attributes)
                self.assertEqual(self.spans('slow-node'), [])
                observation.output({'filas': 1})
        span = self.spans('slow-node')[0]
        self.assertEqual(span.status.status_code, StatusCode.OK)
        self.assertEqual(json.loads(span.attributes['output.value']), {'filas': 1})
        self.assertTrue(all(s.parent.span_id == span.context.span_id for s in self.spans('slow-node.inicio') + self.spans('slow-node.esperando')))

    def test_model_start_visible_while_http_is_blocked_then_response_and_tokens(self):
        entered, release = threading.Event(), threading.Event()
        errors = []
        original_client = httpx.Client
        secret = 'credential-that-must-stay-private'
        context = resolve_context(InferenceConfig(mode='local', authentication='api_key'), SecretStr(secret), ServerSettings())

        def handle(request):
            entered.set()
            if not release.wait(2):
                raise RuntimeError('test did not release HTTP request')
            return httpx.Response(200, json={
                'id': 'test', 'object': 'chat.completion', 'created': 1, 'model': 'test',
                'choices': [{'index': 0, 'finish_reason': 'stop', 'message': {
                    'role': 'assistant', 'content': json.dumps(REVIEW)}}],
                'usage': {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120},
            })

        class Client(original_client):
            def __init__(self, **kwargs):
                super().__init__(transport=httpx.MockTransport(handle), **kwargs)

        def invoke():
            try:
                generate_structured('review', 'Prompt de revisión', RevisionCodificacion, context)
            except Exception as error:
                errors.append(error)

        with patch('app.inference.httpx.Client', Client):
            worker = threading.Thread(target=invoke)
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(self.spans('llm.review'), [])
                start = self.spans('llm.review.inicio')[0]
                self.assertEqual(start.attributes['input.value'], 'Prompt de revisión')
                self.assertEqual(start.attributes['workflow.etapa'], 'review')
            finally:
                release.set()
                worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        final = self.spans('llm.review')[0]
        self.assertEqual(json.loads(final.attributes['output.value']), REVIEW)
        self.assertEqual(final.attributes['llm.token_count.prompt'], 100)
        self.assertEqual(final.attributes['llm.token_count.completion'], 20)
        self.assertEqual(final.attributes['workflow.finish_reason'], 'stop')
        self.assertNotIn(secret, str(self.exporter.get_finished_spans()))

    def test_credentials_are_redacted_from_model_payloads_and_exception_bodies_are_absent(self):
        secret = 'my-private-credential'
        context = resolve_context(InferenceConfig(mode='local', authentication='api_key'), SecretStr(secret), ServerSettings())
        original_client = httpx.Client

        def handle(request):
            return httpx.Response(400, json={'error': {'message': secret, 'type': 'bad_request'}})

        class Client(original_client):
            def __init__(self, **kwargs):
                super().__init__(transport=httpx.MockTransport(handle), **kwargs)

        with patch('app.inference.httpx.Client', Client), self.assertRaises(InferenceError):
            generate_structured('review', f'Prompt que contiene {secret}', RevisionCodificacion, context)
        spans = self.exporter.get_finished_spans()
        serialized = str([(dict(s.attributes), s.events, s.status.description) for s in spans])
        self.assertNotIn(secret, serialized)
        self.assertIn('[REDACTED]', serialized)
        self.assertEqual(self.spans('llm.review')[0].status.status_code, StatusCode.ERROR)
        self.assertFalse(self.spans('llm.review')[0].events)

    def test_node_wrapper_records_inputs_outputs_and_attaches_inference_to_node(self):
        @observe_node
        def example(state):
            with live_operation('llm.fake', kind='LLM'):
                pass
            return {'resultado': state['valor'] + 1}

        self.assertEqual(example({'valor': 1}), {'resultado': 2})
        node = self.spans('nodo.example')[0]
        self.assertEqual(json.loads(node.attributes['input.value']), {'valor': 1})
        self.assertEqual(json.loads(node.attributes['output.value']), {'resultado': 2})
        self.assertEqual(self.spans('llm.fake')[0].parent.span_id, node.context.span_id)

    def test_truncated_output_is_available_with_escaped_credential_redacted(self):
        secret = 'credential-with-quote-"-and-newline-\n'
        context = resolve_context(InferenceConfig(mode='local', authentication='api_key'), SecretStr(secret), ServerSettings())
        raw = AIMessage(content=json.dumps({'partial': secret})[:-1], response_metadata={'finish_reason': 'length'})
        with patch('app.inference.ChatOpenAI') as factory:
            factory.return_value.bind.return_value.invoke.return_value = raw
            with self.assertRaisesRegex(InferenceError, 'truncada'):
                generate_structured('review', 'Prompt', RevisionCodificacion, context)
        span = self.spans('llm.review')[0]
        self.assertEqual(span.status.status_code, StatusCode.ERROR)
        self.assertEqual(span.attributes['workflow.finish_reason'], 'length')
        self.assertIn('[REDACTED]', span.attributes['output.value'])
        self.assertNotIn(secret, span.attributes['output.value'])
        self.assertNotIn(json.dumps(secret)[1:-1], span.attributes['output.value'])


if __name__ == '__main__':
    unittest.main()
