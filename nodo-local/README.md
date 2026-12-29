# Nodo Local — app offline-first

Tiene dos caras:

- **Portal público** (sin login): cualquiera puede ver el panorama nacional,
  reportar una necesidad, o registrarse como voluntario/colectivo.
- **Panel de coordinador** (con login, uno por centro territorial):
  registra reportes y entregas **incluso sin conexión**, y sincroniza todo
  con el [Nodo Central](../sistema-ayuda-nacional/) apenas vuelva la señal.
  Es la pieza que `planoidea.md` §8 marca como "la parte que más importa"
  en zonas como Chocó, donde la conectividad es intermitente. El backend
  ya siembra un centro por cada uno de los 33 departamentos del país —
  Pereira/Risaralda, Chocó, Caldas y Valle del Cauca arrancan **activos**
  con datos reales confirmados; los otros 29 quedan "dormidos" hasta que
  un sismo fuerte o un coordinador los activa (ver el README del Nodo
  Central, sección "Cobertura nacional"). El login no distingue entre
  centros activos y dormidos — cualquiera con el `id_territorio` y el
  secreto correcto puede entrar, esté o no ya activado.

## Cómo funciona el offline-first

```mermaid
flowchart TB
    acc["Coordinador registra<br/>un reporte o una entrega"] --> idb[("IndexedDB local<br/>cola 'outbox'")]
    idb --> red{"¿Hay señal?"}
    red -->|no| pend["Queda pendiente<br/>la app sigue funcionando"]
    red -->|sí| env["Enviar al Nodo Central"]
    env --> ok{"¿Aceptado?"}
    ok -->|sí| listo["Marcado sincronizado"]
    ok -->|no| err["Marcado con el error<br/>se reintenta después"]
    pend --> online["Evento 'online'<br/>o botón Sincronizar"]
    err --> online
    online --> env
```

Nada se escribe directo a la red: primero al dispositivo, después al Nodo
Central. Por eso una entrega registrada en un sitio sin cobertura no se
pierde — espera.

Todo lo que el usuario hace (registrar un reporte, marcar una entrega o
registrar un colectivo, tanto en el panel como en el portal público) se
escribe primero en **IndexedDB local** (`src/db.js`, cola `outbox`), nunca
directo a la red. Después, si hay conexión, se intenta sincronizar de
inmediato (`src/sync.js`); si falla o no hay red, la acción se conserva y se
reintenta:

- automáticamente cuando el navegador dispara el evento `online`, cuando
  vence la espera programada o cada vez que la pestaña sigue abierta,
- o manualmente con el botón "Sincronizar ahora" (que fuerza el intento).

Los fallos temporales (sin red, timeout de 75 s, 429, 5xx o un 503 porque la
base todavía no está lista o Render está despertando) se conservan y se
reintentan con espera creciente (30 s, 60 s, ... hasta 15 min) respetando el
encabezado `Retry-After`. Un 503 **nunca** cierra la sesión. Cuando el servidor
está despertando, la UI lo dice claro en vez de dar el envío por perdido.

Los 4xx definitivos (por ejemplo un 400 de validación) no se reintentan sin
fin ni bloquean al resto de la cola: quedan en estado `rechazado`, visibles
para la persona con el motivo, y se pueden descartar. La sincronización es
single-flight para que dos disparadores no manden la misma acción a la vez.
Ninguna acción se pierde por quedarse sin señal a mitad de una entrega.

**Duplicados al reintentar:** la API actual no tiene una clave de
idempotencia por acción (`POST /api/v1/reportes`, `/colectivos` y
`/entregas` crean o completan sin recordar el id del cliente). El motor local
evita duplicados en fallos conocidos (no reenvía tras 2xx, no reintenta 4xx y
serializa envíos), y los reportes marcados como posible duplicado los señala
el backend para revisión humana, pero si una respuesta 2xx se pierde por
timeout después de que el servidor ya procesó la acción, un reintento podría
duplicarla. Para cerrarlo del todo haría falta que la API acepte una clave de
idempotencia y devuelva el mismo resultado al repetirla.

La sesión (JWT del centro, obtenido de `POST /api/v1/auth/token` en el Nodo
Central) también se guarda en IndexedDB — se necesita conexión para el login
inicial, pero después el centro puede seguir trabajando offline durante toda
su sesión.

El token de acceso dura 12 horas y un turno de coordinación puede durar más,
así que el login también entrega un **token de refresco** (30 días) y
`src/sesion.js` renueva el acceso solo: al recuperar conexión, cada 30
minutos, y antes de vaciar la cola offline. Un fallo de red, un 503, un 429
o un 5xx nunca cierra la sesión — solo la cierra un rechazo explícito del
backend (401). Nadie debería tener que volver a escribir el secreto del
territorio a mitad de una entrega.

## Levantar en local

Con Docker, desde la raíz del repositorio, esto levanta el portal junto con
el backend y su base:

```bash
cp .env.docker.example .env && docker compose up --build
```

A mano, solo el portal (necesita un Nodo Central corriendo aparte):

```bash
npm install
cp .env.example .env
# VITE_API_BASE_URL debe apuntar al Nodo Central (ver sistema-ayuda-nacional/)
npm run dev
```

Necesitas el backend de `sistema-ayuda-nacional/` corriendo (por defecto en
`http://localhost:8000`) para poder iniciar sesión y sincronizar. El id de
territorio de login es el de cualquiera de los 33 centros sembrados (por
ejemplo `risaralda-pereira`, `choco`, `caldas` o `valle`, que son los que
hoy tienen datos reales) — el secreto es el valor de
`NODOS_SECRETO_INICIAL` que hayas configurado en el backend.

## Tests

```bash
npm test
```

95 tests con Vitest en 10 archivos:

- **Lógica offline, cliente HTTP y utilidades** (61 tests, 5 archivos): cola
  de salida (`db.test.js`, 15), motor de sincronización con reintentos,
  backoff, Retry-After y 4xx (`sync.test.js`, 16), cliente HTTP con timeout
  de 75 s y clasificación de errores (`api.test.js`, 8), renovación de sesión
  sin cerrarla ante 503/429/5xx/red (`sesion.test.js`, 16) y capas WMS
  (`capasWms.test.js`, 6), usando `fake-indexeddb` para IndexedDB en Node sin
  navegador real.
- **Componentes React** (34 tests, 5 archivos, con Testing Library):
  `Login.test.jsx` (10), `NuevaSolicitudForm.test.jsx` (9),
  `ReportarPublico.test.jsx` (2), `EstadoConexion.test.jsx` (8) y
  `ListaMapaAccesible.test.jsx` (5).

**Nota honesta:** sigue sin haber verificación visual en un navegador real
más allá de lo que cubren estos tests — se validó manualmente que
`npm run build` compila limpio y que el servidor de desarrollo sirve la
app sin errores, pero no un click-through completo de principio a fin en
un navegador. La instalabilidad como PWA y la navegación por teclado del
mapa sí se verificaron con Playwright contra un build real (ver
[`docs/accesibilidad-pwa.md`](docs/accesibilidad-pwa.md)), fuera de esta
suite de Vitest.

## Estructura

```
src/
├── db.js              # IndexedDB: sesión, cache de necesidades/envíos, outbox
├── api.js              # cliente HTTP al Nodo Central
├── sync.js              # motor de sincronización (flush del outbox)
├── hooks/useOnlineStatus.js
└── components/
    ├── NavPublica.jsx          # pestañas: Inicio / Mapa / Reportar / Registrarme / Coordinador
    ├── Inicio.jsx              # panorama nacional público, sin login
    ├── AlertaSismica.jsx       # resumen de actividad sísmica reciente (IA + fallback)
    ├── MapaNacional.jsx        # mapa interactivo (Leaflet), sin login
    ├── ReportarPublico.jsx     # reportar una necesidad, sin login
    ├── RegistrarColectivo.jsx  # registrarse como voluntario/colectivo, sin login
    ├── Login.jsx               # login de coordinador (por centro)
    ├── Dashboard.jsx           # panel del coordinador, requiere sesión
    ├── EstadoConexion.jsx
    ├── ListaNecesidades.jsx
    ├── ListaMapaAccesible.jsx  # alternativa textual y navegable por teclado al mapa
    ├── EnviosEnCamino.jsx
    ├── NuevaSolicitudForm.jsx  # reusado por ReportarPublico y por el Dashboard
    └── ActualizacionApp.jsx    # aviso de nueva versión / app lista para usarse offline (PWA)
```

## Portal público

`Inicio.jsx` consulta `GET /api/v1/resumen` del Nodo Central y muestra, sin
pedir login a nadie, cuántas zonas están activas, cuántas necesidades hay
reportadas/confirmadas, cuántos colectivos están confirmados y cuántos
envíos vienen en camino — el objetivo es que cualquier persona interesada
entienda el sistema de un vistazo.

`ReportarPublico.jsx` y `RegistrarColectivo.jsx` reutilizan el mismo patrón
offline-first que el resto de la app: la acción se guarda primero en el
`outbox` local y se sincroniza apenas hay conexión, así que reportar o
registrarse como voluntario funciona incluso sin señal.

## Mapa nacional

`MapaNacional.jsx` usa **Leaflet + OpenStreetMap** — gratis, sin llave de
API, coherente con que el proyecto es 100% código abierto. Muestra los 33
centros territoriales del país (activos con un círculo más grande, los
"dormidos" más tenues, con su conteo de necesidades pendientes), los
reportes que tienen coordenadas (color por urgencia; los que aún no tiene
confirmación humana se ven más tenues), y todos los sismos detectados
recientemente por USGS (círculo más grande = mayor magnitud). A diferencia
del resto de la app, **el mapa necesita conexión** — las imágenes del mapa
no se pueden cachear para verlo offline en esta versión.

Los marcadores del mapa (`CircleMarker` de Leaflet) no reciben foco de
teclado. `ListaMapaAccesible.jsx` agrega, debajo del mapa, tres listas
navegables (centros, necesidades reportadas, sismos) con la misma
información que los popups, usando `<button>` reales — funciona igual de
bien para quien nunca ve el mapa. Detalle completo, incluida la
verificación con Playwright, en
[`docs/accesibilidad-pwa.md`](docs/accesibilidad-pwa.md).

## App instalable (PWA)

`nodo-local` se puede instalar como app (`vite-plugin-pwa`, estrategia
`generateSW`/Workbox): manifest con iconos propios, y un service worker
que precachea el shell de la app (HTML/JS/CSS/iconos) para que cargue sin
conexión después de la primera visita. Las llamadas a la API del Nodo
Central nunca pasan por ese precache — siguen yendo directo a la red.
`ActualizacionApp.jsx` avisa cuando hay versión nueva o cuando el offline
ya quedó listo, pero **nunca recarga la página sola** (para no perder un
reporte a medio llenar). Instalabilidad verificada con Playwright contra
un build real (`installabilityErrors: []`) — ver
[`docs/accesibilidad-pwa.md`](docs/accesibilidad-pwa.md) para el detalle y
cómo repetir la verificación.

## Alerta sísmica

`AlertaSismica.jsx` (en Inicio) consulta `GET /api/v1/eventos-sismicos/alerta`
del Nodo Central y muestra un resumen en español sencillo de la actividad
sísmica reciente, generado con Groq (gratis) cuando hay llave configurada,
o con una plantilla determinística si no — nunca inventa daños ni
instrucciones de seguridad, y siempre remite a fuentes oficiales (SGC, Cruz
Roja) para eso. Solo aparece si hay sismos registrados en los últimos 7
días; si no hay ninguno, no se muestra nada. El panel del coordinador
(`ListaNecesidades.jsx`) tiene el mismo patrón para un resumen de qué
atender primero.

## Envíos en camino

`EnviosEnCamino.jsx` muestra, de solo lectura, qué recursos en especie están
comprometidos/en tránsito hacia el centro (ej. "50 de alimentos desde
Bogotá") — consulta `GET /api/v1/envios?centro_id=` del Nodo Central y
cachea la respuesta en IndexedDB para poder mostrarla offline. Cada envío
indica si ya fue verificado por un humano o no; registrar/verificar un envío
nuevo se hace desde el Nodo Central (Swagger o integración de quien
despacha), no desde esta app — el Nodo Local es la vista del centro que
recibe, no del que despacha.

## Limitaciones conocidas

- Si una respuesta 2xx se pierde por un timeout después de que el backend ya
  procesó la acción, el reintento puede duplicarla: la API todavía no acepta
  una clave de idempotencia por acción (ver arriba).
- El service worker de la PWA (ver arriba) solo cachea el shell estático de
  la app — la primera carga sigue necesitando conexión, igual que antes.
- Si el JWT expira mientras el centro está offline y el refresco falla, las
  entregas quedan visibles como rechazadas hasta volver a iniciar sesión;
  los reportes y colectivos públicos no dependen de sesión.
