import { useEffect, useState } from 'react'
import * as api from '../api.js'
import * as db from '../db.js'
import { enviarAccion } from '../sync.js'

export default function ListaNecesidades({ sesion, enLinea, onAccionEncolada }) {
  const [necesidades, setNecesidades] = useState(null)
  const [cargando, setCargando] = useState(true)
  const [mensaje, setMensaje] = useState(null)
  const [resumenIA, setResumenIA] = useState(null)

  useEffect(() => {
    let activo = true

    async function cargar() {
      setCargando(true)
      if (enLinea) {
        try {
          const datos = await api.obtenerNecesidades(sesion.centroId)
          if (activo) setNecesidades(datos)
          await db.cachearNecesidades(sesion.centroId, datos)
        } catch {
          const cache = await db.obtenerNecesidadesCache(sesion.centroId)
          if (activo) setNecesidades(cache)
        }
        api
          .obtenerResumenNecesidadesIA(sesion.centroId)
          .then((datos) => activo && setResumenIA(datos))
          .catch(() => {})
      } else {
        const cache = await db.obtenerNecesidadesCache(sesion.centroId)
        if (activo) setNecesidades(cache)
      }
      if (activo) setCargando(false)
    }

    cargar()
    return () => {
      activo = false
    }
  }, [sesion.centroId, enLinea])

  async function marcarEntrega(categoria) {
    setMensaje(null)
    const id = await db.encolarAccion('entrega', { centroId: sesion.centroId, categoria })
    onAccionEncolada()
    const base = `Entrega de "${categoria}" registrada.`
    if (navigator.onLine) {
      const resultado = await enviarAccion(id)
      onAccionEncolada()
      if ((resultado.rechazados || 0) > 0) {
        setMensaje(
          `No se pudo registrar la entrega: ${resultado.ultimoErrorRechazo || 'el servidor la rechazó'}.`,
        )
        return
      }
      if (resultado.requierenSesion) {
        setMensaje('La entrega quedó guardada. Vuelve a iniciar sesión para enviarla.')
        return
      }
      if (resultado.esperandoServidor) {
        setMensaje(
          'El servidor está despertando (puede tardar hasta un minuto). La entrega quedó guardada y se enviará automáticamente.',
        )
        return
      }
      if (resultado.fallidos) {
        setMensaje('La entrega quedó guardada localmente y se reintentará automáticamente.')
        return
      }
      setMensaje(base)
      return
    }
    setMensaje(`${base} Se enviará cuando vuelva la conexión.`)
  }

  if (cargando) return <p>Cargando necesidades…</p>
  if (!necesidades) return <p>Sin datos de necesidades todavía (requiere conexión la primera vez).</p>

  const categorias = Object.entries(necesidades.pendientes_por_categoria || {})

  return (
    <div className="necesidades">
      <h2>Necesidades pendientes ({necesidades.total_pendientes})</h2>
      {resumenIA && (
        <p className="resumen-ia">
          {resumenIA.resumen}
          <span className="etiqueta-estado">{resumenIA.generado_por_ia ? 'resumen por IA' : 'resumen automático'}</span>
        </p>
      )}
      {categorias.length === 0 && <p>No hay solicitudes pendientes en este centro.</p>}
      <ul role="list">
        {categorias.map(([categoria, cantidad]) => (
          <li key={categoria}>
            <span>
              {categoria}: {cantidad}
            </span>
            <button type="button" onClick={() => marcarEntrega(categoria)}>
              Marcar entrega
            </button>
          </li>
        ))}
      </ul>
      {mensaje && (
        <p className="mensaje" role="status" aria-live="polite">
          {mensaje}
        </p>
      )}
    </div>
  )
}
