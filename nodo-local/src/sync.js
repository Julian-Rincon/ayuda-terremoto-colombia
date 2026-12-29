import * as api from './api.js'
import * as db from './db.js'
import { asegurarSesionVigente } from './sesion.js'
import { esErrorDefinitivo, esServidorDespertando, mensajeDeError } from './errores.js'

// Espera creciente ante fallos temporales (red, timeout, 429, 5xx). El primer
// reintento espera 30 s; se duplica hasta un tope de 15 minutos, salvo que el
// servidor indique otro plazo con Retry-After.
export const ESPERA_BASE_MS = 30_000
export const ESPERA_MAXIMA_MS = 15 * 60_000

export function calcularEsperaMs(intentos, retryAfterMs) {
  const numero = Math.max(1, Math.floor(intentos || 1))
  const retroceso = Math.min(ESPERA_MAXIMA_MS, ESPERA_BASE_MS * 2 ** (numero - 1))
  if (typeof retryAfterMs === 'number' && Number.isFinite(retryAfterMs) && retryAfterMs > 0) {
    return Math.max(retroceso, Math.round(retryAfterMs))
  }
  return retroceso
}

function resultadoBase(proximoIntentoEn = null) {
  return {
    sincronizados: 0,
    fallidos: 0,
    rechazados: 0,
    temporales: 0,
    omitidos: 0,
    requierenSesion: 0,
    esperandoServidor: false,
    proximoIntentoEn,
    ultimoErrorRechazo: null,
  }
}

async function ejecutarAccion(accion, sesion) {
  const clave = await db.asegurarClave(accion.id)
  if (accion.tipo === 'reporte') {
    await api.crearReporte(accion.payload, clave)
  } else if (accion.tipo === 'colectivo') {
    await api.crearColectivo(accion.payload, clave)
  } else if (accion.tipo === 'entrega') {
    await api.registrarEntrega(accion.payload.centroId, accion.payload.categoria, sesion.token, clave)
  } else {
    const error = new Error(`Tipo de acción desconocido: ${accion.tipo}`)
    error.definitivo = true
    throw error
  }
}

const MENSAJE_REQUIERE_SESION = 'Inicia sesión con el centro que registró esta entrega para enviarla.'

function esperaSesion(accion, sesion) {
  return accion.tipo === 'entrega' && sesion?.centroId !== accion.payload.centroId
}

async function sincronizarAhora({ forzar = false } = {}) {
  const pendientes = await db.listarPendientes()
  const resultado = resultadoBase()
  if (pendientes.length === 0) return resultado

  const ahora = Date.now()
  const acciones = []
  for (const accion of pendientes) {
    const esperaProgramada =
      !forzar && typeof accion.siguienteIntentoEn === 'number' && accion.siguienteIntentoEn > ahora
    if (esperaProgramada) resultado.omitidos += 1
    else acciones.push(accion)
  }

  if (acciones.length === 0) {
    resultado.proximoIntentoEn = await db.obtenerProximoIntento(ahora)
    return resultado
  }

  // Una cola que estuvo días offline puede traer un token ya vencido: se
  // renueva una vez antes de drenarla, no una vez por acción. Solo hace falta
  // si hay entregas, porque reportes y colectivos son públicos.
  const necesitaSesion = acciones.some((accion) => accion.tipo === 'entrega')
  const sesion = necesitaSesion ? await asegurarSesionVigente() : null

  let pausaHasta = null
  let mensajePausa = null

  for (const accion of acciones) {
    if (pausaHasta !== null && Date.now() < pausaHasta) {
      // Retry-After es una orden del servidor: no se le sigue pegando hasta
      // que pase el plazo. Las acciones restantes quedan para el reintento.
      await db.marcarError(accion.id, mensajePausa || 'Reintento aplazado por el servidor', {
        intentos: accion.intentos || 0,
        siguienteIntentoEn: pausaHasta,
      })
      resultado.omitidos += 1
      continue
    }

    if (esperaSesion(accion, sesion)) {
      // No es un rechazo: la entrega es válida y sale al volver a entrar.
      resultado.requierenSesion += 1
      if (!accion.requiereSesion) {
        await db.marcarError(accion.id, MENSAJE_REQUIERE_SESION, {
          intentos: accion.intentos || 0,
          requiereSesion: true,
        })
      }
      continue
    }

    try {
      await ejecutarAccion(accion, sesion)
      await db.marcarSincronizado(accion.id)
      resultado.sincronizados += 1
    } catch (error) {
      resultado.fallidos += 1
      const mensaje = mensajeDeError(error)

      // Un 401 en una entrega es una sesión vencida que no se pudo renovar
      // (servidor despertando, por ejemplo), no un dato malo: se reintenta.
      const sesionVencida = accion.tipo === 'entrega' && error?.status === 401
      if (esErrorDefinitivo(error) && !sesionVencida) {
        // 4xx definitivo: no se reintenta sin fin ni bloquea al resto. Queda
        // visible en `listarRechazados` para que la persona lo corrija.
        await db.marcarRechazado(accion.id, mensaje)
        resultado.rechazados += 1
        resultado.ultimoErrorRechazo = mensaje
        continue
      }

      const intentos = (accion.intentos || 0) + 1
      const espera = calcularEsperaMs(intentos, error?.retryAfterMs)
      const siguienteIntentoEn = Date.now() + espera
      await db.marcarError(accion.id, mensaje, { intentos, siguienteIntentoEn })
      resultado.temporales += 1
      if (esServidorDespertando(error)) resultado.esperandoServidor = true

      if (error?.retryAfterMs != null || error?.status === 429) {
        pausaHasta = pausaHasta === null ? siguienteIntentoEn : Math.max(pausaHasta, siguienteIntentoEn)
        mensajePausa = mensaje
      }
    }
  }

  resultado.proximoIntentoEn = await db.obtenerProximoIntento()
  return resultado
}

// Con la PWA instalada y una pestaña abierta hay dos procesos sobre la misma
// cola: el candado del navegador evita que ambos la envíen a la vez.
function conCandado(tarea) {
  return navigator.locks ? navigator.locks.request('nodo-local-outbox', tarea) : tarea()
}

let pasadaEnCurso = null
let pasadaSiguiente = null

// Una sola pasada a la vez. Quien llega durante una recibe el resultado de la
// siguiente, porque la que está en curso ya leyó la cola y no ve lo nuevo.
export function sincronizarPendientes({ forzar = false } = {}) {
  if (!pasadaEnCurso) {
    pasadaEnCurso = Promise.resolve(conCandado(() => sincronizarAhora({ forzar }))).finally(() => {
      pasadaEnCurso = null
    })
    return pasadaEnCurso
  }
  if (pasadaSiguiente) {
    pasadaSiguiente.forzar ||= forzar
  } else {
    const turno = { forzar }
    turno.promesa = pasadaEnCurso
      .catch(() => {})
      .then(() => {
        pasadaSiguiente = null
        return sincronizarPendientes({ forzar: turno.forzar })
      })
    pasadaSiguiente = turno
  }
  return pasadaSiguiente.promesa
}

// Sincroniza y cuenta solo qué pasó con esta acción: el resultado global puede
// decir "enviado" por otra que estaba en la cola.
export async function enviarAccion(id) {
  const global = await sincronizarPendientes()
  const accion = await db.obtenerAccion(id)
  const resultado = resultadoBase(global.proximoIntentoEn)
  if (accion?.estado === 'sincronizado') {
    resultado.sincronizados = 1
  } else if (accion?.estado === 'rechazado') {
    resultado.fallidos = 1
    resultado.rechazados = 1
    resultado.ultimoErrorRechazo = accion.error
  } else if (accion?.requiereSesion) {
    resultado.requierenSesion = 1
  } else {
    resultado.fallidos = 1
    resultado.temporales = 1
    resultado.esperandoServidor = global.esperandoServidor
  }
  return resultado
}
