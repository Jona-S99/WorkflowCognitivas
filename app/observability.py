"""Phoenix traces with one span per operation and safe model payloads."""
from contextlib import contextmanager
from functools import wraps
import json
import logging
import time

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode


logger = logging.getLogger(__name__)
DEFAULT_ENDPOINT = "http://localhost:6006/v1/traces"


def configure_observability(enabled: bool, endpoint: str = DEFAULT_ENDPOINT):
    if not enabled:
        return
    try:
        from phoenix.otel import register
        from openinference.instrumentation.langchain import LangChainInstrumentor
        provider = register(project_name="CodificacionCognitivas", endpoint=endpoint,
                            protocol="http/protobuf", batch=False, verbose=False)
        LangChainInstrumentor().instrument(tracer_provider=provider)
        logger.info("Phoenix habilitado: exportación de nodos y llamadas al modelo al finalizar cada operación.")
        return provider
    except Exception:
        logger.warning("No se pudo inicializar Phoenix. Revisa la configuración de observabilidad.")


def shutdown_observability(provider):
    if provider is not None:
        try:
            provider.force_flush(timeout_millis=2000)
            provider.shutdown()
        except Exception:
            logger.warning("No se pudo finalizar la exportación de trazas a Phoenix.")


class Observation:
    def __init__(self, span=None, secrets=()):
        self.span = span
        self.secrets = tuple(secret for secret in secrets if secret)

    def text(self, value):
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
        for secret in self.secrets:
            text = text.replace(secret, "[REDACTED]")
            text = text.replace(json.dumps(secret, ensure_ascii=False)[1:-1], "[REDACTED]")
        return text

    def attribute(self, key, value):
        if self.span is not None and value is not None:
            self.span.set_attribute(key, self.text(value) if not isinstance(value, (int, float, bool)) else value)

    def output(self, value):
        self.attribute("output.value", value)
        self.attribute("output.mime_type", "text/plain" if isinstance(value, str) else "application/json")

    def response(self, raw):
        if self.span is None:
            return
        content = raw.content or getattr(raw, "tool_calls", None) or getattr(raw, "additional_kwargs", {}).get("tool_calls", [])
        self.output(content)
        self.attribute("llm.output_messages.0.message.role", "assistant")
        self.attribute("llm.output_messages.0.message.content", content)
        metadata = getattr(raw, "response_metadata", {}) or {}
        self.attribute("workflow.finish_reason", metadata.get("finish_reason"))
        usage = getattr(raw, "usage_metadata", None) or metadata.get("token_usage", {}) or {}
        for attribute, keys in {
            "prompt": ("input_tokens", "prompt_tokens"),
            "completion": ("output_tokens", "completion_tokens"),
            "total": ("total_tokens",),
        }.items():
            value = next((usage[key] for key in keys if key in usage), None)
            if isinstance(value, int):
                self.attribute(f"llm.token_count.{attribute}", value)


def _parent_context(prefer_langchain):
    current = trace.get_current_span()
    if prefer_langchain or not current.get_span_context().is_valid:
        from openinference.instrumentation.langchain import LangChainInstrumentor, get_current_span
        parent = get_current_span() if LangChainInstrumentor().is_instrumented_by_opentelemetry else None
        if parent is not None:
            return trace.set_span_in_context(parent)
    return trace.set_span_in_context(current)


@contextmanager
def live_operation(name, *, kind="CHAIN", inputs=None, attributes=None, secrets=(), prefer_langchain=False):
    """Record a single operation span without exposing upstream exception bodies."""
    tracer = trace.get_tracer(__name__)
    span = tracer.start_span(name, context=_parent_context(prefer_langchain))
    if not span.is_recording():
        yield Observation()
        return
    observation = Observation(span, secrets)
    observation.attribute("openinference.span.kind", kind)
    for key, value in (attributes or {}).items():
        observation.attribute(key, value)
    observation.attribute("input.value", inputs)
    observation.attribute("input.mime_type", "text/plain" if isinstance(inputs, str) else "application/json")
    observation.attribute("workflow.estado", "en_curso")
    started = time.monotonic()
    try:
        with trace.use_span(span, end_on_exit=False, record_exception=False, set_status_on_exception=False):
            yield observation
        observation.attribute("workflow.estado", "completado")
        span.set_status(Status(StatusCode.OK))
    except BaseException:
        observation.attribute("workflow.estado", "error")
        span.set_status(Status(StatusCode.ERROR, "La operación falló; consulta el error del workflow."))
        raise
    finally:
        observation.attribute("workflow.elapsed_seconds", time.monotonic() - started)
        span.end()


def observe_node(function):
    @wraps(function)
    def wrapped(state, *args, **kwargs):
        with live_operation(f"nodo.{function.__name__}", inputs=state, prefer_langchain=True) as observation:
            result = function(state, *args, **kwargs)
            observation.output(result)
            return result
    return wrapped
