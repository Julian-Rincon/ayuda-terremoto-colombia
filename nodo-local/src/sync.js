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
    if (!sesion) {
      const error = new Error('No hay sesión activa para sincronizar esta entrega. Vuelve a iniciar sesión.')
      error.definitivo = true
      throw error
    }
    await api.registrarEntrega(accion.payload.centroId, accion.payload.categoria, sesion.token, clave)
  } else {
    const error = new Error(`Tipo de acción desconocido: ${accion.tipo}`)
    error.definitivo = true
    throw error
  }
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

    try {
      await ejecutarAccion(accion, sesion)
      await db.marcarSincronizado(accion.id)
      resultado.sincronizados += 1
    } catch (error) {
      resultado.fallidos += 1
      const mensaje = mensajeDeError(error)

      if (esErrorDefinitivo(error)) {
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

// Evita que dos disparadores (evento online, envío del formulario, temporizador)
// manden la misma acción a la vez y creen duplicados en el servidor.
let sincronizacionEnCurso = null

export function sincronizarPendientes(opciones = {}) {
  if (sincronizacionEnCurso) return sincronizacionEnCurso
  sincronizacionEnCurso = sincronizarAhora(opciones).finally(() => {
    sincronizacionEnCurso = null
  })
  return sincronizacionEnCurso
}
