// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import ReportarPublico from './ReportarPublico.jsx'
import * as db from '../db.js'
import { sincronizarPendientes } from '../sync.js'

vi.mock('../db.js')
vi.mock('../sync.js')

beforeEach(() => {
  db.encolarAccion.mockResolvedValue(1)
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.resetAllMocks()
})

describe('ReportarPublico', () => {
  it('sin conexión encola el reporte público en el dispositivo sin perderlo', async () => {
    vi.spyOn(window.navigator, 'onLine', 'get').mockReturnValue(false)
    const user = userEvent.setup()
    render(<ReportarPublico />)

    await user.type(screen.getByLabelText(/descripción/i), 'Falta agua en el barrio')
    await user.click(screen.getByRole('button', { name: /registrar/i }))

    expect(db.encolarAccion).toHaveBeenCalledWith('reporte', {
      contenido: 'Falta agua en el barrio',
      zona: null,
      canal: 'manual',
    })
    expect(sincronizarPendientes).not.toHaveBeenCalled()
    expect(await screen.findByText(/guardado localmente/i)).toBeInTheDocument()
  })

  it('en línea, si el servidor está despertando, avisa y conserva el reporte', async () => {
    vi.spyOn(window.navigator, 'onLine', 'get').mockReturnValue(true)
    sincronizarPendientes.mockResolvedValue({
      sincronizados: 0,
      fallidos: 1,
      temporales: 1,
      rechazados: 0,
      esperandoServidor: true,
    })
    const user = userEvent.setup()
    render(<ReportarPublico />)

    await user.type(screen.getByLabelText(/descripción/i), 'Necesitamos medicinas')
    await user.click(screen.getByRole('button', { name: /registrar/i }))

    expect(db.encolarAccion).toHaveBeenCalled()
    expect(await screen.findByText(/El servidor está despertando/i)).toBeInTheDocument()
  })
})
