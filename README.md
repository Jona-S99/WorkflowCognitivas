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

### Instalación con Docker en otro equipo

Consulta [DOCKER.md](DOCKER.md) para instalar con Docker Compose, configurar OpenAI o un motor local, conservar proyectos y trasladar respaldos entre equipos. El repositorio incluye `Dockerfile`, `compose.yaml` y `.dockerignore`.

Con Docker iniciado y `.env` configurado:

```bash
docker compose up -d --build --wait
```

Abre `http://localhost:8001`. No necesitas instalar Python ni `uv` en el equipo anfitrión.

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
uv run uvicorn app.main:app --reload --port 8001
```

Luego abre:

- `http://127.0.0.1:8001/` para la página principal
- `http://127.0.0.1:8001/projects` para crear o abrir un proyecto y acceder a su configuración

### Observabilidad opcional

Si quieres ver trazas con Phoenix, puedes levantarlo con:

```bash
bash observabilidad/start_phoenix.sh
```

Activa `PHOENIX_ENABLED=true` en el entorno o `.env` y reinicia FastAPI. Sin Docker, el destino predeterminado es `http://localhost:6006/v1/traces`; puedes cambiarlo con `PHOENIX_COLLECTOR_ENDPOINT`. En Docker Compose, el destino predeterminado es `http://host.docker.internal:6006/v1/traces`, para llegar al Phoenix del host. No se modifica tu `.env` automáticamente.

En Phoenix abre el proyecto **CodificacionCognitivas** y muestra **todos los spans**. La vista agrupa las llamadas al modelo dentro de sus nodos de LangGraph, como `nodo.extractor_preguntas`. Cada nodo y cada intento de inferencia se exporta una sola vez, al finalizar (`batch=False`), con su duración, entrada y salida. Mientras una operación siga abierta, su span aún no aparecerá en Phoenix; los nodos ya terminados sí aparecen sin esperar al final de la entrevista. Un filtro de solo raíces puede ocultar ese progreso porque el span raíz termina al finalizar el grafo.

Los spans `nodo.*` muestran entradas, salidas y duración de los nodos; los spans `llm.extraction`, `llm.coding` y `llm.review` muestran el prompt enviado, esquema de salida, modelo, intento, respuesta, `finish_reason` y tokens cuando el motor los informa. La respuesta completa aparece cuando finaliza esa llamada, sin esperar a las demás; no se transmite token por token. Las llamadas automáticas del SDK permanecen excluidas: las trazas manuales ocultan la credencial activa y no registran cuerpos de excepciones HTTP. Los fallos de inicialización generan una advertencia fija en el log del servidor. Al cerrar FastAPI se vacían las trazas pendientes.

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

## Persistencia y proyectos

La aplicación usa SQLite con SQLAlchemy y migraciones Alembic. La base de datos se crea y actualiza al iniciar FastAPI, sin levantar un servidor de base de datos adicional.

```text
data/
  workflow.sqlite3                    # proyectos, documentos, ejecuciones y resultados
  projects/<id>/transcripciones/       # documentos originales
  projects/<id>/csv/                   # pautas cargadas
  projects/<id>/markdown/              # conversiones derivadas
  projects/<id>/resultados/<job_id>/    # matrices XLSX de cada ejecución
```

En `/projects` puedes crear y abrir estudios. Cada proyecto conserva su nombre, descripción, contexto e insumos. El contexto se guarda automáticamente; si falla, aparece un mensaje con la opción de reintentar. El historial permite consultar el estado de ejecuciones anteriores y descargar sus matrices. La configuración capturada en una ejecución, sus logs, los resultados estructurados y el Markdown se conservan en SQLite. Las preferencias del próximo trabajo siguen en el navegador y las credenciales permanecen en memoria.

Antes de extraer, cada entrevista debe contener una tabla con los encabezados **Aplicada**, **Pregunta** y **Transcripción** (puede haber tablas de metadatos antes). Solo se envían al extractor las filas con `1` en Aplicada, quitando únicamente espacios exteriores de la marca. Una celda vacía excluye la fila; cualquier otra marca es inválida. Se conservan completas la pregunta y la interacción de cada fila aplicada, en su orden original, sin modificar el documento original. Se excluyen los títulos de módulo y «Observaciones finales»; un sondeo aplicado puede procesarse aunque su pregunta evaluada no lo esté. La pauta CSV sigue definiendo identificadores, orden y grupos.

La extracción es híbrida: conserva las filas estructuradas con una referencia de tabla/fila y resuelve con Python los IDs inequívocos al inicio de la pregunta. Admite IDs con guiones bajos escapados, sin modificar el texto original. Los IDs explícitos ajenos a la pauta se excluyen. Para filas sin ID o con varias entradas posibles, consulta al modelo de extracción una fila por llamada: envía la pregunta, las referencias candidatas y las referencias de vecinos identificados; no envía las transcripciones, el libro de códigos ni el contexto del estudio. El modelo devuelve únicamente la referencia de origen, el estado de la asociación y la referencia de pauta. Python valida las referencias y recupera los textos originales para construir `bloque_preguntas`. Una asociación ambigua detiene esa entrevista con una indicación para corregir el ID o la pauta; el modelo también puede identificar explícitamente una fila fuera de pauta.

Se aceptan pautas agrupadas con columnas `evaluadas;sondeos` e IDs separados por comas en cada celda. También se acepta `item;tipo_pregunta`: las evaluadas consecutivas y los sondeos que les siguen forman un grupo; una evaluada posterior a un sondeo inicia el siguiente. Si se necesita otra agrupación, usa el formato agrupado. Un ID de sondeo listado una vez en cada uno de varios grupos comparte su pregunta y transcripción completas con todos esos grupos, sin consultar al modelo cuando la fila tiene el ID explícito. Si una fila sin ID se identifica mediante el modelo como ese sondeo, Python también recupera todas sus asociaciones. Los IDs repetidos de evaluadas, los usados a la vez como evaluada y sondeo y los duplicados dentro de un mismo grupo siguen requiriendo desambiguación. La salida respeta el orden de grupos e IDs de la pauta y conserva, dentro de cada entrada, las apariciones repetidas de la entrevista en su orden de origen. El registro cuenta filas de origen resueltas, aunque un sondeo se comparta entre varios grupos, y muestra `Extracción híbrida: filas=...; Python=...; consultas LLM=...; fuera de pauta=...; grupos=...`, seguido de las referencias excluidas. Si todos los IDs son inequívocos o corresponden a sondeos compartidos, la extracción de la entrevista no llama al modelo; la comprobación sintética inicial del motor sigue verificando las tres etapas.

La validación reúne los problemas por archivo e indica tabla, fila e identificador cuando está disponible: transcripción sin `1`, marca inválida, `1` sin pregunta o transcripción, ausencia de tabla o de filas aplicadas y celdas ambiguas. La entrevista afectada queda con error en el estado y el registro; las demás continúan. No se admite el procesamiento de documentos sin Aplicada. DOCX se lee directamente; DOC requiere LibreOffice (`soffice`/`libreoffice`) o `textutil` en macOS, trabajando sobre una copia temporal; PDF usa la reconstrucción de celdas de Docling. Si la conversión no conserva una estructura fiable, se solicita corregir el archivo o usar DOCX. En PDF deben repetirse los tres encabezados en las tablas que continúan en otra página.

Las transcripciones se organizan en **Pendientes** y **Codificadas**, con búsqueda por nombre y páginas de 20 entrevistas. «Codificar pendientes» procesa únicamente entrevistas nuevas, fallidas o interrumpidas; las completadas permanecen disponibles con su último resultado válido. En Codificadas puedes seleccionar entrevistas para volver a codificarlas con los insumos actuales. La selección persiste al buscar o cambiar de página y se limpia al cambiar de pestaña o iniciar el trabajo. Si una recodificación falla, la entrevista vuelve a Pendientes y conserva el resultado válido anterior. Cambiar la pauta, el contexto o el libro de códigos no recodifica automáticamente las entrevistas.

`POST /workflow/start` acepta `mode: "pending"` (predeterminado) o `mode: "selected"` con `document_ids`. El servidor resuelve las pendientes y valida toda la selección antes de crear la ejecución. `GET /upload/state` incluye estados, contadores y enlaces al último resultado. Los proyectos anteriores se clasifican a partir de sus ejecuciones y resultados existentes, sin migración adicional.

Cada ejecución captura el contexto, la pauta y los nombres y hashes de las entrevistas utilizadas. Los archivos y resultados quedan separados por proyecto y las exportaciones por ejecución. Eliminar un insumo lo retira de la selección activa y conserva su archivo físico para el historial. Eliminar un proyecto borra definitivamente su registro, documentos, contexto, ejecuciones, logs y resultados de SQLite, además de su carpeta completa de archivos (incluidos insumos retirados y matrices anteriores). La interfaz pide confirmar esta acción irreversible. Las copias de respaldo y los originales externos conservados durante la importación no se eliminan. El duplicado por SHA-256 se verifica dentro de cada proyecto y tipo de archivo.

Al arrancar por primera vez, los documentos de `app/docs/transcripciones`, las pautas de `app/docs/csv` y el contenido Markdown existente se importan a un «Proyecto importado», conservando los originales. Las matrices previas en `matriz_vaciado/` permanecen allí; no se les inventa una ejecución histórica. Los proyectos del antiguo prototipo en `sessionStorage` no tenían archivos asociados y no se importan automáticamente.

La ejecución sigue en un hilo del proceso: cerrar la pestaña no detiene el trabajo. Si se cierra el servidor, al arrancar nuevamente las ejecuciones activas quedan como `interrupted` y mantienen los resultados ya guardados. Puedes iniciar otra codificación; esta implementación no reanuda un nodo de LangGraph desde un checkpoint.

Usa una sola instancia de Uvicorn, con un solo worker. El coordinador admite una ejecución activa a la vez y bloquea cambios de insumos o eliminación del proyecto que se está procesando. La base tiene claves foráneas activadas, modo WAL y espera de bloqueo de 30 segundos.

Para elegir otra carpeta, define `WORKFLOW_DATA_DIR` **en el entorno del proceso**, antes de iniciar la app:

```bash
WORKFLOW_DATA_DIR=/ruta/datos uv run uvicorn app.main:app --reload --port 8001
```

Los registros contienen rutas absolutas a los archivos: restaura las copias en la misma ubicación. Para respaldar todo el trabajo, detén la aplicación y copia la carpeta de datos completa, incluyendo los archivos binarios. `data/` está excluida de Git.

Al iniciar, la aplicación crea automáticamente las tablas de una base nueva a partir de los modelos de `app/database.py`. No se requieren archivos de migraciones. Esta inicialización crea tablas faltantes; no actualiza la estructura de tablas existentes.

## Variables de clasificación por proyecto

En la configuración, abre **Variables de clasificación** (opcional), junto a las transcripciones. Puedes crear, renombrar y ampliar variables de selección única, número o texto en cualquier momento. Completa la tabla por caso o selecciona varios casos para asignar un mismo valor. La selección se mantiene entre páginas y búsquedas. Los cambios se guardan al salir de la celda; un valor vacío significa sin completar y un cero es un número válido. El indicador de avance cuenta los casos con todas las variables completas.

Las variables y valores persisten en SQLite, separados de la codificación. Añadir o corregir clasificación no requiere ejecutar agentes y no envía esos atributos a la IA. Recodificar conserva la clasificación del mismo documento. Cambiar el tipo, quitar opciones utilizadas o eliminar variables con datos requiere confirmar la pérdida de valores. Una edición desactualizada se rechaza para evitar guardar con una definición anterior.

Junto a cada descarga de resultados (también en el historial), **Exportar con clasificación** permite elegir variables y revisar sus valores antes de descargar. El nuevo XLSX repite los atributos en todas las filas e incluye `caso_id`, `nombre_archivo`, columnas `clasificacion:<nombre>` y una hoja con las definiciones. Los números se exportan como números y los valores sin completar quedan vacíos. Se utilizan los valores vigentes al descargar, incluso para ejecuciones históricas. El resultado original y su archivo XLSX permanecen intactos. Retirar un documento conserva sus atributos para las exportaciones históricas; cargarlo nuevamente crea un caso nuevo.

API: `GET /api/projects/{id}/classification`; `POST .../classification/variables`; `PATCH` y `DELETE .../classification/variables/{variable_id}`; `PUT .../classification/variables/{variable_id}/values` acepta `document_ids`, `version` y `value` (`null` para vaciar). Las modificaciones de definición y valores requieren la versión vigente; las pérdidas de datos requieren `confirm_loss`. `GET .../results/{result_id}/classification-preview` devuelve los valores del caso y `GET .../results/{result_id}/classification-export?variable_ids=<id>` genera el Excel, repitiendo `variable_ids` para seleccionar varias variables. Las tablas nuevas se crean automáticamente al iniciar sin alterar las tablas ni las matrices existentes.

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

Si existe una clave del servidor aplicable, la pantalla muestra «Credencial configurada en el servidor» y oculta el campo. Esto no garantiza que la clave sea válida. Si no hay una credencial del servidor aplicable, la pantalla solicita directamente una API key tanto para OpenAI como para local, sin selector de autenticación. La credencial administrada no se reutiliza en otros destinos. Sin autenticación no se envía encabezado Authorization. No se admiten credenciales incrustadas, parámetros ni fragmentos en URLs y no se siguen redirecciones del servidor de inferencia.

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
- Las matrices se exportan a `data/projects/<id>/resultados/<job_id>/<entrevista>.xlsx`.

### API

`GET /workflow/inference-capabilities` informa disponibilidad de credenciales, URL local administrada y perfiles; nunca devuelve claves.

`POST /workflow/local-models` consulta el catálogo `/models` del servidor local seleccionado y devuelve sus identificadores. La configuración muestra estos modelos en listas por etapa, consulta al cambiar de servidor y permite actualizar la lista. El servidor debe estar encendido; la disponibilidad y la compatibilidad de cada modelo dependen del motor.

`POST /workflow/test-inference` acepta las mismas opciones de inferencia que `/workflow/start` y devuelve `success` y resultados por etapa (`extraction`, `coding`, `review`).

Ejemplo de `POST /workflow/start` local sin autenticación:

```json
{
  "project_id": "ID-del-proyecto",
  "contexto_estudio": "Objetivo, población y criterios de análisis",
  "inference": {
    "mode": "local",
    "profile": "omlx",
    "base_url": "http://localhost:8000/v1",
    "extraction_model": "nombre-del-modelo-instalado",
    "coding_model": "nombre-del-modelo-instalado",
    "review_model": "nombre-del-modelo-instalado",
    "local_concurrency": 1,
    "authentication": "none"
  }
}
```

Para claves web, agrega `api_key` al cuerpo, fuera de `inference`. Se ignora si hay una credencial del servidor aplicable o si local usa autenticación «Ninguna». No incluyas claves en URLs. Las solicitudes de inicio deben incluir `project_id`. Si omites `inference`, se usan OpenAI y los modelos iniciales. `GET /workflow/status?project=<id>` devuelve el último estado persistido del proyecto, con su configuración de inferencia sin secretos. Los endpoints `/upload/*` requieren `?project=<id>`; cada proyecto tiene sus propias transcripciones y pauta.

`GET/POST /api/projects` lista y crea proyectos; `GET/PATCH/DELETE /api/projects/<id>` permite consultarlos, guardar el contexto y eliminarlos definitivamente. `GET /api/projects/<id>/executions` devuelve el historial y `GET /api/projects/<id>/executions/<job_id>/results` devuelve las filas, el Markdown y los enlaces de descarga de las matrices.

### Acceso desde Docker

`localhost` dentro de un contenedor identifica al contenedor, no a tu equipo. Para un motor en el host, Docker Desktop suele permitir `http://host.docker.internal:11434/v1`; en Linux configura el acceso al host (por ejemplo, `host.docker.internal:host-gateway`) o usa el nombre del servicio si el motor comparte una red Docker. Configura tanto la URL administrada como la seleccionada en la pantalla para que coincidan cuando quieras usar la clave local del servidor.

El despliegue Docker se describe en [DOCKER.md](DOCKER.md). La app no incorpora autenticación de usuarios, fragmentación automática de entrevistas largas ni mezclas local/nube por etapa. Un despliegue compartido debe usar HTTPS y el control de acceso del entorno del equipo.

## Verificación

```bash
uv run python -m unittest discover -s tests -v
node --test tests/test_inference_ui.cjs
node --check app/static/js/inference.js
```

Las pruebas de persistencia usan SQLite y archivos temporales reales, sin modificar los proyectos del usuario. Cubren migraciones, recuperación tras reinicio, aislamiento entre proyectos, sustitución de pautas, descarga de resultados y exclusión de claves de la base de datos.

La suite de inferencia usa clientes simulados y el contrato HTTP real de LangChain sin acceder a proveedores. Cubre configuración, secretos por destino y solicitud, esquemas y modelos, errores, reintentos, concurrencia con 20 y 40 bloques, orden, consolidación, XLSX, trazas y comportamiento de preferencias. Las pruebas de interfaz ejecutan el JavaScript con un DOM simulado; no sustituyen una inspección visual.

Verificado en esta entrega: macOS con Python 3.13, FastAPI 0.135.2, LangGraph 1.1.3 y langchain-openai 1.1.11. No se verificaron versiones reales de Ollama, llama.cpp u oMLX: la consulta a los motores locales no se autorizó en la sesión. Se verificó en Brave la creación de proyectos, la recuperación del contexto al recargar y el historial vacío en escritorio. La revisión móvil queda pendiente. Usa el botón de prueba contra tu servidor antes de procesar documentos.

## Notas de uso

- El flujo espera al menos una transcripción y una pauta CSV cargadas en el proyecto seleccionado.
- El contexto del estudio se envía desde la interfaz antes de iniciar la codificación.
- Si un archivo ya existe con el mismo hash, la carga se rechaza como duplicado.

## Licencia y autoría

Este proyecto fue creado originalmente por Jona-S99.

El código se distribuye bajo licencia MIT. Puedes usarlo, copiarlo,
modificarlo y distribuirlo, siempre que conserves el aviso de copyright y la
licencia incluida en este repositorio. Revisa `LICENSE` y `NOTICE` para más
detalle.


### Libro de códigos por proyecto

La **pauta de preguntas CSV** define IDs, orden y agrupación de evaluadas y sondeos. El **libro de códigos** define las etiquetas disponibles, sus definiciones y macrocategorías. El libro predeterminado conserva las 27 entradas originales y no requiere pasos adicionales.

En Configuración, después de los archivos de entrada, puedes descargar una plantilla ya completada y seleccionar «Usar libro personalizado». Edita el CSV con las columnas obligatorias `codigo,definicion,macrocategoria`: UTF-8 con o sin BOM, separado por coma o punto y coma; entrecomilla campos que contienen separadores o saltos de línea. Se ignoran filas vacías y columnas adicionales. Los campos obligatorios no pueden estar vacíos; los encabezados y códigos no pueden repetirse. Los códigos se comparan sin distinguir mayúsculas ni espacios exteriores para detectar duplicados, y se conserva su escritura aceptada.

Un libro válido se activa al cargarlo y **reemplaza completamente** al predeterminado. Una carga inválida muestra filas y columnas con errores y conserva el libro anterior. Puedes volver al predeterminado y reutilizar después el personalizado guardado. Seleccionar personalizado sin un archivo válido bloquea el inicio. Durante la ejecución no se puede cambiar el libro.

Cada ejecución conserva el catálogo, origen, nombre y hash utilizados al iniciar. Los trabajos históricos sin esa información muestran «No registrado». Codificador y revisor reciben solo códigos y definiciones; Python valida las etiquetas exactas y asigna macrocategorías mediante un join muchos a uno que conserva el orden. Los códigos inválidos admiten dos correcciones adicionales, independientes de las revisiones de calidad; si persisten, la entrevista no se exporta.

En **Contexto para los agentes → Preguntas que reciben código** puedes elegir **Solo evaluadas** (predeterminado) o **Evaluadas y sondeos**. En el primer modo, los sondeos conservan comentarios, extractos y reflexión, con código y macrocategoría vacíos. En el segundo, cada sondeo también debe recibir una etiqueta exacta del libro y su macrocategoría correspondiente. Los bloques con solo sondeos siguen la misma selección. El contexto escrito orienta la interpretación; la selección determina qué tipos de pregunta reciben código.

La selección se guarda por proyecto y se bloquea durante la codificación. Cada ejecución captura su política y la muestra en el historial; cambiarla después no modifica resultados anteriores ni inicia una recodificación. Para aplicar el nuevo modo a entrevistas ya completadas, selecciónalas en **Codificadas** y vuelve a codificarlas. Los proyectos y trabajos anteriores conservan el modo **Solo evaluadas**; al iniciar la aplicación, la base de datos se actualiza automáticamente sin borrar sus datos.

API de alcance: `PATCH /api/projects/{id}` con `{"coding_policy":{"code_probes":true}}` guarda la opción sin modificar el contexto; enviar solo `context` conserva la opción. `/workflow/start` acepta esa misma política y la captura en los insumos de la ejecución; si se omite, utiliza la guardada en el proyecto. El historial devuelve `coding_policy` por ejecución.

API: `GET /api/codebooks/template`; `GET /api/projects/{id}/codebook` para consultar; `POST` a la misma ruta con multipart `file` para validar y activar; `PATCH` con `{"mode":"default"}` o `{"mode":"custom"}` para seleccionar. `/upload/csv` sigue dedicado exclusivamente a la pauta. El inicio resuelve siempre la configuración persistida y no admite catálogos enviados por el cliente.
