// Clasificación de errores de red/HTTP compartida por la cola offline y la UI.
// Los errores de `api.js` traen `status`, `transitorio` y `retryAfterMs`; los
// fallos de red o de tiempo de espera no traen `status` y también son temporales.

export function esErrorDefinitivo(error) {
  if (!error) return false
  if (error.definitivo === true) return true
  if (error.definitivo === false) return false
  const status = error.status
  return typeof status === 'number' && status >= 400 && status < 500 && status !== 429 && status !== 408
}

export function esErrorTemporal(error) {
  return !esErrorDefinitivo(error)
}

export function esServidorDespertando(error) {
  if (!error) return false
  if (error.servidorDespertando === true) return true
  if (error.status === 503 || error.status === 502 || error.status === 504) return true
  return error.motivo === 'timeout'
}

export function mensajeDeError(error) {
  if (!error) return 'Error desconocido'
  if (typeof error.detalle === 'string' && error.detalle.trim()) return error.detalle
  if (typeof error.message === 'string' && error.message.trim()) return error.message
  return 'Error desconocido'
}
