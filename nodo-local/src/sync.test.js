import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import 'fake-indexeddb/auto'
import { IDBFactory } from 'fake-indexeddb'
import * as db from './db.js'
import * as api from './api.js'
import { sincronizarPendientes, enviarAccion, calcularEsperaMs, ESPERA_BASE_MS, ESPERA_MAXIMA_MS } from './sync.js'

vi.mock('./api.js')

let ahora

function errorHttp(status, mensaje = `HTTP ${status}`, extras = {}) {
  const error = new Error(mensaje)
  error.status = status
  error.detalle = mensaje
  error.transitorio = status === 429 || status === 408 || status >= 500
  error.definitivo = !error.transitorio
  return Object.assign(error, extras)
}

beforeEach(() => {
  globalThis.indexedDB = new IDBFactory()
  db._resetDbParaTests()
  vi.resetAllMocks()
  ahora = 1_700_000_000_000
  vi.spyOn(Date, 'now').mockImplementation(() => ahora)
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('calcularEsperaMs', () => {
  it('crece exponencialmente y tiene un tope', () => {
    expect(calcularEsperaMs(1)).toBe(ESPERA_BASE_MS)
    expect(calcularEsperaMs(2)).toBe(ESPERA_BASE_MS * 2)
    expect(calcularEsperaMs(3)).toBe(ESPERA_BASE_MS * 4)
    expect(calcularEsperaMs(20)).toBe(ESPERA_MAXIMA_MS)
  })

  it('respeta Retry-After cuando pide esperar más que el retroceso propio', () => {
    expect(calcularEsperaMs(1, 90_000)).toBe(90_000)
    expect(calcularEsperaMs(1, 1_000)).toBe(ESPERA_BASE_MS)
  })
})

describe('sincronizarPendientes', () => {
  it('no hace nada si no hay pendientes', async () => {
    const resultado = await sincronizarPendientes()
    expect(resultado).toMatchObject({ sincronizados: 0, fallidos: 0, rechazados: 0, temporales: 0 })
    expect(resultado.proximoIntentoEn).toBeNull()
  })

  it('sincroniza un reporte pendiente y lo marca como sincronizado', async () => {
    api.crearReporte.mockResolvedValue({ id: 1 })
    await db.encolarAccion('reporte', { contenido: 'Sin agua potable' })

    const resultado = await sincronizarPendientes()

    expect(resultado).toMatchObject({ sincronizados: 1, fallidos: 0 })
    expect(api.crearReporte).toHaveBeenCalledWith({ contenido: 'Sin agua potable' }, expect.any(String))
    expect(await db.listarPendientes()).toHaveLength(0)
  })

  it('conserva un fallo temporal (5xx), programa el reintento con espera creciente y respeta Retry-After', async () => {
    api.crearReporte.mockRejectedValue(errorHttp(503, 'base de datos aún no lista', { retryAfterMs: 90_000 }))
    await db.encolarAccion('reporte', { contenido: 'test' })

    const resultado = await sincronizarPendientes()

    expect(resultado).toMatchObject({
      sincronizados: 0,
      fallidos: 1,
      temporales: 1,
      rechazados: 0,
      esperandoServidor: true,
    })
    const pendientes = await db.listarPendientes()
    expect(pendientes).toHaveLength(1)
    expect(pendientes[0].estado).toBe('error')
    expect(pendientes[0].error).toContain('base de datos')
    expect(pendientes[0].intentos).toBe(1)
    expect(pendientes[0].siguienteIntentoEn).toBe(ahora + 90_000)
    expect(resultado.proximoIntentoEn).toBe(ahora + 90_000)
  })

  it('respeta Retry-After de un 429 y no sigue mandando la cola durante la pausa', async () => {
    api.crearReporte.mockRejectedValue(errorHttp(429, 'demasiadas solicitudes', { retryAfterMs: 120_000 }))
    await db.encolarAccion('reporte', { contenido: 'primero' })
    await db.encolarAccion('reporte', { contenido: 'segundo' })

    const resultado = await sincronizarPendientes()

    expect(api.crearReporte).toHaveBeenCalledTimes(1)
    expect(resultado).toMatchObject({ fallidos: 1, temporales: 1, omitidos: 1 })
    const pendientes = await db.listarPendientes()
    expect(pendientes).toHaveLength(2)
    expect(pendientes.every((a) => a.siguienteIntentoEn === ahora + 120_000)).toBe(true)
  })

  it('aumenta la espera en cada fallo temporal consecutivo', async () => {
    api.crearReporte.mockRejectedValue(errorHttp(500, '500 Internal Server Error'))
    await db.encolarAccion('reporte', { contenido: 'test' })

    await sincronizarPendientes()
    expect((await db.listarPendientes())[0].siguienteIntentoEn).toBe(ahora + 30_000)

    ahora += 30_000
    await sincronizarPendientes()
    const segundo = (await db.listarPendientes())[0]
    expect(segundo.intentos).toBe(2)
    expect(segundo.siguienteIntentoEn).toBe(ahora + 60_000)
  })

  it('conserva reportes si falla la red o se agota el tiempo de espera', async () => {
    api.crearReporte.mockRejectedValueOnce(Object.assign(new Error('Failed to fetch'), { motivo: 'red' }))
    await db.encolarAccion('reporte', { contenido: 'sin red' })

    const red = await sincronizarPendientes()
    expect(red).toMatchObject({ fallidos: 1, temporales: 1, rechazados: 0 })
    expect(await db.listarPendientes()).toHaveLength(1)

    ahora += 30_000
    api.crearReporte.mockRejectedValueOnce(
      Object.assign(new Error('El servidor tardó demasiado'), { motivo: 'timeout', transitorio: true }),
    )
    const timeout = await sincronizarPendientes()
    expect(timeout).toMatchObject({ fallidos: 1, temporales: 1, esperandoServidor: true })
    expect(await db.listarPendientes()).toHaveLength(1)
  })

  it('no reintenta un 4xx definitivo sin fin, lo deja visible y no bloquea al resto', async () => {
    api.crearReporte
      .mockRejectedValueOnce(errorHttp(400, 'El contenido es inválido'))
      .mockResolvedValueOnce({ id: 2 })
    await db.encolarAccion('reporte', { contenido: 'malo' })
    await db.encolarAccion('reporte', { contenido: 'bueno' })

    const resultado = await sincronizarPendientes()

    expect(resultado).toMatchObject({ sincronizados: 1, fallidos: 1, rechazados: 1, temporales: 0 })
    expect(resultado.ultimoErrorRechazo).toBe('El contenido es inválido')
    expect(await db.listarPendientes()).toHaveLength(0)
    const rechazados = await db.listarRechazados()
    expect(rechazados).toHaveLength(1)
    expect(rechazados[0].error).toBe('El contenido es inválido')

    await sincronizarPendientes()
    expect(api.crearReporte).toHaveBeenCalledTimes(2)
  })

  it('un 404 en una entrega no bloquea las acciones siguientes', async () => {
    await db.guardarSesion({ centroId: 1, idTerritorio: 'risaralda-pereira', token: 'jwt-123' })
    api.registrarEntrega.mockRejectedValue(errorHttp(404, 'No hay solicitud pendiente'))
    api.crearReporte.mockResolvedValue({ id: 3 })
    await db.encolarAccion('entrega', { centroId: 1, categoria: 'agua' })
    await db.encolarAccion('reporte', { contenido: 'sigue' })

    const resultado = await sincronizarPendientes()

    expect(resultado).toMatchObject({ sincronizados: 1, rechazados: 1 })
    expect(await db.listarRechazados()).toHaveLength(1)
  })

  it('sincroniza una entrega usando el token de la sesión guardada', async () => {
    await db.guardarSesion({ centroId: 1, idTerritorio: 'risaralda-pereira', token: 'jwt-123' })
    api.registrarEntrega.mockResolvedValue({ id: 5 })
    await db.encolarAccion('entrega', { centroId: 1, categoria: 'agua' })

    const resultado = await sincronizarPendientes()

    expect(resultado).toMatchObject({ sincronizados: 1, fallidos: 0 })
    expect(api.registrarEntrega).toHaveBeenCalledWith(1, 'agua', 'jwt-123', expect.any(String))
  })

  it('sincroniza un registro de colectivo pendiente', async () => {
    api.crearColectivo.mockResolvedValue({ id: 9 })
    await db.encolarAccion('colectivo', { nombre: 'Voluntarios Cuba' })

    const resultado = await sincronizarPendientes()

    expect(resultado).toMatchObject({ sincronizados: 1, fallidos: 0 })
    expect(api.crearColectivo).toHaveBeenCalledWith({ nombre: 'Voluntarios Cuba' }, expect.any(String))
  })

  it('deja visible una entrega si no hay sesión activa', async () => {
    await db.encolarAccion('entrega', { centroId: 1, categoria: 'agua' })

    const resultado = await sincronizarPendientes()

    expect(resultado).toMatchObject({ sincronizados: 0, rechazados: 0, requierenSesion: 1 })
    expect(api.registrarEntrega).not.toHaveBeenCalled()
    expect(await db.listarRechazados()).toHaveLength(0)
    expect(await db.contarPendientes()).toBe(1)
  })

  it('reintenta acciones que quedaron en error solo cuando vence la espera', async () => {
    api.crearReporte.mockRejectedValueOnce(errorHttp(500, '500 Internal Server Error'))
    await db.encolarAccion('reporte', { contenido: 'test' })
    await sincronizarPendientes()

    const antesDeTiempo = await sincronizarPendientes()
    expect(antesDeTiempo.omitidos).toBe(1)
    expect(api.crearReporte).toHaveBeenCalledTimes(1)

    ahora += ESPERA_BASE_MS
    api.crearReporte.mockResolvedValueOnce({ id: 1 })
    const segundoIntento = await sincronizarPendientes()

    expect(segundoIntento).toMatchObject({ sincronizados: 1, fallidos: 0 })
    expect(await db.listarPendientes()).toHaveLength(0)
  })

  it('el botón manual puede forzar el reintento sin esperar la espera', async () => {
    api.crearReporte.mockRejectedValueOnce(errorHttp(500, '500 Internal Server Error'))
    await db.encolarAccion('reporte', { contenido: 'test' })
    await sincronizarPendientes()

    api.crearReporte.mockResolvedValueOnce({ id: 1 })
    const forzado = await sincronizarPendientes({ forzar: true })

    expect(forzado).toMatchObject({ sincronizados: 1 })
    expect(api.crearReporte).toHaveBeenCalledTimes(2)
  })

  it('no manda dos veces la misma acción si hay dos sincronizaciones concurrentes', async () => {
    let resolver
    api.crearReporte.mockReturnValue(
      new Promise((resolve) => {
        resolver = resolve
      }),
    )
    await db.encolarAccion('reporte', { contenido: 'test' })

    const primera = sincronizarPendientes()
    const segunda = sincronizarPendientes()
    resolver({ id: 1 })

    const [r1] = await Promise.all([primera, segunda])
    expect(r1.sincronizados).toBe(1)
    expect(api.crearReporte).toHaveBeenCalledTimes(1)
  })

  it('repite la misma clave en los reintentos y usa otra para cada acción', async () => {
    api.crearReporte.mockRejectedValueOnce(errorHttp(500, 'respuesta perdida'))
    await db.encolarAccion('reporte', { contenido: 'uno' })
    await sincronizarPendientes()
    api.crearReporte.mockResolvedValue({ id: 1 })
    await sincronizarPendientes({ forzar: true })
    await db.encolarAccion('reporte', { contenido: 'dos' })
    await sincronizarPendientes()

    const claves = api.crearReporte.mock.calls.map((llamada) => llamada[1])
    expect(claves[0]).toBeTruthy()
    expect(claves[1]).toBe(claves[0])
    expect(claves[2]).not.toBe(claves[0])
  })

  it('una acción encolada durante una pasada sale en la siguiente y se informa por separado', async () => {
    let soltar
    api.crearReporte.mockReturnValueOnce(new Promise((resolve) => (soltar = resolve)))
    await db.encolarAccion('reporte', { contenido: 'uno' })
    const primera = sincronizarPendientes()
    await vi.waitFor(() => expect(api.crearReporte).toHaveBeenCalledTimes(1))

    const id = await db.encolarAccion('reporte', { contenido: 'dos' })
    api.crearReporte.mockRejectedValueOnce(errorHttp(503, 'despertando', { servidorDespertando: true }))
    const segunda = enviarAccion(id)
    soltar({ id: 1 })

    expect((await primera).sincronizados).toBe(1)
    expect(await segunda).toMatchObject({ sincronizados: 0, fallidos: 1, esperandoServidor: true })
  })

  it('una entrega con la sesión vencida se reintenta en vez de rechazarse', async () => {
    await db.guardarSesion({ centroId: 1, idTerritorio: 'x', token: 'jwt-viejo' })
    api.registrarEntrega.mockRejectedValueOnce(errorHttp(401, 'Token expirado'))
    await db.encolarAccion('entrega', { centroId: 1, categoria: 'agua' })
    expect(await sincronizarPendientes()).toMatchObject({ rechazados: 0, temporales: 1 })
    api.registrarEntrega.mockResolvedValueOnce({ id: 5 })
    expect(await sincronizarPendientes({ forzar: true })).toMatchObject({ sincronizados: 1 })
  })

  it('una entrega espera al centro que la registró y no se manda con otra sesión', async () => {
    await db.encolarAccion('entrega', { centroId: 1, categoria: 'agua' })
    await db.guardarSesion({ centroId: 2, idTerritorio: 'y', token: 'jwt-2' })
    expect(await sincronizarPendientes()).toMatchObject({ requierenSesion: 1, rechazados: 0 })
    expect(await db.obtenerProximoIntento()).toBeNull()

    await db.guardarSesion({ centroId: 1, idTerritorio: 'x', token: 'jwt-1' })
    api.registrarEntrega.mockResolvedValueOnce({ id: 5 })
    expect(await sincronizarPendientes()).toMatchObject({ sincronizados: 1 })
    expect(api.registrarEntrega).toHaveBeenCalledWith(1, 'agua', 'jwt-1', expect.any(String))
  })
})
