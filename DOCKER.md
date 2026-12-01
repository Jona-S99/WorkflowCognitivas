# Instalación con Docker

Esta instalación ejecuta la app y SQLite en un contenedor y admite entrevistas DOCX y PDF. El equipo nuevo solo necesita Docker: Python, `uv` y las dependencias de la app se instalan dentro de la imagen. Los proyectos y resultados se conservan en un volumen independiente del contenedor.

## 1. Preparar el equipo

- Windows o macOS: instala y abre [Docker Desktop](https://docs.docker.com/desktop/). En Windows usa contenedores Linux y el backend WSL 2.
- Linux: instala [Docker Engine](https://docs.docker.com/engine/install/) y el [plugin Docker Compose](https://docs.docker.com/compose/install/linux/).
- Necesitas Internet para construir la imagen. OpenAI también requiere conexión durante el uso; un motor local se instala por separado.
- Docling incorpora dependencias de procesamiento de documentos y aprendizaje automático: la descarga y la imagen pueden ocupar varios GB. Reserva espacio suficiente. El consumo de memoria depende de los PDF; los modelos locales necesitan sus propios recursos adicionales.

Comprueba que Docker está iniciado:

```console
docker version
docker compose version
```

`docker version` debe mostrar tanto Client como Server. Los comandos siguientes se ejecutan en una terminal, dentro de la carpeta del proyecto, donde están `Dockerfile` y `compose.yaml`.

## 2. Copiar el proyecto al nuevo PC

Copia la carpeta del código o clona el repositorio. Incluye `app/`, `pyproject.toml`, `uv.lock`, `Dockerfile`, `compose.yaml`, `.dockerignore`, `LICENSE` y `NOTICE`. No necesitas copiar `.venv/`.

Una copia del código inicia una instalación vacía. Los datos de una instalación Docker anterior se trasladan siguiendo el apartado 7. La carpeta `data/` de una ejecución sin Docker no se importa automáticamente.

## 3. Configurar

Crea `.env` a partir del ejemplo. Si ya tienes `.env`, edítalo sin sobrescribirlo.

macOS / Linux:

```bash
cp .env.example .env
```

Windows PowerShell:

```powershell
Copy-Item .env.example .env
```

Para usar OpenAI, edita `.env`:

```dotenv
OPENAI_API_KEY=tu_clave_real
LOCAL_LLM_BASE_URL=
LOCAL_LLM_API_KEY=
APP_PORT=8001
```

También puedes dejar `OPENAI_API_KEY` vacía e ingresar la clave en la interfaz. No incluyas el archivo `.env` con claves al compartir el código. `.dockerignore` excluye las claves y los datos de la imagen.

`APP_PORT` es opcional y solo cambia el puerto del navegador. El puerto interno y la carpeta `/app/data` se mantienen fijos. Compose lee `.env`; las variables ya exportadas en la terminal tienen prioridad.

## 4. Construir y arrancar

```console
docker compose config --quiet
docker compose up -d --build --wait
docker compose ps
```

La primera construcción puede tardar varios minutos. Cuando el servicio aparezca como `healthy`, abre:

```text
http://localhost:8001
```

Si cambiaste `APP_PORT`, usa ese puerto. No necesitas ejecutar `uv sync`, iniciar Uvicorn ni crear la base de datos manualmente.

Para comprobar el flujo completo:

1. Abre `/projects` y crea un proyecto.
2. En su configuración, carga la pauta CSV y una entrevista con una tabla que incluya **Aplicada**, **Pregunta** y **Transcripción**, con `1` en las filas que se deben procesar.
3. Elige proveedor y modelos y usa **Probar conexión y modelos**. Con OpenAI esta prueba consume uso de la API.
4. Ejecuta la codificación y descarga la matriz XLSX.

Esta instalación admite DOCX y PDF: `.docx` se lee directamente y PDF se procesa con Docling. Los archivos antiguos `.doc` deben convertirse a DOCX antes de cargarlos. El primer PDF puede descargar modelos de Docling/OCR desde Internet. La caché se conserva en el volumen `model-cache`; Docker por sí solo no convierte este flujo en una instalación sin conexión.

Si una conversión PDF pierde la estructura de las tablas, la app rechaza el archivo y solicita corregirlo o usar DOCX.

## 5. Usar un motor local del equipo

El contenedor incluye la app; Ollama, llama.cpp, oMLX y sus modelos se ejecutan por separado. No se necesita GPU para arrancar la app.

Dentro del contenedor, `localhost` apunta al propio contenedor. Para acceder a Ollama instalado en el mismo PC, configura:

```dotenv
OPENAI_API_KEY=
LOCAL_LLM_BASE_URL=http://host.docker.internal:11434/v1
LOCAL_LLM_API_KEY=
```

Aplica el cambio:

```console
docker compose up -d --wait
```

En la web selecciona el proveedor local y escribe **la misma URL** y los nombres exactos de los modelos instalados. Una clave local del servidor solo se envía cuando la URL seleccionada coincide con la administrada. Si el motor exige clave, completa `LOCAL_LLM_API_KEY`.

Para llama.cpp cambia el puerto, por ejemplo a `8080`; para oMLX usa el puerto en que lo hayas iniciado. El motor debe admitir Chat Completions con JSON Schema estricto. Usa la prueba de conexión antes de enviar entrevistas.

Compose ya incluye `host.docker.internal:host-gateway` para acceder al host en Linux. El motor debe escuchar en una interfaz accesible desde Docker, y el firewall debe permitir esa conexión. Un servicio que escucha únicamente en `127.0.0.1` puede no ser accesible desde el contenedor. Configura el motor y restringe su acceso a los equipos que lo necesiten.

### Ver el proceso en Phoenix

Arranca Phoenix en el equipo anfitrión:

```bash
bash observabilidad/start_phoenix.sh
```

En el `.env` de esta Mac activa la observabilidad:

```dotenv
PHOENIX_ENABLED=true
PHOENIX_COLLECTOR_ENDPOINT=http://host.docker.internal:6006/v1/traces
```

Reconstruye la app tras actualizar el código con `docker compose up -d --build --wait`. Abre `http://localhost:6006`, entra en **CodificacionCognitivas** y muestra todos los spans, con actualización de la vista activa. Verás señales `.inicio` y `.esperando` durante la ejecución y las salidas al finalizar cada nodo o llamada. Evita filtrar solo spans raíz para seguir una entrevista que aún está ejecutándose. La respuesta del modelo se publica al terminar esa llamada; las señales de espera llegan cada 5 segundos. Si Phoenix está en otro equipo, usa su endpoint accesible en `PHOENIX_COLLECTOR_ENDPOINT`.

## 6. Comandos habituales

```console
# Ver estado y registros (Ctrl+C sale de los registros sin detener la app)
docker compose ps
docker compose logs --tail=100 -f app

# Detener conservando proyectos y resultados
docker compose stop

# Volver a iniciar
docker compose up -d --wait

# Aplicar cambios en .env
docker compose up -d --wait

# Actualizar después de copiar una nueva versión del código
docker compose up -d --build --wait

# Eliminar el contenedor y la red, conservando los volúmenes
docker compose down
```

Espera a que termine la codificación antes de detener o actualizar. Si se interrumpe el servidor, la app marca el trabajo como interrumpido al arrancar; no reanuda automáticamente la ejecución.

La app usa **un solo worker**. No escales el servicio a varias réplicas.

## 7. Respaldo y traslado de datos entre instalaciones Docker

El proyecto de Docker Compose se llama `workflowcognitivas`. Los volúmenes conservan sus nombres anteriores, definidos explícitamente para mantener los datos al cambiar el nombre del proyecto: `workflow-cognitivas_workflow-data` (SQLite, documentos y resultados) y `workflow-cognitivas_model-cache` (caché descargable). No uses `docker compose down -v`: elimina los datos y la caché.

### En el PC de origen

Espera a que termine cualquier trabajo. Detén la app y copia todos los datos, con el contenedor todavía creado:

```console
docker compose stop
docker compose cp app:/app/data ./respaldo-data
```

Usa un destino nuevo: `respaldo-data` no debe existir antes de copiar. Debe contener directamente `workflow.sqlite3`, `projects/` y cualquier otro archivo de datos. Después puedes iniciar de nuevo el origen con `docker compose up -d --wait`.

Traslada al nuevo PC el código y esa carpeta de respaldo completa. Transfiere las claves por separado si quieres reutilizarlas.

### En el PC de destino

Estos comandos son para una instalación nueva, sin proyectos que conservar. Coloca `respaldo-data/` junto a `compose.yaml`, crea `.env` y ejecuta:

```console
docker compose build
docker compose run --rm --no-deps --user root --volume "./respaldo-data:/restore:ro" app sh -c "cp -a /restore/. /app/data/ && chown -R app:app /app/data"
docker compose up -d --wait
```

Abre `/projects`, comprueba los proyectos y descarga un resultado histórico. No restaures encima de una base en uso ni mezcles respaldos con proyectos del destino. La caché de modelos se volverá a descargar si hace falta.

La app guarda rutas absolutas en SQLite. Este traslado funciona entre instalaciones de este Compose porque todas usan `/app/data`, aunque cambie la ubicación del proyecto en el PC. Un respaldo creado al ejecutar Python directamente, con rutas como `/Users/.../data` o `C:\...\data`, necesita una migración de rutas antes de usarlo en Docker; copiarlo al volumen no basta. Esta guía cubre una instalación nueva y traslados entre instalaciones Docker.

## 8. Llevar una imagen ya construida

Si ambos equipos tienen la misma arquitectura (por ejemplo, ambos x86-64), puedes evitar reconstruir la imagen en el destino:

```console
# Origen, después de docker compose build
docker image save -o workflowcognitivas.tar workflowcognitivas:local

# Destino, tras copiar el .tar y el proyecto y crear .env
docker image load -i workflowcognitivas.tar
docker compose up -d --no-build --wait
```

La imagen no contiene los proyectos, las claves ni la caché de modelos. Trasládalos como se indicó antes. Para pasar de Apple Silicon (ARM64) a un PC x86-64, construye la imagen en el destino con `docker compose up -d --build --wait`.

## 9. Problemas frecuentes y alcance

| Síntoma | Qué revisar |
| --- | --- |
| No conecta con Docker | Inicia Docker Desktop o el servicio Docker; comprueba que `docker version` muestre Server. |
| Puerto 8001 ocupado | Agrega `APP_PORT=8002` en `.env`, ejecuta `docker compose up -d --wait` y abre `http://localhost:8002`. |
| El contenedor sale o está `unhealthy` | Revisa `docker compose logs --tail=100 app`. Comprueba memoria, espacio y formato de las variables de `.env`. |
| Falló la construcción o la descarga de un PDF | Comprueba Internet, proxy y espacio disponible; vuelve a ejecutar el comando y revisa el error concreto. |
| No encuentra el motor local | Usa `host.docker.internal` en ambas configuraciones, revisa puerto, interfaz de escucha y firewall. |
| Tras editar `.env` sigue igual | Usa `docker compose up -d --wait`; `restart` no recrea las variables del contenedor. |
| No aparecen los proyectos previos | Clonar código no copia datos. Restaura el volumen correcto y mantén el nombre del proyecto de Compose. |

El puerto se publica únicamente en `127.0.0.1`, para usarlo desde el mismo equipo. La app no incorpora autenticación de usuarios. Un despliegue compartido necesita control de acceso y HTTPS antes de publicarse.

Phoenix queda desactivado en este Compose. El código actual envía trazas a `localhost:6006` dentro del contenedor; integrar un Phoenix externo requiere adaptar ese endpoint.

## Verificación realizada

Verificación inicial el 1 de diciembre de 2026 en macOS ARM64 con Docker (OrbStack): construcción de la imagen, arranque saludable, páginas HTTP, creación de proyectos, contexto, carga de archivos, lectura DOCX y respaldo/restauración en un volumen distinto con comprobación de las rutas de documentos. Se usaron datos sintéticos y ninguna credencial. No se ejecutó codificación contra proveedores reales ni conversión PDF con descarga de modelos. Windows y Linux no se probaron directamente.

En la imagen actual se comprobó el arranque de FastAPI, las respuestas HTTP, la lectura de una entrevista DOCX, la importación de Docling y la exclusión de la caché de instalación de `uv`.

Referencias: [uv en Docker](https://docs.astral.sh/uv/guides/integration/docker/), [redes de Compose](https://docs.docker.com/compose/how-tos/networking/) y [volúmenes de Docker](https://docs.docker.com/engine/storage/volumes/).
