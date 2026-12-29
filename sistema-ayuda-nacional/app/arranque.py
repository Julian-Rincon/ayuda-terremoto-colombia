"""
Preparación de la base al arrancar, en segundo plano y sin rendirse.

Neon (plan gratis) y Render (plan gratis) pueden tardar o estar caídos cuando
el proceso despierta. Importar la app no debe tocar la base ni el proceso debe
morir si la base no responde: se reintenta con espera creciente hasta lograrlo.
"""
import asyncio
import logging

from . import seed_data
from .database import SessionLocal, engine, marcar_base_lista
from .migraciones import aplicar_migraciones

logger = logging.getLogger("arranque")

ESPERA_INICIAL_SEGUNDOS = 1
ESPERA_MAXIMA_SEGUNDOS = 60


def preparar_base_una_vez() -> None:
    """Corre en un hilo aparte: migra y completa la semilla."""
    aplicar_migraciones(engine)
    db = SessionLocal()
    try:
        seed_data.sembrar_datos_iniciales(db)
    finally:
        db.close()


async def preparar_base_con_reintentos(
    preparar=None,
    espera_inicial: float = ESPERA_INICIAL_SEGUNDOS,
    espera_maxima: float = ESPERA_MAXIMA_SEGUNDOS,
) -> None:
    preparar = preparar or preparar_base_una_vez
    espera = espera_inicial
    while True:
        try:
            # to_thread evita bloquear el event loop: mientras conecta/migra,
            # /vivo y los 503 siguen respondiendo.
            await asyncio.to_thread(preparar)
            marcar_base_lista(True)
            logger.info("Base de datos lista (migraciones y semilla aplicadas)")
            return
        except asyncio.CancelledError:
            raise
        except Exception:
            marcar_base_lista(False)
            logger.exception(
                "La base de datos no está lista; reintento en %.0f s", espera
            )
            await asyncio.sleep(espera)
            espera = min(espera * 2, espera_maxima)
