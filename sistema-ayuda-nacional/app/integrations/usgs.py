"""
Escucha del feed público de USGS — planoidea.md §3.1/§5. Real, sin
credenciales: la API es pública y gratuita.
"""
import asyncio
import logging
from collections import OrderedDict
from datetime import datetime, timezone

import httpx
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import auth, models
from ..database import SessionLocal, esta_base_lista
from ..websocket_manager import manager
from . import geocoding

logger = logging.getLogger("integraciones.usgs")

# El feed "significant" de USGS solo trae sismos de relevancia global — una
# réplica regional de magnitud 4 (como la real del 13 de agosto de 2026 en
# Chocó) nunca aparece ahí. "2.5_hour" trae todo sismo M≥2.5 en el mundo;
# el filtro de Colombia en _esta_en_colombia() se encarga de quedarse solo
# con lo relevante para este sistema.
USGS_FEED_URL = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/2.5_hour.geojson"
MAGNITUD_UMBRAL_EMERGENCIA = 6.0
# Sismo lo bastante fuerte como para justificar abrir un centro de
# coordinación nuevo en una zona que hoy no tiene ninguno — más bajo que el
# umbral de "modo emergencia" nacional, pero no tan bajo como el mínimo del
# feed (2.5) para no crear un centro por cada temblor apenas perceptible.
MAGNITUD_UMBRAL_AUTO_SOPORTE = 4.0
INTERVALO_SEGUNDOS = 60
TIEMPO_ESPERA_HTTP = httpx.Timeout(10.0, connect=5.0)

# Tope de ids recordados en memoria: el feed es de las últimas horas y no
# hace falta crecer sin límite durante días de proceso encendido.
MAX_PROCESADOS = 1000
_procesados: "OrderedDict[str, None]" = OrderedDict()

# Bounding box aproximado de Colombia continental
COLOMBIA_LAT_MIN, COLOMBIA_LAT_MAX = -4.3, 13.5
COLOMBIA_LON_MIN, COLOMBIA_LON_MAX = -82.0, -66.8


def reiniciar_procesados() -> None:
    """Vacía el recuerdo en memoria (útil en pruebas y reinicios lógicos)."""
    _procesados.clear()


def _ya_procesado(id_externo: str) -> bool:
    return id_externo in _procesados


def _recordar_procesado(id_externo: str) -> None:
    if id_externo in _procesados:
        del _procesados[id_externo]
    _procesados[id_externo] = None
    while len(_procesados) > MAX_PROCESADOS:
        _procesados.popitem(last=False)


def _esta_en_colombia(lon: float, lat: float) -> bool:
    return COLOMBIA_LON_MIN <= lon <= COLOMBIA_LON_MAX and COLOMBIA_LAT_MIN <= lat <= COLOMBIA_LAT_MAX


def _extraer_datos(feature: dict) -> dict | None:
    """Valida y normaliza una feature; None si no es un sismo relevante de Colombia."""
    props = feature.get("properties", {})
    geom = feature.get("geometry", {})
    coords = geom.get("coordinates", [None, None, None])
    if len(coords) < 2 or coords[0] is None or coords[1] is None:
        return None

    lon, lat = coords[0], coords[1]
    profundidad = coords[2] if len(coords) > 2 else None
    id_externo = feature.get("id")
    magnitud = props.get("mag")

    if not id_externo or magnitud is None:
        return None
    if not _esta_en_colombia(lon, lat):
        return None

    marca_tiempo = (
        datetime.fromtimestamp(props["time"] / 1000, tz=timezone.utc)
        if props.get("time") else datetime.now(timezone.utc)
    )
    return {
        "id_externo": id_externo,
        "magnitud": magnitud,
        "profundidad": profundidad,
        "lat": lat,
        "lon": lon,
        "lugar": props.get("place"),
        "timestamp": marca_tiempo,
    }


async def _descargar_features() -> list[dict]:
    async with httpx.AsyncClient(timeout=TIEMPO_ESPERA_HTTP) as client:
        resp = await client.get(USGS_FEED_URL)
        resp.raise_for_status()
        data = resp.json()
    return data.get("features", [])


async def _activar_centro_para_zona(db: Session, lat: float, lon: float) -> "models.CentroLocal | None":
    """
    Si un sismo lo bastante fuerte cae en un departamento, activa el centro
    de coordinación de esa zona. Los 33 departamentos ya están sembrados
    desde el arranque (ver seed_data.py) — la mayoría "dormidos"
    (activo=False, sin contacto) hasta que algo confirma que hace falta
    coordinar ahí. Activar nunca inventa contacto ni lo marca verificado:
    solo abre el espacio para que un humano lo complete.

    Si la geocodificación devuelve un departamento que por algún motivo no
    está en la siembra (variante de nombre no contemplada en los alias de
    geocoding.py), se crea uno nuevo igual de dormido en vez de descartar
    el sismo — nunca se pierde una zona real solo por un desajuste de texto.
    """
    import os

    ubicacion = await geocoding.departamento_desde_coordenadas(lat, lon)
    if ubicacion is None:
        return None

    centro = db.query(models.CentroLocal).filter_by(id_territorio=ubicacion["id_territorio"]).first()
    secreto_inicial = os.getenv("NODOS_SECRETO_INICIAL", "cambia-esto-en-produccion")

    if centro is not None:
        if centro.activo:
            return None
        centro.activo = True
        db.commit()
        db.refresh(centro)
        if not db.query(models.NodoCredencial).filter_by(centro_id=centro.id).first():
            db.add(models.NodoCredencial(centro_id=centro.id, secreto_hash=auth.hash_secreto(secreto_inicial)))
            db.commit()
        logger.warning(
            "Centro activado automáticamente por actividad sísmica: %s (%s)",
            centro.nombre, centro.id_territorio,
        )
        return centro

    centro = models.CentroLocal(
        id_territorio=ubicacion["id_territorio"],
        nombre=ubicacion["departamento"],
        departamento=ubicacion["departamento"],
        contacto=None,
        contacto_verificado=False,
        activo=True,
        lat=lat,
        lon=lon,
    )
    db.add(centro)
    db.commit()
    db.refresh(centro)
    db.add(models.NodoCredencial(centro_id=centro.id, secreto_hash=auth.hash_secreto(secreto_inicial)))
    db.commit()

    logger.warning(
        "Centro nuevo creado automáticamente por actividad sísmica (departamento fuera de la siembra nacional): %s (%s)",
        centro.nombre, centro.id_territorio,
    )
    return centro


def _guardar_evento(db: Session, evento: "models.EventoSismico") -> "models.EventoSismico | None":
    """
    Inserta un evento. Si otra instancia insertó el mismo id_externo en
    paralelo, el unique constraint dispara IntegrityError: se hace rollback y
    se devuelve None en vez de tumbar el ciclo.
    """
    try:
        db.add(evento)
        db.commit()
        db.refresh(evento)
        return evento
    except IntegrityError:
        db.rollback()
        existente = (
            db.query(models.EventoSismico)
            .filter_by(id_externo=evento.id_externo)
            .first()
        )
        if existente is not None:
            logger.info("Evento sísmico %s ya guardado por otro proceso", evento.id_externo)
            return None
        raise
    except Exception:
        db.rollback()
        raise


async def _procesar_eventos(db: Session, features: list[dict]) -> list["models.EventoSismico"]:
    activados = []
    for feature in features:
        datos = _extraer_datos(feature)
        if datos is None:
            continue

        id_externo = datos["id_externo"]
        if _ya_procesado(id_externo):
            continue

        if db.query(models.EventoSismico).filter_by(id_externo=id_externo).first():
            _recordar_procesado(id_externo)
            continue

        activar = datos["magnitud"] >= MAGNITUD_UMBRAL_EMERGENCIA
        evento = models.EventoSismico(
            id_externo=id_externo,
            magnitud=datos["magnitud"],
            profundidad=datos["profundidad"],
            lat=datos["lat"],
            lon=datos["lon"],
            lugar=datos["lugar"],
            fuente="usgs",
            timestamp=datos["timestamp"],
            activo_modo_emergencia=activar,
        )
        guardado = _guardar_evento(db, evento)
        if guardado is None:
            _recordar_procesado(id_externo)
            continue
        evento = guardado
        # Solo se recuerda después de que el commit salió bien: si falla, el
        # próximo ciclo lo vuelve a intentar.
        _recordar_procesado(id_externo)

        if activar:
            await manager.broadcast("modo_emergencia_activado", {
                "id_externo": evento.id_externo,
                "magnitud": evento.magnitud,
                "lugar": evento.lugar,
            })

        if datos["magnitud"] >= MAGNITUD_UMBRAL_AUTO_SOPORTE:
            centro_activado = await _activar_centro_para_zona(db, datos["lat"], datos["lon"])
            if centro_activado is not None:
                await manager.broadcast("centro_activado", {
                    "id_territorio": centro_activado.id_territorio,
                    "nombre": centro_activado.nombre,
                    "por_evento": evento.id_externo,
                })
        activados.append(evento)
    return activados


async def escuchar_usgs_una_vez(db: Session) -> list["models.EventoSismico"]:
    try:
        features = await _descargar_features()
        return await _procesar_eventos(db, features)
    except Exception:
        logger.exception("Fallo consultando el feed de USGS, se reintenta en el próximo ciclo")
        try:
            db.rollback()
        except Exception:
            pass
        return []


async def _ciclo_usgs() -> list["models.EventoSismico"]:
    """
    Un ciclo del feed. Primero consulta la red sin tocar la base; si no hay
    eventos de Colombia que no estén en memoria, no abre sesión ni consulta
    Postgres (Neon cobra cupo por cómputo y se despierta con cada consulta).
    """
    try:
        features = await _descargar_features()
    except Exception:
        logger.exception("Fallo consultando el feed de USGS, se reintenta en el próximo ciclo")
        return []

    pendientes = []
    for feature in features:
        datos = _extraer_datos(feature)
        if datos is not None and not _ya_procesado(datos["id_externo"]):
            pendientes.append(feature)
    if not pendientes:
        return []
    if not esta_base_lista():
        # Antes de la semilla, un sismo crearía un centro con las coordenadas
        # del epicentro. No se recuerda: el próximo ciclo lo procesa.
        return []

    db = None
    try:
        # La creación de la sesión va dentro del try: también puede fallar
        # (pool agotado, configuración) y el ciclo no debe morir por eso.
        db = SessionLocal()
        return await _procesar_eventos(db, pendientes)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Fallo procesando eventos sísmicos, se reintenta en el próximo ciclo")
        if db is not None:
            try:
                db.rollback()
            except Exception:
                pass
        return []
    finally:
        if db is not None:
            try:
                db.close()
            except Exception:
                pass


async def escuchar_usgs_loop():
    while True:
        try:
            await _ciclo_usgs()
        except asyncio.CancelledError:
            raise
        except Exception:
            # Cualquier fallo inesperado (incluso fuera de la consulta) se
            # registra y el ciclo siguiente sigue vivo.
            logger.exception("Ciclo de USGS falló, se reintenta en el próximo ciclo")
        await asyncio.sleep(INTERVALO_SEGUNDOS)
