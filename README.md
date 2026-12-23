# Diagnóstico de red

El servicio escucha en el puerto 32111 y mantiene en memoria la última medición válida.

- `GET /health` comprueba el servidor HTTP sin tráfico externo.
- `GET /` devuelve los campos de red y velocidad, `measured_at`, `age_seconds`,
  `running` y `last_error`. Hasta la primera medición o tras reiniciar, los
  campos de medición son nulos. Las consultas nunca inician una prueba.
- `POST /measure` requiere origen interno y cabecera `X-API-Key`. Dos peticiones
  concurrentes esperan el mismo resultado. Una única instancia Flask con hilos
  comparte la caché y el trabajo en curso.

El servicio comprueba `/network/switch-guard` de media-streaming antes de
empezar, periódicamente durante la medición y al finalizar. Si hay reproducción
responde 409. Si el estado es desconocido responde 503. El diagnóstico se ejecuta
en un proceso con presupuesto de 60 segundos y consultas externas acotadas.
Un fallo del proveedor devuelve 502 y un agotamiento del plazo devuelve 504.
El resultado previo mantiene su fecha. No se programan pruebas periódicas.

## Instalación

Se usa Docker Compose v2.24 o posterior y la red externa `servi2-net`. La
configuración opcional reside en `/code/service_env/ext_web-check.env`.
Se puede establecer `EXT_WEB_CHECK_GUARD_URL` y `EXT_WEB_CHECK_API_KEY`.
Jenkins añade `compose.key.yml` si existe `/code/service_env/ext_web-check.key`,
que contiene solo la clave. Compose lo monta en modo lectura y la aplicación
usa `EXT_WEB_CHECK_API_KEY_FILE` con preferencia sobre la variable de clave.
Sin una clave disponible, el POST devuelve 503 y las lecturas siguen operativas.

La instalación conserva el puerto de lectura en la LAN. El diagnóstico usa
el acceso a internet del contenedor. La exclusión de mediciones se aplica a
esta instancia. Las sesiones que empiecen y terminen entre dos consultas del
estado de reproducción pueden pasar inadvertidas.

## Pruebas

`python -m unittest -q tests` usa solicitudes y procesos simulados. Jenkins
ejecuta estas pruebas con la red deshabilitada antes del despliegue. Dentro
del contenedor, `python /tests/tests.py --health` solo consulta el servidor local.
