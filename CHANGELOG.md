# Registro de cambios

Formato basado en [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/).
`main` es lo que está desplegado; las versiones se etiquetan desde la 1.0.0.

## [1.0.0] - 2026-12-29

### Agregado

- **Backend robusto para Render gratis + Neon.** El arranque ya no se cae si la
  base está apagada o tarda: las migraciones (Alembic) y la semilla corren en
  segundo plano con reintentos y espera creciente. Mientras la base no está
  lista, los endpoints responden 503 con `Retry-After` y cabeceras CORS.
- **`GET /vivo`** como health check de Render sin tocar la base; `/salud`
  mantiene su contrato. Así Neon no se despierta cada pocos segundos.
- **Migración inicial de Alembic** equivalente exacta a `app/models.py`, con
  bloqueo consultivo en Postgres, `stamp` para bases creadas con `create_all`
  y prueba de que modelos y migraciones no divergen.
- **Semilla atómica e idempotente** que completa lo que falte sin duplicar ni
  pisar cambios de coordinación.
- **Escucha de USGS sin consultar la base en cada ciclo**: recuerda en memoria
  los ids ya procesados (con tope), tolera fallos de sesión/red y hace rollback
  ante errores.
- **Reintentar ya no duplica.** La PWA manda una `Idempotency-Key` por acción y
  el servidor devuelve lo ya guardado. Antes, si se perdía la respuesta, un
  reintento creaba otro reporte o cerraba la solicitud de otra persona. La
  cabecera es opcional para los demás clientes.
- **Cola offline más segura:** espera creciente con `Retry-After`, tiempo límite
  de 75 s para el servidor dormido, reintento automático también en los
  formularios públicos y un solo envío a la vez entre pestañas. Las entregas sin
  sesión esperan a que vuelva a entrar su centro en lugar de descartarse.
- **Respaldo diario cifrado** (`respaldo.yml`): `pg_dump` cifrado con age,
  guardado 30 días, y `scripts/restaurar.sh` para recuperarlo.
- **Monitoreo cada 6 horas** que distingue dormido, vivo sin base y caído.
- **Guía de migración a Neon** (la base gratis de Render vence y se borra).
- Pool de Postgres con `pool_pre_ping`, `pool_recycle` de 280 s, pool pequeño,
  timeouts cortos y keepalives TCP, compatible con el endpoint `-pooler` de
  Neon. Apagado ordenado: cancela y espera tareas, y cierra el pool.
- **WhatsApp conectable por quien despliegue.** Handshake de verificación que
  Meta exige (`GET /api/v1/webhooks/whatsapp`), acuse de recibo opcional
  hacia quien escribe, y aviso en el arranque si la configuración quedó a
  medias. Se conecta un número propio con cuatro variables de entorno, sin
  tocar código — [guía](sistema-ayuda-nacional/docs/whatsapp-meta.md).
- **`GET /api/v1/config/integraciones`** — qué corre en modo real y qué en
  sandbox en un despliegue, sin devolver ningún secreto.
- **Renovación automática de JWT.** El login entrega acceso (12 h) y refresco
  (30 días) con rotación en cada uso; el nodo local renueva solo al recuperar
  conexión, cada 30 minutos y antes de vaciar la cola offline.
- **`GET /salud`** — consulta la base y responde 503 si no contesta, para
  monitoreo externo. Con workflow de disponibilidad.
- **`docker compose up`** levanta PostGIS, backend y PWA juntos.
- **Capas WMS/WFS** sobre PostGIS servidas por GeoServer, como vistas de las
  tablas reales. Opcionales: sin `VITE_WMS_URL` el mapa queda igual.
- **`SECURITY.md`** — canal privado de reporte, alcance, datos personales
  campo por campo, y la política de no manejar dinero.
- **Guías**: monitoreo, GeoServer + PostGIS, conexión de WhatsApp.
- Diagramas de flujo en los tres READMEs.

### Corregido

- **El broadcast de WebSocket retira clientes muertos** sin cortar el envío al
  resto y los envíos tienen timeout para no colgarse con un cliente lento.
- **`GET /api/v1/reportes` exponía el teléfono de quien reportó por
  WhatsApp.** El endpoint es público a propósito (la cola de verificación
  debe ser auditable), pero devolvía `id_externo`, que para ese canal es el
  número de quien escribió. El número se sigue guardando; ya no sale por la
  API ni por el WebSocket.

### Seguridad

- **PyJWT 2.13 → 2.15**: 15 vulnerabilidades conocidas en la librería que
  valida los tokens de autenticación. Con esto, `pip-audit` sobre el backend
  y `npm audit` sobre el frontend dan cero.
- **El guardia de producción ahora exige un `JWT_SECRET` de 32 bytes.**
  Antes solo verificaba que no fuera el valor de ejemplo, así que un
  `JWT_SECRET=clave123` pasaba — cambiado, pero rompible por fuerza bruta
  (RFC 7518 §3.2).
- Vitest 3 → 5 en desarrollo, por vulnerabilidades en `@vitest/mocker` y
  `tinypool`.

### Cambiado

- APIs deprecadas reemplazadas: `datetime.utcnow()` (con fecha de
  eliminación) por `app/tiempo.ahora_utc`, `@app.on_event` por `lifespan`,
  `Query.get()` por `Session.get()`, `class Config` por `ConfigDict`. La
  suite pasó de 3.985 advertencias a 3, todas de dependencias externas.

## Antes de este registro

El historial anterior está en los mensajes de commit, que explican el porqué
de cada cambio. Hitos: cobertura de los 33 departamentos con activación
automática por USGS, migración de SQLite a Postgres, PWA instalable y
accesible por teclado, pruebas de carga, CI con pytest y Vitest.
