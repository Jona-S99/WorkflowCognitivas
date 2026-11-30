"""Run-scoped inference. Secrets never enter graph state or runnable configuration."""
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import time
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from dotenv import dotenv_values
import httpx
from langchain_openai import ChatOpenAI
from langchain_core.utils.function_calling import convert_to_openai_function
from openai import APIConnectionError, APITimeoutError, APIStatusError
from openinference.instrumentation import suppress_tracing
from langsmith import tracing_context
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

PROFILES = {
    "ollama": "http://localhost:11434/v1",
    "llama.cpp": "http://localhost:8080/v1",
    "omlx": "http://localhost:8000/v1",
    "compatible": "http://localhost:8080/v1",
}
STAGES = ("extraction", "coding", "review")


def normalize_url(value: str) -> str:
    parts = urlsplit(value.strip())
    if (parts.scheme not in {"http", "https"} or not parts.hostname
            or parts.username or parts.password or parts.query or parts.fragment):
        raise ValueError("URL HTTP(S) sin credenciales, parámetros ni fragmentos requerida.")
    try:
        port = parts.port
    except ValueError:
        raise ValueError("Puerto inválido en la URL del motor.") from None
    host = parts.hostname.lower()
    host = f"[{host}]" if ":" in host else host
    if port and not (parts.scheme == "http" and port == 80 or parts.scheme == "https" and port == 443):
        host += f":{port}"
    return urlunsplit((parts.scheme, host, parts.path.rstrip("/"), "", ""))


class InferenceConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    mode: Literal["openai", "local"] = "openai"
    profile: Literal["ollama", "llama.cpp", "omlx", "compatible"] = "ollama"
    base_url: str | None = None
    extraction_model: str = "gpt-5-mini"
    coding_model: str = "gpt-5"
    review_model: str = "gpt-5"
    local_concurrency: int = Field(default=1, ge=1, le=256, strict=True)
    authentication: Literal["none", "api_key"] = "none"

    @field_validator("extraction_model", "coding_model", "review_model")
    @classmethod
    def model_name(cls, value):
        if not value.strip() or len(value) > 200 or any(ord(c) < 32 for c in value):
            raise ValueError("Nombre de modelo inválido.")
        return value.strip()

    @model_validator(mode="after")
    def validate_endpoint(self):
        if self.mode == "local":
            object.__setattr__(self, "base_url", normalize_url(self.base_url or PROFILES[self.profile]))
        else:
            object.__setattr__(self, "base_url", None)
        return self

    def concurrency(self, count: int) -> int:
        return max(1, count if self.mode == "openai" else min(count, self.local_concurrency))


@dataclass(frozen=True)
class ServerSettings:
    openai_key: SecretStr | None = field(default=None, repr=False)
    local_key: SecretStr | None = field(default=None, repr=False)
    local_url: str | None = None
    phoenix_enabled: bool = False

    @classmethod
    def load(cls, env_file: str | Path = ".env", environ=None):
        env = os.environ if environ is None else environ
        # Empty process values intentionally override .env and count as absent.
        values = {**dotenv_values(env_file), **env}
        def key(name):
            value = (values.get(name) or "").strip()
            return SecretStr(value) if value else None
        url = (values.get("LOCAL_LLM_BASE_URL") or "").strip()
        return cls(key("OPENAI_API_KEY"), key("LOCAL_LLM_API_KEY"), normalize_url(url) if url else None,
                   str(values.get("PHOENIX_ENABLED", "")).lower() in {"1", "true", "yes"})

    def capabilities(self):
        return {"openai_key_available": bool(self.openai_key),
                "local_key_available": bool(self.local_key and self.local_url),
                "local_base_url": self.local_url, "profiles": PROFILES}


class InferenceError(Exception):
    """Only fixed, safe messages are exposed across the inference boundary."""


class InferenceContext:
    # Opaque runtime object: no dataclass/asdict, no serializable secret fields.
    __slots__ = ("config", "_credential")

    def __init__(self, config, credential):
        object.__setattr__(self, "config", config)
        object.__setattr__(self, "_credential", credential)

    def __setattr__(self, name, value):
        raise AttributeError("El contexto de ejecución es inmutable")

    def __repr__(self):
        return "<InferenceContext>"

    def __deepcopy__(self, memo):
        return self


def resolve_context(config: InferenceConfig, web_key: SecretStr | None, settings: ServerSettings):
    web_key = web_key if web_key and web_key.get_secret_value().strip() else None
    if config.mode == "openai":
        key = settings.openai_key or web_key
        if not key:
            raise InferenceError("Debes proporcionar una API key de OpenAI.")
    elif settings.local_key and settings.local_url == config.base_url:
        key = settings.local_key
    elif config.authentication == "api_key":
        key = web_key
        if not key:
            raise InferenceError("Debes proporcionar una API key para este servidor local.")
    else:
        key = None
    return InferenceContext(config.model_copy(deep=True), key)


def public_error(error: Exception) -> str:
    # Never reflect upstream exception bodies, request data, or URLs.
    if isinstance(error, InferenceError):
        return str(error)
    return "No se pudo completar la operación. Revisa los archivos y la configuración del motor."


def _classify(error):
    if isinstance(error, (APIConnectionError, APITimeoutError, httpx.TransportError)):
        return "No se pudo conectar con el motor o se agotó el tiempo de espera.", True
    if isinstance(error, APIStatusError):
        if error.status_code in (401, 403):
            return "El motor rechazó la credencial. Revisa la API key configurada.", False
        if error.status_code in (408, 409, 429) or error.status_code >= 500:
            return "El motor no está disponible temporalmente o alcanzó su límite de solicitudes.", True
        return "El motor o modelo no admite la solicitud estructurada requerida. Verifica Chat Completions y JSON Schema.", False
    if type(error).__name__ == "LengthFinishReasonError":
        return "Respuesta truncada. Amplía el contexto o los límites del modelo.", False
    return "Respuesta inválida o incompatible con el esquema requerido.", False


def generate_structured(stage: str, prompt: str, schema: type[BaseModel], context: InferenceContext):
    if stage not in STAGES:
        raise InferenceError("Etapa de inferencia desconocida.")
    cfg = context.config
    key = context._credential.get_secret_value() if context._credential else "local-no-auth"
    # Explicit transports avoid env-derived proxy/destination/credential defaults and redirects.
    client_args = dict(model=getattr(cfg, f"{stage}_model"), api_key=key,
                       base_url=cfg.base_url if cfg.mode == "local" else "https://api.openai.com/v1",
                       timeout=600 if cfg.mode == "local" else 180,
                       max_retries=0, use_responses_api=False,
                       stream_usage=False)
    message = None
    for attempt in range(3):
        try:
            # Model/HTTP exception bodies may echo keys. Graph traces remain enabled;
            # suppress raw model spans and callbacks at this secret-bearing boundary.
            with suppress_tracing(), tracing_context(enabled=False), httpx.Client(
                follow_redirects=False, trust_env=False,
                event_hooks={"request": [lambda request: request.headers.pop("authorization", None)]}
                if context._credential is None else {},
            ) as transport:
                llm = ChatOpenAI(**client_args, http_client=transport)
                if cfg.mode == "local":
                    # Bind the wire contract explicitly: model-name heuristics in
                    # with_structured_output may silently fall back to tool calling.
                    function = convert_to_openai_function(schema, strict=True)
                    raw = llm.bind(response_format={
                        "type": "json_schema", "json_schema": {
                            "name": schema.__name__, "strict": True,
                            "schema": function["parameters"],
                        },
                    }).invoke(prompt, config={"callbacks": []})
                    result = None
                else:
                    result = llm.with_structured_output(
                        schema, method="function_calling", include_raw=True,
                    ).invoke(prompt, config={"callbacks": []})
                    raw = result.get("raw")
                metadata = getattr(raw, "response_metadata", {})
                if metadata.get("finish_reason") == "length":
                    raise InferenceError("Respuesta truncada. Amplía el contexto o los límites del modelo.")
                if getattr(raw, "additional_kwargs", {}).get("refusal"):
                    raise InferenceError("El modelo rechazó la solicitud estructurada.")
                if result is None:
                    result = {"parsed": json.loads(raw.content)}
                if result.get("parsing_error") or result.get("parsed") is None:
                    raise InferenceError("Respuesta inválida o incompatible con el esquema requerido.")
                parsed = result["parsed"]
                validated = schema.model_validate(parsed.model_dump() if isinstance(parsed, BaseModel) else parsed)
                # An upstream server could echo a key even in a valid structured result.
                if context._credential and key in validated.model_dump_json():
                    raise InferenceError("El motor devolvió contenido no publicable. Revisa su configuración.")
                return validated
        except InferenceError as error:
            message, transient = str(error), False
        except Exception as error:
            message, transient = _classify(error)
        if not transient or attempt == 2:
            break
        time.sleep(0.5 * 2 ** attempt)
    raise InferenceError(message) from None


def test_inference(context: InferenceContext):
    from app.workflow.pydantic_models import PautaOrdenada, MatrizVaciadoRaw, RevisionCodificacion
    samples = {
        "extraction": (PautaOrdenada, {"grupos": [{"evaluadas": [{"id": "P1", "pregunta_evaluada": "¿Cómo estás?", "interaccion_textual": "Bien."}], "sondeos": []}]}),
        "coding": (MatrizVaciadoRaw, {"filas": [{"id": "P1", "tipo": "evaluada", "pregunta": "¿Cómo estás?", "codigo": "Responde correctamente", "comentario_pregunta": "Sin dificultad.", "extracto_1": "Bien.", "extracto_2": "", "extracto_3": "", "reflexion_codigo": "Respuesta directa."}]}),
        "review": (RevisionCodificacion, {"score": 1.0, "revision": False, "comentarios_revision": "Correcto.", "warning": False}),
    }
    results = []
    for stage, (schema, sample) in samples.items():
        try:
            generate_structured(stage, "Prueba sintética de compatibilidad. Devuelve este contenido con el esquema requerido: " + json.dumps(sample, ensure_ascii=False), schema, context)
            results.append({"stage": stage, "success": True, "message": "Conexión y esquema verificados."})
        except Exception as error:
            results.append({"stage": stage, "success": False, "message": public_error(error)})
    return {"success": all(r["success"] for r in results), "stages": results}
