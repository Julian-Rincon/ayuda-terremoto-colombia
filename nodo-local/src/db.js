import { openDB } from 'idb'

const DB_NAME = 'nodo-local-db'
const DB_VERSION = 2

let dbPromise = null

function getDb() {
  if (!dbPromise) {
    dbPromise = openDB(DB_NAME, DB_VERSION, {
      upgrade(db, oldVersion) {
        if (oldVersion < 1) {
          db.createObjectStore('auth')
          db.createObjectStore('necesidades_cache')
          db.createObjectStore('outbox', { keyPath: 'id', autoIncrement: true })
        }
        if (oldVersion < 2) {
          db.createObjectStore('envios_cache')
        }
      },
    })
  }
  return dbPromise
}

// ---------- Sesión (JWT del centro autenticado) ----------

export async function guardarSesion({ centroId, idTerritorio, token, refreshToken }) {
  const db = await getDb()
  await db.put('auth', { centroId, idTerritorio, token, refreshToken }, 'sesion')
}

export async function obtenerSesion() {
  const db = await getDb()
  return (await db.get('auth', 'sesion')) ?? null
}

export async function borrarSesion() {
  const db = await getDb()
  await db.delete('auth', 'sesion')
}

// ---------- Cache de necesidades por centro (para funcionar sin conexión) ----------

export async function cachearNecesidades(centroId, data) {
  const db = await getDb()
  await db.put('necesidades_cache', data, centroId)
}

export async function obtenerNecesidadesCache(centroId) {
  const db = await getDb()
  return (await db.get('necesidades_cache', centroId)) ?? null
}

// ---------- Cache de envíos en camino por centro (para funcionar sin conexión) ----------

export async function cachearEnvios(centroId, data) {
  const db = await getDb()
  await db.put('envios_cache', data, centroId)
}

export async function obtenerEnviosCache(centroId) {
  const db = await getDb()
  return (await db.get('envios_cache', centroId)) ?? null
}

// ---------- Cola de salida (outbox) — acciones pendientes de sincronizar ----------

// La cola cambia desde varios formularios; quien muestre su estado o programe
// reintentos se suscribe aquí en vez de depender de que cada uno avise.
const oyentesCola = new Set()

export function suscribirCola(oyente) {
  oyentesCola.add(oyente)
  return () => oyentesCola.delete(oyente)
}

async function guardarEnCola(db, accion) {
  const id = await db.put('outbox', accion)
  oyentesCola.forEach((oyente) => oyente())
  return id
}

export async function obtenerAccion(id) {
  const db = await getDb()
  return (await db.get('outbox', id)) ?? null
}

// randomUUID solo existe en contextos seguros; un nodo servido por http en una
// red local usa el camino alterno.
export function nuevaClave() {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, '0')).join('')
}

// Las acciones encoladas por versiones anteriores no traen clave: se les asigna
// una y se guarda antes del primer envío, para repetirla en los reintentos.
export async function asegurarClave(id) {
  const db = await getDb()
  const accion = await db.get('outbox', id)
  if (!accion) return null
  if (!accion.clave) {
    accion.clave = nuevaClave()
    await db.put('outbox', accion)
  }
  return accion.clave
}

export async function encolarAccion(tipo, payload) {
  const db = await getDb()
  const id = await guardarEnCola(db, {
    tipo,
    payload,
    clave: nuevaClave(),
    estado: 'pendiente',
    error: null,
    intentos: 0,
    siguienteIntentoEn: null,
    creadoEn: new Date().toISOString(),
    actualizadoEn: new Date().toISOString(),
  })
  return id
}

export async function listarPendientes() {
  const db = await getDb()
  const todas = await db.getAll('outbox')
  return todas.filter((accion) => accion.estado === 'pendiente' || accion.estado === 'error')
}

export async function marcarSincronizado(id) {
  const db = await getDb()
  const accion = await db.get('outbox', id)
  if (!accion) return
  accion.estado = 'sincronizado'
  accion.error = null
  accion.siguienteIntentoEn = null
  accion.actualizadoEn = new Date().toISOString()
  await guardarEnCola(db, accion)
}

// Error temporal: se conserva en la cola y se reintenta cuando venza
// `siguienteIntentoEn` (espera creciente o Retry-After).
export async function marcarError(id, mensaje, detalles = {}) {
  const db = await getDb()
  const accion = await db.get('outbox', id)
  if (!accion) return
  accion.estado = 'error'
  accion.error = mensaje
  accion.intentos = detalles.intentos ?? (accion.intentos || 0) + 1
  accion.siguienteIntentoEn = detalles.siguienteIntentoEn ?? null
  // Solo se puede enviar cuando entre el centro dueño de la entrega.
  accion.requiereSesion = detalles.requiereSesion ?? false
  accion.actualizadoEn = new Date().toISOString()
  await guardarEnCola(db, accion)
}

// Un 4xx definitivo no se reintenta solo: queda visible para que la persona
// corrija el dato o descarte la acción.
export async function marcarRechazado(id, mensaje) {
  const db = await getDb()
  const accion = await db.get('outbox', id)
  if (!accion) return
  accion.estado = 'rechazado'
  accion.error = mensaje
  accion.siguienteIntentoEn = null
  accion.actualizadoEn = new Date().toISOString()
  await guardarEnCola(db, accion)
}

export async function listarRechazados() {
  const db = await getDb()
  const todas = await db.getAll('outbox')
  return todas.filter((accion) => accion.estado === 'rechazado')
}

export async function descartarAccion(id) {
  const db = await getDb()
  await db.delete('outbox', id)
  oyentesCola.forEach((oyente) => oyente())
}

export async function obtenerProximoIntento(ahora = Date.now()) {
  // Lo que espera un inicio de sesión no se arregla con el reloj.
  const pendientes = (await listarPendientes()).filter((accion) => !accion.requiereSesion)
  if (pendientes.length === 0) return null
  return Math.min(
    ...pendientes.map((accion) =>
      typeof accion.siguienteIntentoEn === 'number' ? accion.siguienteIntentoEn : ahora,
    ),
  )
}

export async function contarPendientes() {
  const pendientes = await listarPendientes()
  return pendientes.length
}

// Solo para tests: fuerza un DB fresco entre casos.
export function _resetDbParaTests() {
  dbPromise = null
}
