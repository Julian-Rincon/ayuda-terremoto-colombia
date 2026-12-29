import { useState } from 'react'
import * as db from '../db.js'
import { sincronizarPendientes } from '../sync.js'

function mensajeDeResultado(resultado) {
  if ((resultado.rechazados || 0) > 0) {
    return `No se pudo enviar: ${resultado.ultimoErrorRechazo || 'el servidor rechazó el reporte'}. Revisa los datos e inténtalo de nuevo.`
  }
  if ((resultado.sincronizados || 0) > 0 && !resultado.fallidos) {
    return 'Reporte enviado.'
  }
  if (resultado.esperandoServidor) {
    return 'El servidor está despertando (puede tardar hasta un minuto). Tu reporte quedó guardado y se enviará automáticamente.'
  }
  if ((resultado.sincronizados || 0) > 0) {
    return 'Reporte enviado. Otras acciones pendientes se reintentarán automáticamente.'
  }
  return 'Reporte guardado localmente — se reintentará.'
}

export default function NuevaSolicitudForm({ onEncolada }) {
  const [contenido, setContenido] = useState('')
  const [zona, setZona] = useState('')
  const [enviando, setEnviando] = useState(false)
  const [mensaje, setMensaje] = useState(null)

  async function handleSubmit(evento) {
    evento.preventDefault()
    setEnviando(true)
    setMensaje(null)
    try {
      await db.encolarAccion('reporte', { contenido, zona: zona || null, canal: 'manual' })
      setContenido('')
      setZona('')
      onEncolada()

      if (navigator.onLine) {
        const resultado = await sincronizarPendientes()
        onEncolada()
        setMensaje(mensajeDeResultado(resultado))
      } else {
        setMensaje('Reporte guardado localmente — se enviará cuando vuelva la conexión.')
      }
    } finally {
      setEnviando(false)
    }
  }

  return (
    <form className="nueva-solicitud" onSubmit={handleSubmit}>
      <h2>Registrar un reporte</h2>
      <label>
        Descripción
        <textarea value={contenido} onChange={(e) => setContenido(e.target.value)} required minLength={3} rows={3} />
      </label>
      <label>
        Zona / barrio (opcional)
        <input value={zona} onChange={(e) => setZona(e.target.value)} />
      </label>
      <button type="submit" disabled={enviando || contenido.trim().length < 3}>
        {enviando ? 'Guardando…' : 'Registrar'}
      </button>
      {mensaje && (
        <p className="mensaje" role="status" aria-live="polite">
          {mensaje}
        </p>
      )}
    </form>
  )
}
