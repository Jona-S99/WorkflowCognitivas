"""Optional Phoenix setup, once at app startup rather than graph import time."""

def configure_observability(enabled: bool):
    if not enabled:
        return
    try:
        from phoenix.otel import register
        from openinference.instrumentation.langchain import LangChainInstrumentor
        provider = register(project_name="CodificacionCognitivas", endpoint="http://localhost:6006/v1/traces")
        LangChainInstrumentor().instrument(tracer_provider=provider)
    except Exception:
        # Do not publish initialization exceptions that can contain environment data.
        pass
