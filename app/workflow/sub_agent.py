#############################################################################
# Script para generar el subgrafo de codificacion. Aqui creo un agente para
# la codificacion de las entrevistas cognitivas, que a su vez, se revisa con
# otro agente, generando comentarios y un score de la codificacion.
#############################################################################

# ---------------------------------------------------------------------------
# Librerias
# ---------------------------------------------------------------------------
from typing import TypedDict, NotRequired
from app.coding_policy import resolve_policy
from langgraph.runtime import Runtime
from app.observability import observe_node
from app.inference import InferenceContext, InferenceError, InferenceValidationError, generate_structured
from app.codebook import prompt_book, coding_schema, validate_rows
from langgraph.graph import StateGraph, START, END
from app.workflow.pydantic_models import MatrizVaciadoRaw, RevisionCodificacion



# ---------------------------------------------------------------------------
# Constantes del ciclo de codificacion
# ---------------------------------------------------------------------------

## Score mínimo aceptable para aprobar una codificación
UMBRAL_SCORE = 0.75

## Reintentos máximos antes de pasar con warning
MAX_INTENTOS = 2

# ---------------------------------------------------------------------------
# Estado del subgrafo
# batch crea una instancia aislada de este estado,
# pues paralaleliza la ejecucion del subgrafo para N bloques de preguntas
# que tenga la lista obtenida del extractor del workflow prinipal.
# ---------------------------------------------------------------------------
class BlockState(TypedDict):
    codebook: list[dict]
    coding_policy: NotRequired[dict]
    # bloque es el diccionario que itera desde la lista extraida
    bloque: dict
    # contexto global del estudio definido por el usuario
    contexto_estudio_sub: str
    # Marcador de cuantas veces se ha codificado este bloque, para controlar reintentos
    intentos: int
    # este es la matriz de vaciado que genera el agente codificador
    matriz_vaciado_raw: dict
    # Score y comentarios que le asigna el agente revisor a la codificacion
    score: float
    revision: bool
    comentarios_revision: str
    # indicador booleano para marcar si el bloque pasó el proceso de codificacion-revision
    # Es un True si el bloque culmino los intentos sin pasar el umbral
    warning: bool
    # Este campo es el "puente" entre el subgrafo y el reducer del grafo principal.
    # El nodo final escribe aqui y el reducer 'add' del State principal lo acumula.
    matriz_vaciado_final: list[dict]


# ---------------------------------------------------------------------------
# SUB-GRAFO: Ciclo de Mejora de Calidad
# Este tiene que compilarse como un grafo independiente y se registra como otro
# nodo mas en el grafo principal; el coordinador batch se encarga de
# pasarle cada bloque iterativamente
# ---------------------------------------------------------------------------
sub_graph = StateGraph(BlockState)


# ---------------------------------------------------------------------------
# Nodos del subgrafo
# ---------------------------------------------------------------------------


# Nodo 1 — Codificación Cognitiva
# Recibe el bloque y genera razonamiento + citas + código.
# Incrementa 'intentos' siempre, para que el conditional edge tenga info correcta.
def codificacion_cognitivas(state: BlockState, runtime: Runtime[InferenceContext]) -> dict:
    bloque = state["bloque"]
    intentos = state["intentos"]
    policy = resolve_policy(state.get("coding_policy"))

    prompt = f"""
    <rol>
    Eres un/a analista senior en entrevistas cognitivas (es-CL), experto/a en medición y diseño de cuestionarios. Trabajas con transcripciones reales y debes ceñirte estrictamente a la guía y al libro de códigos. Codifica cada pregunta según la configuración activa y entrega una respuesta de calidad.
    </rol>

    <tarea>
    Codifica la entrevista según la pauta, <libro_codigos> y <configuracion_codificacion>.
    </tarea>

    <formato_salida_obligatorio>
    Devuelve un único JSON válido con esta estructura exacta:
    {{
        "filas": [
            {{
                "id": "...",
                "tipo": "evaluada" | "sondeo",
                "pregunta": "...",
                "codigo": "...",
                "comentario_pregunta": "...",
                "extracto_1": "...",
                "extracto_2": "...",
                "extracto_3": "...",
                "reflexion_codigo": "..."
            }}
        ]
    }}
    
    Reglas obligatorias de construcción de "filas":
    1. Debes crear exactamente 1 fila por cada pregunta de entrada del bloque (todas las evaluadas + todos los sondeos).
    2. Debes preservar el orden original del bloque: primero "evaluadas" en su orden, luego "sondeos" en su orden.
    3. Si un id aparece repetido en la entrada, debe aparecer repetido en la salida.
    4. Asigna "codigo" según <configuracion_codificacion> y usa únicamente etiquetas exactas del <libro_codigos>.
    5. Tanto evaluadas como sondeos deben incluir "comentario_pregunta", "extracto_1", "extracto_2", "extracto_3" y "reflexion_codigo" basados en evidencia textual.
    6. No inventes contenido. Todo debe ser trazable a la interacción textual de cada pregunta.
    7. No omitas preguntas. No agregues preguntas nuevas.
    8. Devuelve solo JSON, sin texto extra fuera del JSON.
    </formato_salida_obligatorio>

    <configuracion_codificacion>
    {policy.instructions}
    </configuracion_codificacion>

    <contexto_estudio>
    Este es el contexto del estudio y la entrevista, que debes considerar para interpretar correctamente las respuestas y asignar los códigos:
    {state["contexto_estudio_sub"]}
    </contexto_estudio>

    <libro_codigos>
    {prompt_book(state["codebook"])}
    </libro_codigos>

    <bloque_a_codificar>
    {bloque}
    </bloque_a_codificar>

    <comentarios_revision>
    {state["comentarios_revision"] if intentos > 0 else "N/A"}
    </comentarios_revision>
    """

    schema = coding_schema(state["codebook"], policy)
    for correction in range(3):
        try:
            resultado = generate_structured("coding", prompt, schema, runtime.context)
            # Validate again even when the provider or a test bypasses schema parsing.
            resultado = schema.model_validate(resultado.model_dump())
            validate_rows(resultado.model_dump()["filas"], state["codebook"], bloque, policy)
            break
        except (ValueError, InferenceValidationError) as error:
            if correction == 2:
                raise InferenceError("El bloque no cumple el libro de códigos tras dos correcciones: " + str(error)) from None
            prompt += "\nCorrige la respuesta anterior. Error de validación: " + str(error)


    return {
        "matriz_vaciado_raw": resultado.model_dump(),
        "intentos": intentos + 1,
    }


# Nodo 2 — Revisión de Codificación
# Recibe la matriz de vaciado sin procesar del nodo anterior, evalúa su calidad
# asigna un score y comentarios, y si el score es menor al umbral, marca el
# bloque para reintento (warning=True) o para pasar al siguiente bloque (warning=False)
def revision_codificacion(state: BlockState, runtime: Runtime[InferenceContext]) -> dict:
    matriz_vaciado_raw = state["matriz_vaciado_raw"]
    intentos = state["intentos"]
    policy = resolve_policy(state.get("coding_policy"))

    prompt = f"""
    <rol>
    Eres un/a analista senior en entrevistas cognitivas (es-CL), experto/a en medición y diseño de cuestionarios. Trabajas con transcripciones reales y debes ceñirte estrictamente a la guía y al libro de códigos. Evalúa cada pregunta según la configuración activa, asigna un score y entrega comentarios detallados que lo justifiquen.
    </rol>

    <tarea>
    Evalúa la calidad de la codificación según la pauta y usando <libro_codigos>. 
    Asigna un score entre 0 y 1 basado en qué tan bien se aplicaron los códigos del libro, la calidad de los extractos, y la profundidad de las reflexiones.
    IMPORTANTE: aplica las siguientes reglas activas al revisar evaluadas y sondeos:
    {policy.instructions}
    Si el score es menor a {UMBRAL_SCORE} y los intentos son menores o iguales a {
        MAX_INTENTOS
    }, marca el bloque para reintento (revision = True) y entrega comentarios específicos sobre qué mejorar; 
    Si el score es menor o igual al umbral pero los intentos ya alcanzaron el máximo, marca el bloque para pasar al siguiente nodo con un warning=True y con un comentario en cada codificación para identificar qué falló
    Si el score es mayor o igual al umbral, marca el bloque como aprobado warning=False y revision=False y entrega comentarios sobre porqué pasó la codificación.
    No inventes contenido, conserva trazabilidad entre pregunta, evidencia y evaluación, y devuelve JSON con la siguiente estructura:
    {"score", "comentarios_revision", "revision", "warning"}
    </tarea>
    
    <numero_intentos>
    {intentos}
    </numero_intentos>

    <libro_codigos>
    {prompt_book(state["codebook"])}
    </libro_codigos>

    <matriz_a_evaluar>
    {matriz_vaciado_raw}
    </matriz_a_evaluar>
    """

    parsed_dict = generate_structured("review", prompt, RevisionCodificacion, runtime.context).model_dump()

    return {
        "score": parsed_dict["score"],
        "comentarios_revision": parsed_dict["comentarios_revision"],
        "revision": parsed_dict["revision"],
        "warning": parsed_dict["warning"],
    }


# Agrego una funcion auxiliar para la ruta condicional del edge de revision,
# que decide si se reintenta o se pasa al siguiente bloque dependiendo de la
# decision del agente.
def ruta_revision(state: BlockState) -> str:
    # Si debe reintentar y aún no supera máximo, vuelve a codificar
    if state["revision"] and state["intentos"] <= MAX_INTENTOS:
        return "retry"
    return "done"


# Nodo 3 — Cerrar bloque y preparar salida final
# Recibe la matriz de vaciado sin procesar, el score y comentarios de revisión,
# y prepara la matriz final que se acumula en el reducer del grafo principal.
def matriz_final(state: BlockState) -> dict:
    raw = state["matriz_vaciado_raw"]
    score = state["score"]
    revision = state["revision"]
    warning = state["warning"]
    intentos = state["intentos"]
    comentarios_revision = state["comentarios_revision"]

    # Normaliza la salida del codificador:
    # - si viene 1 fila como dict -> [dict]
    # - si ya viene como lista -> lista
    # - cualquier otro caso -> []
    if isinstance(raw, list):
        filas = raw
    elif isinstance(raw, dict):
        filas = [raw]
    else:
        filas = []

    matriz_vaciado_final: list[dict] = []
    for fila in filas:
        if not isinstance(fila, dict):
            continue
        matriz_vaciado_final.append(
            {
                **fila,
                "score_revision": score,
                "comentarios_revision": comentarios_revision,
                "revision_requiere_reintento": revision,
                "warning_revision": warning,
                "intentos_codificacion": intentos,
            }
        )

    return {"matriz_vaciado_final": matriz_vaciado_final}


# ---------------------------------------------------------------------------
# Registos de nodos del subgrafo
# ---------------------------------------------------------------------------
sub_graph.add_node("codificacion_cognitivas", observe_node(codificacion_cognitivas))
sub_graph.add_node("revision_codificacion", observe_node(revision_codificacion))
sub_graph.add_node("matriz_final", observe_node(matriz_final))

# ---------------------------------------------------------------------------
# Creacion de edges del subgrafo
# ---------------------------------------------------------------------------
sub_graph.add_edge(START, "codificacion_cognitivas")
sub_graph.add_edge("codificacion_cognitivas", "revision_codificacion")
sub_graph.add_conditional_edges(
    "revision_codificacion",
    ruta_revision,
    {
        "retry": "codificacion_cognitivas",
        "done": "matriz_final",
    },
)
sub_graph.add_edge("matriz_final", END)

# ---------------------------------------------------------------------------
# Compilacion del subgrafo
# ---------------------------------------------------------------------------
sub_graph_compiled = sub_graph.compile()
