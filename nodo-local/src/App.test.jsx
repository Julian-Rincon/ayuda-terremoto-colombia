// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import 'fake-indexeddb/auto'
import { IDBFactory } from 'fake-indexeddb'
import App from './App.jsx'
import * as api from './api.js'
import * as db from './db.js'

vi.mock('./api.js')
vi.mock('./components/Inicio.jsx', () => ({ default: () => null }))
vi.mock('./components/MapaNacional.jsx', () => ({ default: () => null }))
vi.mock('./components/ActualizacionApp.jsx', () => ({ default: () => null }))

beforeEach(() => {
  globalThis.indexedDB = new IDBFactory()
  db._resetDbParaTests()
  vi.spyOn(window.navigator, 'onLine', 'get').mockReturnValue(true)
})

afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.restoreAllMocks()
})

it('un reporte público que falla se reintenta solo, sin recargar la app', async () => {
  const despertando = Object.assign(new Error('503'), { status: 503, transitorio: true, definitivo: false })
  api.crearReporte.mockRejectedValueOnce(despertando).mockResolvedValue({ id: 1 })
  const user = userEvent.setup()
  render(<App />)

  await user.click(await screen.findByRole('button', { name: /reportar/i }))
  await user.type(screen.getByLabelText(/descripción/i), 'Sin agua potable')

  // Solo se adelanta el reloj de los reintentos (30 s), no los de la base local.
  const esperar = globalThis.setTimeout
  vi.spyOn(globalThis, 'setTimeout').mockImplementation((fn, ms, ...resto) =>
    esperar(fn, ms > 20_000 ? 50 : ms, ...resto),
  )
  const reloj = Date.now
  let salto = 0
  vi.spyOn(Date, 'now').mockImplementation(() => reloj() + salto)
  await user.click(screen.getByRole('button', { name: /registrar$/i }))
  await vi.waitFor(() => expect(api.crearReporte).toHaveBeenCalledTimes(1))
  await screen.findByText(/Tu reporte quedó guardado/i)
  salto = 60_000

  await act(() => vi.waitFor(() => expect(api.crearReporte).toHaveBeenCalledTimes(2), { timeout: 4000 }))
  await vi.waitFor(async () => expect(await db.contarPendientes()).toBe(0))
  const [primera, segunda] = api.crearReporte.mock.calls
  expect(segunda[1]).toBe(primera[1])
})
