import { useCallback, useEffect, useState } from 'react'
import * as db from './db.js'
import { sincronizarPendientes } from './sync.js'
import { asegurarSesionVigente } from './sesion.js'
import { useOnlineStatus } from './hooks/useOnlineStatus.js'
import NavPublica from './components/NavPublica.jsx'
import Inicio from './components/Inicio.jsx'
import MapaNacional from './components/MapaNacional.jsx'
import ReportarPublico from './components/ReportarPublico.jsx'
import RegistrarColectivo from './components/RegistrarColectivo.jsx'
import Login from './components/Login.jsx'
import Dashboard from './components/Dashboard.jsx'
import ActualizacionApp from './components/ActualizacionApp.jsx'
import './App.css'

// Margen para no despertar un instante antes de la hora programada.
const ESPERA_MINIMA_REINTENTO_MS = 1000
const INTERVALO_RENOVACION_MS = 30 * 60 * 1000

function resumenAccion(accion) {
  if (accion.tipo === 'reporte') return `Reporte: ${accion.payload?.contenido?.slice(0, 100) || '(sin texto)'}`
  if (accion.tipo === 'colectivo') return `Registro: ${accion.payload?.nombre || '(sin nombre)'}`
  if (accion.tipo === 'entrega') return `Entrega: ${accion.payload?.categoria || '(sin categoría)'}`
  return accion.tipo
}

export default function App() {
  const [sesion, setSesion] = useState(undefined) // undefined = cargando, null = sin sesión
  const [pendientes, setPendientes] = useState(0)
  const [rechazadas, setRechazadas] = useState([])
  const [proximoIntento, setProximoIntento] = useState(null)
  const [vuelta, setVuelta] = useState(0)
  const [aviso, setAviso] = useState(null)
  const [vista, setVista] = useState('inicio')
  const enLinea = useOnlineStatus()

  const actualizarPendientes = useCallback(async () => {
    const [conteo, rechazos, proximo] = await Promise.all([
      db.contarPendientes(),
      db.listarRechazados(),
      db.obtenerProximoIntento(),
    ])
    setPendientes(conteo)
    setRechazadas(rechazos)
    setProximoIntento(proximo)
  }, [])

  const sincronizar = useCallback(
    async ({ forzar = false } = {}) => {
      if (!navigator.onLine) return
      const resultado = await sincronizarPendientes({ forzar })
      if (resultado.esperandoServidor) {
        setAviso(
          'El servidor está despertando (puede tardar hasta un minuto). Las acciones guardadas se reintentarán automáticamente.',
        )
      } else if (resultado.temporales > 0) {
        setAviso('No se pudo conectar con el servidor. Las acciones guardadas se reintentarán automáticamente.')
      } else if (resultado.requierenSesion > 0) {
        setAviso('Hay entregas guardadas que esperan a que el centro que las registró vuelva a iniciar sesión.')
      } else {
        setAviso(null)
      }
      await actualizarPendientes()
      return resultado
    },
    [actualizarPendientes],
  )

  const handleSincronizar = useCallback(() => {
    sincronizar({ forzar: true })
  }, [sincronizar])

  async function descartarAccion(id) {
    await db.descartarAccion(id)
    await actualizarPendientes()
  }

  useEffect(() => {
    db.obtenerSesion().then(setSesion)
    actualizarPendientes()
    // Los formularios públicos también encolan: sin esto, su reintento no se
    // programaba y el reporte se quedaba en el teléfono.
    return db.suscribirCola(actualizarPendientes)
  }, [actualizarPendientes])

  useEffect(() => {
    if (enLinea) sincronizar()
  }, [enLinea, sincronizar])

  // Reintento automático con la espera creciente que dejó la cola.
  useEffect(() => {
    if (!enLinea || proximoIntento == null) return undefined
    const espera = Math.min(Math.max(0, proximoIntento - Date.now()) + ESPERA_MINIMA_REINTENTO_MS, 2 ** 31 - 1)
    const temporizador = setTimeout(() => {
      // Aunque la próxima hora no cambie, se vuelve a programar.
      sincronizar().finally(() => setVuelta((n) => n + 1))
    }, espera)
    return () => clearTimeout(temporizador)
  }, [enLinea, proximoIntento, vuelta, sincronizar])

  // Renovación automática del JWT: al recuperar conexión y cada 30 minutos
  // mientras la pestaña siga abierta. Un turno de coordinación dura más que el
  // token de acceso, y nadie debería quedar fuera a mitad de una entrega.
  const haySesion = Boolean(sesion)
  useEffect(() => {
    if (!haySesion || !enLinea) return undefined

    let cancelado = false
    async function renovar() {
      const vigente = await asegurarSesionVigente()
      if (cancelado) return
      // Conservar el objeto anterior cuando el token no cambió: así este
      // efecto no se reinicia a sí mismo en cada renovación.
      setSesion((anterior) =>
        vigente && anterior && vigente.token === anterior.token ? anterior : vigente,
      )
    }

    renovar()
    const intervalo = setInterval(renovar, INTERVALO_RENOVACION_MS)
    return () => {
      cancelado = true
      clearInterval(intervalo)
    }
  }, [haySesion, enLinea])

  async function handleLogout() {
    await db.borrarSesion()
    setSesion(null)
    setVista('inicio')
  }

  function handleLogin(nuevaSesion) {
    setSesion(nuevaSesion)
    setVista('coordinador')
    sincronizar({ forzar: true })
  }

  if (sesion === undefined) {
    return (
      <div className="cargando" role="status" aria-live="polite">
        Cargando…
      </div>
    )
  }

  return (
    <div className="app">
      <ActualizacionApp />
      <NavPublica vista={vista} onCambiarVista={setVista} />

      {aviso && (
        <p className="mensaje" role="status" aria-live="polite">
          {aviso}
        </p>
      )}
      {rechazadas.length > 0 && (
        <div className="error" role="alert">
          <p>Estas acciones guardadas no se pudieron enviar y no se reintentarán solas:</p>
          <ul role="list">
            {rechazadas.map((accion) => (
              <li key={accion.id}>
                {resumenAccion(accion)} — {accion.error}{' '}
                <button type="button" onClick={() => descartarAccion(accion.id)}>
                  Descartar
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}

      {vista === 'inicio' && <Inicio />}
      {vista === 'mapa' && <MapaNacional />}
      {vista === 'reportar' && <ReportarPublico />}
      {vista === 'registrarme' && <RegistrarColectivo />}
      {vista === 'coordinador' &&
        (sesion ? (
          <Dashboard
            sesion={sesion}
            enLinea={enLinea}
            pendientes={pendientes}
            onAccionEncolada={actualizarPendientes}
            onSincronizar={handleSincronizar}
            onLogout={handleLogout}
          />
        ) : (
          <Login onLogin={handleLogin} />
        ))}
    </div>
  )
}
