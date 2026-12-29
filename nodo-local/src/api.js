const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000'

// El tier gratis de Render duerme el proceso y puede tardar ~50 s en
// despertarlo. Un timeout menor convertiría un despertar normal en fallo.
export const TIMEOUT_PETICION_MS = 75_000

// Retry-After puede venir en segundos o como fecha HTTP (RFC 9110).
export function leerRetryAfter(valor, ahora = Date.now()) {
  if (valor == null) return null
  const texto = String(valor).trim()
  if (!texto) return null
  if (/^\d+(\.\d+)?$/.test(texto)) {
    const segundos = Number(texto)
    if (!Number.isFinite(segundos)) return null
    return Math.max(0, Math.round(segundos * 1000))
  }
  const fecha = Date.parse(texto)
  if (Number.isNaN(fecha)) return null
  return Math.max(0, fecha - ahora)
}

function extraerDetalle(texto) {
  if (!texto) return ''
  try {
    const datos = JSON.parse(texto)
    if (typeof datos.detail === 'string') return datos.detail
    if (Array.isArray(datos.detail)) {
      return datos.detail
        .map((item) => item?.msg || JSON.stringify(item))
        .filter(Boolean)
        .join('; ')
    }
    if (datos.detail && typeof datos.detail === 'object') {
      return datos.detail.mensaje || datos.detail.estado || JSON.stringify(datos.detail)
    }
    if (typeof datos.mensaje === 'string') return datos.mensaje
  } catch {
    // El cuerpo no era JSON: se usa tal cual como detalle.
  }
  return texto
}

function errorHttp(status, statusText, cuerpo, headers) {
  const error = new Error(`${status} ${statusText}: ${cuerpo}`)
  error.status = status
  error.esHttp = true
  error.transitorio = status === 429 || status === 408 || status >= 500
  error.definitivo = !error.transitorio
  error.retryAfterMs = leerRetryAfter(headers?.get?.('Retry-After'))
  if (status === 503) error.servidorDespertando = true
  error.detalle = extraerDetalle(cuerpo) || statusText || ''
  return error
}

function errorDeTransporte(mensaje, motivo, causa) {
  const error = new Error(mensaje)
  error.motivo = motivo
  error.transitorio = true
  error.definitivo = false
  error.causa = causa
  return error
}

async function solicitar(ruta, opciones = {}) {
  const { timeoutMs = TIMEOUT_PETICION_MS, signal: signalExterna, headers: cabeceras = {}, ...opcionesFetch } = opciones
  const controlador = new AbortController()
  let vencioPorTiempo = false
  let temporizador

  const abortarPorExterno = () => controlador.abort()
  if (signalExterna) {
    if (signalExterna.aborted) controlador.abort()
    else signalExterna.addEventListener('abort', abortarPorExterno, { once: true })
  }

  temporizador = setTimeout(() => {
    vencioPorTiempo = true
    controlador.abort()
  }, timeoutMs)

  try {
    const resp = await fetch(`${API_BASE_URL}${ruta}`, {
      ...opcionesFetch,
      headers: {
        'Content-Type': 'application/json',
        ...cabeceras,
      },
      signal: controlador.signal,
    })

    if (!resp.ok) {
      const cuerpo = await resp.text().catch(() => '')
      throw errorHttp(resp.status, resp.statusText, cuerpo, resp.headers)
    }
    return await resp.json()
  } catch (error) {
    if (error?.esHttp) throw error
    if (vencioPorTiempo || error?.name === 'AbortError') {
      throw errorDeTransporte(
        vencioPorTiempo
          ? 'El servidor tardó demasiado en responder. Puede estar despertando; se reintentará.'
          : 'La solicitud fue cancelada.',
        vencioPorTiempo ? 'timeout' : 'cancelada',
        error,
      )
    }
    throw errorDeTransporte('No se pudo conectar con el servidor. Revisa la conexión e inténtalo de nuevo.', 'red', error)
  } finally {
    clearTimeout(temporizador)
    signalExterna?.removeEventListener?.('abort', abortarPorExterno)
  }
}

export function listarCentros() {
  return solicitar('/api/v1/centros')
}

export function activarCentro(centroId) {
  return solicitar(`/api/v1/centros/${centroId}/activar`, { method: 'PATCH' })
}

export function login(idTerritorio, secreto) {
  return solicitar('/api/v1/auth/token', {
    method: 'POST',
    body: JSON.stringify({ id_territorio: idTerritorio, secreto }),
  })
}

export function refrescarToken(refreshToken) {
  return solicitar('/api/v1/auth/refrescar', {
    method: 'POST',
    body: JSON.stringify({ refresh_token: refreshToken }),
  })
}

export function obtenerNecesidades(centroId) {
  return solicitar(`/api/v1/centros/${centroId}/necesidades`)
}

// La misma clave en cada reintento permite al servidor reconocer una acción que
// ya guardó aunque la respuesta se haya perdido.
function cabeceraClave(clave) {
  return clave ? { 'Idempotency-Key': clave } : {}
}

export function crearReporte(payload, clave) {
  return solicitar('/api/v1/reportes', {
    method: 'POST',
    headers: cabeceraClave(clave),
    body: JSON.stringify(payload),
  })
}

export function registrarEntrega(centroId, categoria, token, clave) {
  return solicitar(`/api/v1/centros/${centroId}/entregas`, {
    method: 'POST',
    headers: { Authorization: `Bearer ${token}`, ...cabeceraClave(clave) },
    body: JSON.stringify({ categoria }),
  })
}

export function obtenerEnvios(centroId) {
  return solicitar(`/api/v1/envios?centro_id=${centroId}`)
}

export function obtenerResumenNacional() {
  return solicitar('/api/v1/resumen')
}

export function crearColectivo(payload, clave) {
  return solicitar('/api/v1/colectivos', {
    method: 'POST',
    headers: cabeceraClave(clave),
    body: JSON.stringify(payload),
  })
}

export function obtenerReportes() {
  return solicitar('/api/v1/reportes')
}

export function obtenerEventosSismicos() {
  return solicitar('/api/v1/eventos-sismicos')
}

export function obtenerAlertaSismica() {
  return solicitar('/api/v1/eventos-sismicos/alerta')
}

export function obtenerResumenNecesidadesIA(centroId) {
  return solicitar(`/api/v1/centros/${centroId}/necesidades/resumen-ia`)
}
