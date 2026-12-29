import { afterEach, describe, expect, it, vi } from 'vitest'
import * as api from './api.js'

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('leerRetryAfter', () => {
  it('interpreta segundos', () => {
    expect(api.leerRetryAfter('120')).toBe(120_000)
    expect(api.leerRetryAfter('0')).toBe(0)
  })

  it('interpreta una fecha HTTP', () => {
    const ahora = Date.UTC(2026, 11, 29, 12, 0, 0)
    const fecha = new Date(ahora + 90_000).toUTCString()
    expect(api.leerRetryAfter(fecha, ahora)).toBe(90_000)
  })

  it('devuelve null si no hay valor o es inválido', () => {
    expect(api.leerRetryAfter(null)).toBeNull()
    expect(api.leerRetryAfter('no-es-fecha')).toBeNull()
  })
})

describe('solicitar (cliente HTTP)', () => {
  it('usa un timeout de 75 s suficiente para despertar Render', async () => {
    expect(api.TIMEOUT_PETICION_MS).toBe(75_000)

    vi.useFakeTimers()
    let aborted = false
    vi.stubGlobal(
      'fetch',
      vi.fn((_url, opciones) => {
        return new Promise((_resolve, reject) => {
          opciones.signal.addEventListener('abort', () => {
            aborted = true
            const error = new Error('aborted')
            error.name = 'AbortError'
            reject(error)
          })
        })
      }),
    )

    const promesa = api.listarCentros()
    const expectativa = expect(promesa).rejects.toMatchObject({ motivo: 'timeout', transitorio: true })
    await vi.advanceTimersByTimeAsync(api.TIMEOUT_PETICION_MS - 1)
    expect(aborted).toBe(false)
    await vi.advanceTimersByTimeAsync(1)
    await expectativa
    expect(aborted).toBe(true)
  })

  it('marca un 503 como temporal, con Retry-After y aviso de servidor despertando', async () => {
    const cuerpo = JSON.stringify({ detail: { estado: 'degradado', base_de_datos: 'sin conexión' } })
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: false,
        status: 503,
        statusText: 'Service Unavailable',
        headers: { get: (nombre) => (nombre === 'Retry-After' ? '90' : null) },
        text: async () => cuerpo,
      }),
    )

    const error = await api.crearReporte({ contenido: 'test' }).catch((e) => e)

    expect(error.status).toBe(503)
    expect(error.transitorio).toBe(true)
    expect(error.definitivo).toBe(false)
    expect(error.servidorDespertando).toBe(true)
    expect(error.retryAfterMs).toBe(90_000)
    expect(error.message).toContain('503')
  })

  it('marca un 429 como temporal y conserva Retry-After', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: false,
        status: 429,
        statusText: 'Too Many Requests',
        headers: { get: (nombre) => (nombre === 'Retry-After' ? '30' : null) },
        text: async () => '{"detail":"límite"}',
      }),
    )

    const error = await api.crearReporte({ contenido: 'test' }).catch((e) => e)

    expect(error.status).toBe(429)
    expect(error.transitorio).toBe(true)
    expect(error.definitivo).toBe(false)
    expect(error.retryAfterMs).toBe(30_000)
  })

  it('marca un 400 definitivo con el detalle del servidor', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: false,
        status: 400,
        statusText: 'Bad Request',
        headers: { get: () => null },
        text: async () => '{"detail":"El contenido es inválido"}',
      }),
    )

    const error = await api.crearReporte({ contenido: '' }).catch((e) => e)

    expect(error.status).toBe(400)
    expect(error.transitorio).toBe(false)
    expect(error.definitivo).toBe(true)
    expect(error.detalle).toBe('El contenido es inválido')
  })

  it('convierte una caída de red en error temporal', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')))

    const error = await api.crearReporte({ contenido: 'test' }).catch((e) => e)

    expect(error.transitorio).toBe(true)
    expect(error.definitivo).toBe(false)
    expect(error.motivo).toBe('red')
  })
})
