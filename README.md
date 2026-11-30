# Workflow Cognitivas

Aplicación web en Python para apoyar la codificación de entrevistas cognitivas a partir de transcripciones, una pauta CSV y un contexto de estudio. La interfaz permite cargar archivos, convertir documentos a Markdown y ejecutar un workflow con agentes que extraen bloques de preguntas, codifican cada bloque y revisan la calidad de la codificación antes de consolidar el resultado final.

## Qué es y qué hace

Este proyecto expone una app con FastAPI y una interfaz HTML/Jinja para:

- subir transcripciones en `.pdf`, `.doc` o `.docx`
- subir una pauta en `.csv`
- convertir los documentos a Markdown
- ejecutar un grafo de trabajo con LangGraph
- codificar preguntas evaluadas y sondeos con OpenAI o motores locales compatibles con OpenAI
- revisar la calidad de la codificación y consolidar una matriz final
- consultar el estado del proceso desde la interfaz o por API

La lógica principal vive en `app/workflow/` y el frontend en `app/templates/` y `app/static/`.

## Cómo se ejecuta

### Requisitos

- Python 3.13
- `uv`
- una API key de OpenAI, o un servidor local con Chat Completions y JSON Schema
- los motores locales y sus modelos se instalan y ejecutan por separado

### Instalación recomendada con `uv`

```bash
uv sync
```

### Levantar la aplicación

```bash
uv run uvicorn app.main:app --reload
```

Luego abre:

- `http://127.0.0.1:8000/` para la página principal
- `http://127.0.0.1:8000/config` para la pantalla de configuración y carga

### Observabilidad opcional

Si quieres ver trazas con Phoenix, puedes levantarlo con:

```bash
bash observabilidad/start_phoenix.sh
```

Activa `PHOENIX_ENABLED=true` en el entorno o `.env` y reinicia FastAPI para enviar trazas a `http://localhost:6006/v1/traces`. La inicialización ocurre una vez al arrancar. Las trazas del grafo conservan la relación entre bloques; las llamadas internas al modelo se excluyen de las trazas para evitar publicar credenciales o cuerpos de error del proveedor.

## Estructura general del proyecto

```text
app/
  main.py                  # API, UI y disparo del workflow
  templates/               # Vistas HTML
  static/                  # CSS y otros recursos estáticos
  workflow/                # Grafo principal, subgrafo y conversiones
observabilidad/            # Script para levantar Phoenix usando docker
pyproject.toml             # Dependencias y metadatos del proyecto
uv.lock                    # Lockfile de dependencias
```

Dentro de la ejecución, el proyecto usa estas carpetas de trabajo:

```text
app/docs/transcripciones   # documentos cargados por el usuario
app/docs/csv               # pauta CSV
app/docs/markdown          # conversiones a Markdown
```

## Flujo general del grafo

```mermaid
flowchart TD
    A[Configuración y credencial por ejecución] --> B[Prueba sintética de las tres etapas]
    B --> C[Convertir una entrevista a Markdown]
    C --> D[Extraer bloques desde Markdown y CSV]
    D --> E[Coordinador batch: concurrencia efectiva]
    E --> F[Codificar cada bloque]
    F --> G[Revisar bloque]
    G --> H{Reintentar?}
    H -- Sí, hasta dos reintentos --> F
    H -- No --> I[Reunir bloques en orden una sola vez]
    I --> J[Consolidar y exportar XLSX]
    J --> K[Siguiente entrevista]
    K --> C
```

## Motores, modelos y credenciales

Copia `.env.example` a `.env` y configura solo lo que necesites. FastAPI lee la configuración al arrancar: las variables del proceso tienen prioridad sobre `.env`, incluso cuando están vacías. Los valores vacíos se consideran ausentes. Reinicia la aplicación al cambiar estas variables; no se escriben claves desde la web.

| Variable | Uso |
| --- | --- |
| `OPENAI_API_KEY` | Exclusivamente OpenAI. Si falta, se solicita en la pantalla. |
| `LOCAL_LLM_BASE_URL` | URL base administrada, incluyendo `/v1`. |
| `LOCAL_LLM_API_KEY` | Credencial local, enviada únicamente a la URL administrada exacta. Requiere `LOCAL_LLM_BASE_URL`. |
| `PHOENIX_ENABLED` | `true` para activar observabilidad; desactivada inicialmente. |

En `/config` elige OpenAI o local, perfil y modelos de extracción, codificación y revisión. OpenAI conserva inicialmente `gpt-5-mini`, `gpt-5` y `gpt-5`. El botón «Usar modelo de extracción en las tres etapas» permite compartir un modelo. Para local debes indicar los nombres exactos de modelos disponibles en tu servidor.

| Perfil local | URL inicial editable |
| --- | --- |
| Ollama | `http://localhost:11434/v1` |
| llama.cpp | `http://localhost:8080/v1` |
| oMLX | `http://localhost:8000/v1` |
| Compatible con OpenAI | `http://localhost:8080/v1` |

Las URLs son valores iniciales; el puerto depende de cómo hayas iniciado el motor. Se exige Chat Completions con `response_format.type=json_schema`, esquema estricto y respuestas válidas para los tres modelos Pydantic. La aplicación no descarga modelos ni administra sus procesos. No hay cambio automático a OpenAI cuando falla un motor local.

Si existe una clave del servidor aplicable, la pantalla muestra «Credencial configurada en el servidor» y oculta el campo. Esto no garantiza que la clave sea válida. Para una URL local diferente se elige «Ninguna» o «API key»: la credencial administrada no se reutiliza en otros destinos. Sin autenticación no se envía encabezado Authorization. No se admiten credenciales incrustadas, parámetros ni fragmentos en URLs y no se siguen redirecciones del servidor de inferencia.

Las claves introducidas en la web permanecen en memoria, separadas por proveedor y URL, mientras la página está abierta. Pueden reutilizarse en varios trabajos, pero al recargar deben ingresarse de nuevo. Nunca se guardan en `.env`, variables del proceso, `localStorage` o `sessionStorage`, ni se devuelven en el estado del trabajo. Las preferencias sin secretos sí se guardan en `localStorage` con versión y recuperación ante datos inválidos. El estado muestra por separado la configuración capturada al iniciar el trabajo; editar preferencias no modifica el trabajo activo.

«Probar conexión y modelos» envía únicamente contenido sintético y muestra un resultado por etapa. Esta misma prueba se ejecuta al arrancar cada trabajo, antes de leer o convertir documentos. En OpenAI consume uso de la API. Si falla, no se procesan las entrevistas.

### Concurrencia y errores

- Las entrevistas se procesan una por una.
- En local, «Bloques simultáneos» comienza en 1 y admite de 1 a 256. Cada tarea completa codificación, revisión y sus reintentos antes de liberar su lugar.
- En OpenAI, el límite equivale al número de bloques extraídos de la entrevista, sujeto a los límites del servicio.
- El coordinador utiliza `batch`, conserva el orden de entrada y reúne resultados una sola vez. Si un bloque falla, espera a que terminen las tareas lanzadas, marca la entrevista con error y continúa con la siguiente.
- Este límite controla las solicitudes de la aplicación. El motor administra memoria, carga de modelos y paralelismo efectivo.
- Local usa un timeout de 600 segundos por solicitud y hasta dos reintentos para conexión, timeout, límites y errores transitorios. Estos reintentos son independientes de los dos reintentos de revisión cognitiva.
- Se distinguen errores de autenticación, conexión, incompatibilidad de esquema y truncamiento sin publicar cuerpos de error del proveedor.
- Las matrices se exportan a `matriz_vaciado/<entrevista>.xlsx`.

### API

`GET /workflow/inference-capabilities` informa disponibilidad de credenciales, URL local administrada y perfiles; nunca devuelve claves.

`POST /workflow/test-inference` acepta las mismas opciones de inferencia que `/workflow/start` y devuelve `success` y resultados por etapa (`extraction`, `coding`, `review`).

Ejemplo de `POST /workflow/start` local sin autenticación:

```json
{
  "contexto_estudio": "Objetivo, población y criterios de análisis",
  "inference": {
    "mode": "local",
    "profile": "ollama",
    "base_url": "http://localhost:11434/v1",
    "extraction_model": "nombre-del-modelo-instalado",
    "coding_model": "nombre-del-modelo-instalado",
    "review_model": "nombre-del-modelo-instalado",
    "local_concurrency": 1,
    "authentication": "none"
  }
}
```

Para claves web, agrega `api_key` al cuerpo, fuera de `inference`. Se ignora si hay una credencial del servidor aplicable o si local usa autenticación «Ninguna». No incluyas claves en URLs. Las solicitudes antiguas con solo `contexto_estudio` conservan OpenAI y los modelos iniciales; necesitan su clave del servidor o `api_key`. `GET /workflow/status` conserva el progreso y añade `inference`, sin secretos.

### Acceso desde Docker

`localhost` dentro de un contenedor identifica al contenedor, no a tu equipo. Para un motor en el host, Docker Desktop suele permitir `http://host.docker.internal:11434/v1`; en Linux configura el acceso al host (por ejemplo, `host.docker.internal:host-gateway`) o usa el nombre del servicio si el motor comparte una red Docker. Configura tanto la URL administrada como la seleccionada en la pantalla para que coincidan cuando quieras usar la clave local del servidor.

Esta entrega no construye el despliegue Docker, autenticación de usuarios, fragmentación automática de entrevistas largas ni mezclas local/nube por etapa. Un despliegue compartido debe usar HTTPS y el control de acceso del entorno del equipo.

## Verificación

```bash
uv run python -m unittest discover -s tests -v
node --test tests/test_inference_ui.cjs
node --check app/static/js/inference.js
```

La suite usa clientes simulados y el contrato HTTP real de LangChain sin acceder a proveedores. Cubre configuración, secretos por destino y solicitud, esquemas y modelos, errores, reintentos, concurrencia con 20 y 40 bloques, orden, consolidación, XLSX, trazas y comportamiento de preferencias. Las pruebas de interfaz ejecutan el JavaScript con un DOM simulado; no sustituyen una inspección visual.

Verificado en esta entrega: macOS con Python 3.13, FastAPI 0.135.2, LangGraph 1.1.3 y langchain-openai 1.1.11. No se verificaron versiones reales de Ollama, llama.cpp u oMLX: la consulta a los motores locales no se autorizó en la sesión. La revisión visual en escritorio y móvil queda pendiente porque el navegador de verificación no estuvo disponible. Usa el botón de prueba contra tu servidor antes de procesar documentos.

## Notas de uso

- El flujo espera al menos un documento cargado en `app/docs/transcripciones/` y un CSV en `app/docs/csv/`.
- El contexto del estudio se envía desde la interfaz antes de iniciar la codificación.
- Si un archivo ya existe con el mismo hash, la carga se rechaza como duplicado.

## Licencia y autoría

Este proyecto fue creado originalmente por Jona-S99.

El código se distribuye bajo licencia MIT. Puedes usarlo, copiarlo,
modificarlo y distribuirlo, siempre que conserves el aviso de copyright y la
licencia incluida en este repositorio. Revisa `LICENSE` y `NOTICE` para más
detalle.
