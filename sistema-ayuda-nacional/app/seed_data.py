"""
Nodos territoriales y colectivos oficiales iniciales.

IMPORTANTE: solo el contacto de Pereira/Risaralda y los colectivos oficiales
de abajo están verificados — son datos reales confirmados en medios al
12-13 de agosto de 2026 (ver README). Los demás centros (Chocó, Caldas,
Valle) se crean SIN contacto: alguien debe confirmarlo directamente con la
entidad territorial antes de mostrarlo a nadie. No se inventan teléfonos.

Además de esos 4, se siembran los otros 29 departamentos del país como
centros "dormidos" (activo=False, sin contacto) — así todo Colombia queda
representado en el sistema desde el arranque, no solo donde ya hay
actividad confirmada. Un centro dormido se activa solo, sin intervención
humana, cuando USGS detecta un sismo suficientemente fuerte ahí (ver
integrations/usgs.py), o lo activa a mano un coordinador vía
PATCH /api/v1/centros/{id}/activar — nunca automáticamente por otra razón,
y nunca con contacto inventado.
"""
import os

from sqlalchemy import text
from sqlalchemy.orm import Session

from . import auth
from .colombia import DEPARTAMENTOS_COLOMBIA
from .models import CentroLocal, Colectivo, NodoCredencial, TipoColectivo
from .migraciones import limitar_esperas

# Distinta de la clave de migraciones: la semilla también se serializa en
# Postgres para que dos instancias arrancando a la vez no inserten duplicados.
CLAVE_BLOQUEO_SEMILLA = 744126002

CENTROS_SEED = [
    {
        "id_territorio": "risaralda-pereira",
        "nombre": "Pereira / Risaralda",
        "departamento": "Risaralda",
        "contacto": "(+57) 606 324 8000 — Alcaldía de Pereira, Gestión del Riesgo",
        "contacto_verificado": True,
        "lat": 4.8133,
        "lon": -75.6961,
    },
    {
        "id_territorio": "choco",
        "nombre": "Chocó",
        "departamento": "Chocó",
        "contacto": None,
        "contacto_verificado": False,
        "lat": 5.6947,  # Quibdó, capital departamental — referencia del nodo, no el epicentro
        "lon": -76.6611,
    },
    {
        "id_territorio": "caldas",
        "nombre": "Caldas",
        "departamento": "Caldas",
        "contacto": None,
        "contacto_verificado": False,
        "lat": 5.0703,  # Manizales, capital departamental
        "lon": -75.5138,
    },
    {
        "id_territorio": "valle",
        "nombre": "Valle del Cauca",
        "departamento": "Valle del Cauca",
        "contacto": None,
        "contacto_verificado": False,
        "lat": 3.4516,  # Cali, capital departamental
        "lon": -76.5320,
    },
]

COLECTIVOS_OFICIALES_SEED = [
    {
        "nombre": "Cruz Roja Colombiana — Seccional Pereira",
        "tipo": TipoColectivo.general,
        "descripcion": "Atención de emergencia, voluntariado, reporte de desaparecidos.",
        "zona_cobertura": "Pereira - todas las comunas",
        "contacto": "316 478 1821",
        "verificado": True,
    },
    {
        "nombre": "Hospital Universitario San Jorge — Banco de Sangre",
        "tipo": TipoColectivo.salud,
        "descripcion": (
            "Banco de sangre con escasez confirmada tras el terremoto. "
            "Recibe donantes de todos los tipos de sangre, lunes a sábado 8am-5pm."
        ),
        "zona_cobertura": "Carrera 4 #24-88, Pereira",
        "contacto": "(+57) 606 316 9024",
        "verificado": True,
    },
]


def bloquear_semilla(db: Session) -> None:
    """Serializa la semilla entre procesos en Postgres (lock de transacción)."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(
            text("SELECT pg_advisory_xact_lock(:clave)"),
            {"clave": CLAVE_BLOQUEO_SEMILLA},
        )


def sembrar_datos_iniciales(db: Session) -> None:
    """
    Deja la semilla completa en una sola transacción.

    Si ya hay centros/colectivos (por ejemplo de un arranque anterior cortado
    a la mitad), completa solo lo que falta. Nunca modifica registros
    existentes: un coordinador pudo activar un centro o cambiar su contacto,
    y la semilla no debe pisar ese trabajo.
    """
    try:
        # El lock se toma antes de leer: si otro proceso está sembrando, este
        # espera a que confirme y luego ve los registros ya insertados.
        limitar_esperas(db.connection())
        bloquear_semilla(db)

        existentes = {
            c.id_territorio: c for c in db.query(CentroLocal).all()
        }
        centros_con_credencial = {
            centro_id for (centro_id,) in db.query(NodoCredencial.centro_id).all()
        }
        colectivos_existentes = {
            nombre for (nombre,) in db.query(Colectivo.nombre).all()
        }

        centros_a_crear = []
        ids_planificados = set(existentes)
        for item in CENTROS_SEED:
            if item["id_territorio"] not in ids_planificados:
                centros_a_crear.append(dict(item))
                ids_planificados.add(item["id_territorio"])
        for depto in DEPARTAMENTOS_COLOMBIA:
            if depto["id_territorio"] in ids_planificados:
                continue
            centros_a_crear.append({
                "id_territorio": depto["id_territorio"],
                "nombre": depto["nombre"],
                "departamento": depto["nombre"],
                "contacto": None,
                "contacto_verificado": False,
                "activo": False,
                "lat": depto["lat"],
                "lon": depto["lon"],
            })

        centros_sin_credencial = [
            c for c in existentes.values() if c.id not in centros_con_credencial
        ]
        colectivos_a_crear = [
            item for item in COLECTIVOS_OFICIALES_SEED
            if item["nombre"] not in colectivos_existentes
        ]

        necesita_hash = bool(centros_a_crear or centros_sin_credencial)
        secreto_hash = None
        if necesita_hash:
            secreto_inicial = os.getenv("NODOS_SECRETO_INICIAL", "cambia-esto-en-produccion")
            # El mismo secreto se usa para los 33 centros — se hashea una sola
            # vez (bcrypt es deliberadamente lento), y solo si hace falta.
            secreto_hash = auth.hash_secreto(secreto_inicial)

        for item in centros_a_crear:
            centro = CentroLocal(**item)
            db.add(centro)
            db.flush()  # asigna id sin confirmar la transacción
            db.add(NodoCredencial(centro_id=centro.id, secreto_hash=secreto_hash))

        for centro in centros_sin_credencial:
            db.add(NodoCredencial(centro_id=centro.id, secreto_hash=secreto_hash))

        for item in colectivos_a_crear:
            db.add(Colectivo(**item))

        # Un solo commit: o queda completa la semilla o no queda nada de este
        # intento, nunca un estado a medias.
        db.commit()
    except Exception:
        db.rollback()
        raise
